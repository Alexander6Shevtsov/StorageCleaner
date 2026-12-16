"""Measure dense duplicate presentation and selection without touching scanned files."""
import argparse
import gc
import json
import os
import resource
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog

from models.cleanup import CleanupMode
from models.scan_result import (
    CleanupEvidence, CleanupMetadata, ExactDuplicateGroup, FileFingerprint, FileRecord, ScanResult,
)
from qt_ui.duplicates_page import DuplicatesPage
from qt_ui.presentation import prepare_report
from qt_ui.theme import ThemeManager
from services.cleanup_plan import validate_plan


def synthetic_report(count: int, profile: str) -> ScanResult:
    root = Path("/synthetic-dense-duplicates")
    metadata = CleanupMetadata(0o600, 501, 20, 0, ())
    evidence = CleanupEvidence(root, (), (1, 2), 0, 0, metadata)
    directories = tuple(root / str(index) for index in range((count + 99) // 100))
    records = tuple(
        FileRecord(
            directory=directories[index // 100], name=f"{index:08d}.bin",
            file=f"Disk/{index // 100}/{index:08d}.bin",
            sha256=f"{0 if profile == 'onegroup' else index // 2:064x}",
            fingerprint=FileFingerprint(1, index + 1, 64, 0, 0, 1),
            cleanup=evidence, scan_root=root,
        )
        for index in range(count)
    )
    width = count if profile == "onegroup" else 2
    groups = tuple(
        ExactDuplicateGroup(
            records[index].sha256, 64,
            tuple(record.file for record in records[index:index + width]),
            width, 64 * (width - 1),
        )
        for index in range(0, count, width)
    )
    return ScanResult(datetime.now(UTC), (str(root),), records, groups, (), (), scan_roots=(root,))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--profile", choices=("onegroup", "pairs"), required=True)
    options = parser.parse_args()
    if not 2 <= options.count <= 100_000 or options.count % 2:
        parser.error("--count must be even and between 2 and 100000")
    application = QApplication(["StorageCleaner synthetic benchmark"])
    application.setQuitOnLastWindowClosed(False)
    application.setStyle("Fusion")
    failures = []
    original_hook = sys.excepthook

    def capture_exception(kind, error, stack):
        failures.append("".join(traceback.format_exception(kind, error, stack)))

    sys.excepthook = capture_exception
    timings = {}
    memory = {}
    divisor = 1024 ** 2 if sys.platform == "darwin" else 1024

    def measure(name, operation):
        started = perf_counter()
        result = operation()
        timings[name] = (perf_counter() - started) * 1000
        started = perf_counter()
        application.processEvents()
        timings[name + "_events"] = (perf_counter() - started) * 1000
        memory[name] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor
        require(not failures, "Qt callback exception: " + "\n".join(failures))
        return result

    page = None
    try:
        report = measure("fixture", lambda: synthetic_report(options.count, options.profile))
        expected = options.count - len(report.exact_duplicates)
        snapshot = measure("prepare_report", lambda: prepare_report(report, Event()))
        require(not snapshot.tables_truncated, "Synthetic folder report unexpectedly truncated")
        require(snapshot.stats.duplicate_paths == options.count, "Incorrect prepared path count")
        theme = ThemeManager(application, application)
        with patch("qt_ui.duplicates_page.supports_trash", return_value=True):
            page = DuplicatesPage(theme, durable_journal=True)
        page.resize(1100, 700)
        page.show()
        application.processEvents()
        measure("set_snapshot", lambda: page.set_snapshot(snapshot))
        selection = page.model.selection
        require(selection is not None, "Missing cleanup selection")
        proxy = page.table.proxy
        require(proxy.rowCount() == len(report.exact_duplicates), "Unexpected group count")
        measure("filter_no_match", lambda: proxy.set_query("not-present-in-fixture"))
        require(proxy.rowCount() == 0, "Non-matching filter returned groups")
        measure("select_all_filtered", page.select_all)
        require(len(selection.selected) == expected, "Mass selection lost filtered records")
        require(selection.logical_bytes == expected * 64, "Incorrect selected bytes")
        plan = measure("create_plan", selection.plan)
        measure("validate_plan", lambda: validate_plan(report, plan))
        require(len(plan.items) == expected, "Incorrect plan count")
        targets = {item.target.fingerprint.identity for item in plan.items}
        keepers = {item.keeper.fingerprint.identity for item in plan.items}
        require(len(targets) == expected and not targets & keepers, "Invalid target/keeper sets")
        require(len(keepers) == len(report.exact_duplicates), "Expected one keeper per group")
        del targets, keepers, plan

        requested = []
        page.cleanup_requested.connect(requested.append)
        # Construct the real confirmation UI, but never enter the modal event loop or accept.
        with patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as rejected:
            measure("confirmation_rejected", page.preview)
            require(rejected.call_count == 1, "Confirmation was not constructed")
        require(not requested, "Unexpected cleanup request")
        measure("clear_selection", page.clear_selection)
        require(not selection.selected and selection.logical_bytes == 0, "Selection not cleared")
        measure("filter_restore", lambda: proxy.set_query(""))
        require(proxy.rowCount() == len(report.exact_duplicates), "Group count not restored")
        parent = proxy.index(0, 0)
        measure("expand_first_group", lambda: page.table.tree.expand(parent))
        require(proxy.rowCount(parent) == (options.count if options.profile == "onegroup" else 2),
                "Incorrect visible group size")
        measure("collapse_first_group", lambda: page.table.tree.collapse(parent))
        measure("change_mode", lambda: page.mode_combo.setCurrentIndex(1))
        require(page.model.selection.mode == CleanupMode.CONTENT, "Mode did not change")
        measure("select_all_content", page.select_all)
        require(len(page.model.selection.selected) == expected, "Content selection count differs")
        measure("invalidate", page.invalidate)
        require(page.model.selection is None and page.report is None, "Selection retained after invalidation")
        del selection
        measure("close", page.close)
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()
        page = None
        del report, snapshot
        measure("collect", gc.collect)
        print(json.dumps({
            "count": options.count, "profile": options.profile, "expected_selected": expected,
            "python": sys.version.split()[0], "platform": sys.platform,
            "qt_platform": application.platformName(), "milliseconds": timings,
            "peak_rss_by_stage_mib": memory,
        }, sort_keys=True))
    finally:
        if page is not None:
            page.close()
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        sys.excepthook = original_hook


if __name__ == "__main__":
    main()
