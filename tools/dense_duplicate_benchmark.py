"""Measure dense duplicate presentation and selection without touching scanned files."""
import argparse
import cProfile
import gc
import json
import os
import pstats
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


PROFILE_STAGES = frozenset({
    "set_snapshot", "filter_restore", "expand_first_group", "change_mode",
    "select_all_content", "select_all_filtered", "validate_plan", "invalidate",
})
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def profile_rows(profiler: cProfile.Profile, *, limit: int = 20) -> dict:
    entries = []
    for (filename, line, function), stats in pstats.Stats(profiler).stats.items():
        primitive_calls, total_calls, own_seconds, cumulative_seconds, _callers = stats
        if filename.startswith("<") or filename == "~":
            module = filename
        else:
            try:
                module = str(Path(filename).relative_to(PROJECT_ROOT))
            except ValueError:
                module = Path(filename).name
        entries.append({
            "module": module, "line": line, "function": function,
            "primitive_calls": primitive_calls, "total_calls": total_calls,
            "own_seconds": round(own_seconds, 6),
            "cumulative_seconds": round(cumulative_seconds, 6),
        })
    # Cumulative values overlap between callers and callees; they must not be summed.
    return {
        "by_cumulative": sorted(entries, key=lambda row: row["cumulative_seconds"], reverse=True)[:limit],
        "by_own_time": sorted(entries, key=lambda row: row["own_seconds"], reverse=True)[:limit],
        "project_callbacks": sorted(
            (row for row in entries if row["module"].startswith(("qt_ui/", "services/", "models/"))),
            key=lambda row: row["total_calls"], reverse=True,
        )[:limit],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--profile", choices=("onegroup", "pairs"), required=True)
    parser.add_argument("--instrument", action="store_true", help="Separate diagnostic run with cProfile; not a timing sample")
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
        profiler = cProfile.Profile() if options.instrument and name in PROFILE_STAGES else None
        started = perf_counter()
        result = profiler.runcall(operation) if profiler is not None else operation()
        timings[name] = (perf_counter() - started) * 1000
        if profiler is not None:
            print(json.dumps({
                "kind": "dense_duplicate_profile",
                "stage": name, "count": options.count, "profile": options.profile,
                **profile_rows(profiler),
            }, sort_keys=True), flush=True)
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
        deferred = options.profile == "onegroup" and options.count > page.model.deferred_child_threshold
        if deferred:
            require(proxy.canFetchMore(proxy.index(0, 0)), "Large collapsed group loaded prematurely")
            require(proxy.rowCount(proxy.index(0, 0)) == 0, "Large collapsed group exposes premature children")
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
        if deferred:
            require(proxy.canFetchMore(parent), "Filter restoration loaded a collapsed group")
        measure("expand_first_group", lambda: page.table.tree.expand(parent))
        first_loaded = proxy.rowCount(parent)
        if deferred:
            require(0 < first_loaded <= 3 * page.model.child_fetch_size and first_loaded < options.count,
                    f"First expansion loaded {first_loaded} rows instead of a bounded prefix")
            require(proxy.canFetchMore(parent), "Remaining children are not fetchable")
            require(page.model.row_record(proxy.mapToSource(proxy.index(0, 0, parent))) == report.inventory[0],
                    "Incorrect first child after expansion")
            page.table.tree.setCurrentIndex(parent)
            require(page.table.load_more_button.isVisible() and page.table.load_more_button.isEnabled(),
                    "Fetch button is unavailable for a partially loaded group")
        measure("fetch_next_batch", lambda: page.table.load_more_button.click() if deferred else None)
        next_loaded = proxy.rowCount(parent)
        if deferred:
            require(next_loaded == min(first_loaded + page.model.child_fetch_size, options.count),
                    f"Next batch loaded {next_loaded} rows after {first_loaded}")
            require(page.model.row_record(proxy.mapToSource(proxy.index(next_loaded - 1, 0, parent)))
                    == report.inventory[next_loaded - 1], "Prefix is not globally sorted")
        measure("collapse_first_group", lambda: page.table.tree.collapse(parent))
        measure("materialize_remaining", lambda: page.model.fetch_remaining(proxy.mapToSource(parent)))
        require(not proxy.canFetchMore(parent), "Full materialization left unfetched children")
        require(proxy.rowCount(parent) == (options.count if options.profile == "onegroup" else 2),
                "Incorrect complete group size")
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
            "qt_platform": application.platformName(), "instrumented": options.instrument,
            "first_loaded_children": first_loaded, "next_loaded_children": next_loaded,
            "milliseconds": timings,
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
