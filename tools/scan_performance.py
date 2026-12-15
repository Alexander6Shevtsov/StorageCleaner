import argparse
import gc
import io
import json
import os
import zipfile
from collections import Counter
from contextlib import ExitStack, contextmanager
from functools import wraps
from hashlib import shake_256
from pathlib import Path
from threading import Event
from time import perf_counter, process_time
from unittest.mock import patch

from core import archives, hashing, scanner
from services.report_service import export_report
from tools.benchmark import environment_data, peak_rss_bytes

SIZES = (10_000, 100_000, 500_000)
SCALE_CASES = {f"sparse-{count}": count for count in (100_000, 500_000, 1_000_000)}
LARGE_CASES = {"unique": 48, "different": 48, "copies": 24, "links": 24, "deep": 500, "zip": 128,
               "wide": 10_000}
CASES = {**{f"tiny-{count}": count for count in SIZES}, **LARGE_CASES, **SCALE_CASES}


def generate(root: Path, case: str) -> None:
    root.mkdir(mode=0o700)
    if case in SCALE_CASES:
        for first in range(0, CASES[case], 500):
            folder = root / f"{first:07d}"
            folder.mkdir()
            for size in range(first + 1, first + 501):
                with (folder / f"{size:07d}.dat").open("xb") as stream:
                    stream.truncate(size)
        return
    block = shake_256(b"StorageCleaner performance fixture").digest(1024**2)
    for index in range(CASES[case]):
        folder = root / f"{index // 500:04d}"
        if case == "deep":
            folder = folder.joinpath(*(f"d{depth:02d}" for depth in range(32)), str(index // 50))
        if case == "wide":
            folder /= str(index)
        folder.mkdir(parents=True, exist_ok=True)
        suffix = ".zip" if case == "zip" else ".bin"
        path = folder / f"{index:07d}{suffix}"
        if case == "links" and index % 4:
            os.link(folder / f"{index - index % 4:07d}{suffix}", path)
            continue
        with path.open("xb") as stream:
            if case == "zip":
                with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.comment = index.to_bytes(4)
                    for member in range(8):
                        archive.writestr(zipfile.ZipInfo(f"file-{member}.bin"), block[:65536],
                                         compress_type=zipfile.ZIP_DEFLATED)
            elif case in ("unique", "different", "copies", "links"):
                if case not in ("copies", "links"):
                    stream.write(index.to_bytes(4))
                else:
                    stream.write((index // 4).to_bytes(4))
                for repeat in range(8):
                    stream.write(block)
                stream.write(b"\0" * (index if case == "unique" else 0))
            else:
                stream.write(index.to_bytes(8))


SCANNER_PHASES = {
    "_collect_candidates": "inventory",
    "_count_sizes": "group_by_size",
    "hash_file": "full_sha256",
    "partial_hash_file": "partial",
    "zip_manifest": "zip",
    "validate_file": "final_validation",
    "find_exact_duplicates": "group_and_verify",
    "capture_evidence": "cleanup_evidence",
    "_select_hash_candidates": "candidate_selection",
    "_validate_inventory": "inventory_recheck",
    "_verify_duplicates": "byte_verification",
}


class Metrics:
    def __init__(self) -> None:
        self.seconds = Counter()
        self.bytes = Counter()
        self.calls = Counter()
        self.phase = "other"

    def timed(self, function, phase):
        @wraps(function)
        def run(*args, **kwargs):
            previous = self.phase
            self.phase = phase
            started = perf_counter()
            try:
                result = function(*args, **kwargs)
                self.calls[phase] += 1
                return result
            finally:
                self.seconds[phase] += perf_counter() - started
                self.phase = previous

        return run

    @contextmanager
    def instrument(self):
        metrics = self
        fdopen = os.fdopen
        pread = getattr(os, "pread", None)

        class CountedFile(io.FileIO):
            def readinto(self, buffer):
                count = super().readinto(buffer)
                metrics.bytes[metrics.phase] += count or 0
                return count

        def counted_fdopen(descriptor, *args, **kwargs):
            if args == ("rb",) and kwargs == {"closefd": False}:
                return io.BufferedReader(CountedFile(descriptor, "rb", closefd=False))
            return fdopen(descriptor, *args, **kwargs)

        def counted_pread(descriptor, length, offset):
            chunk = pread(descriptor, length, offset)
            metrics.bytes[metrics.phase] += len(chunk)
            return chunk

        def measure_digest(function, counter):
            @wraps(function)
            def run(*args, **kwargs):
                result = function(*args, **kwargs)
                metrics.calls[counter] += 1
                return result

            return run

        with ExitStack() as stack:
            stack.enter_context(patch.object(hashing.os, "fdopen", counted_fdopen))
            if pread is not None:
                stack.enter_context(patch.object(hashing.os, "pread", counted_pread))
            stack.enter_context(patch.object(
                hashing, "stream_hash", measure_digest(hashing.stream_hash, "full_file_sha256"),
            ))
            stack.enter_context(patch.object(
                archives, "stream_hash", measure_digest(archives.stream_hash, "zip_entry_sha256"),
            ))
            for name, phase in SCANNER_PHASES.items():
                if hasattr(scanner, name):
                    function = getattr(scanner, name)
                    stack.enter_context(patch.object(scanner, name, self.timed(function, phase)))
            yield


def verify(report, case: str, mode: str) -> None:
    expected_groups = CASES[case] // 4 if case in ("copies", "links") else 0
    expected_matches = int(case == "zip" and mode in ("legacy", "deep"))
    observed = (report.file_count, len(report.exact_duplicates),
                len(report.zip_content_matches), len(report.issues))
    expected = (CASES[case], expected_groups, expected_matches, 0)
    if observed != expected:
        raise ValueError(f"{case}: expected {expected}, observed {observed}")
    digests = sum(record.sha256 is not None for record in report.inventory)
    if mode != "fast" and digests != CASES[case]:
        raise ValueError(f"{case}: only {digests} full inventory digests")
    if mode == "fast" and (
        case in SCALE_CASES or case in ("unique", "different", "copies", "links")
    ) and digests != (CASES[case] if case in ("copies", "links") else 0):
        raise ValueError(f"{case}: unexpected {digests} fast inventory digests")
    if case in SCALE_CASES:
        count = CASES[case]
        if report.unique_file_bytes != count * (count + 1) // 2:
            raise ValueError(f"{case}: the inventory double-counted or missed data")


def measure(root: Path, case: str, mode: str, destination: Path | None, qt: bool) -> dict:
    metrics = Metrics()
    arguments = {} if mode == "legacy" else {
        "mode": scanner.ScanMode.FAST if mode == "fast" else scanner.ScanMode.FULL,
        "analyze_zip": mode == "deep",
    }
    def scan(roots, cancel, notify=None, **options):
        if mode == "legacy":
            options.pop("mode", None)
            options.pop("analyze_zip", None)
        return scanner.scan_folders(roots, cancel, notify, **(options | arguments))

    if qt:
        from PySide6.QtCore import QSettings
        from qt_ui.application import create_application
        from qt_ui.presentation import prepare_report
        from qt_ui.main_window import MainWindow
        from tools.qt_benchmark import MeasuredWindow, QtBenchmark

        class AuditWindow(MeasuredWindow):
            def __init__(self):
                self.bind_ms = None
                MainWindow.__init__(self, app, settings)

        app = create_application(["StorageCleaner performance audit"])
        app.setQuitOnLastWindowClosed(False)
        settings = QSettings(str(root.parent / "appearance.ini"), QSettings.Format.IniFormat)
        window = AuditWindow()
        window.show()
        app.processEvents()
        probe = QtBenchmark(window, 480_000)
        probe.model.add_roots((root,))
        probe.start_heartbeat()
    started = perf_counter()
    cpu_start = process_time()
    gc_starts = {}
    pauses = []

    def observe_gc(action, details):
        generation = details["generation"]
        if action == "start":
            gc_starts[generation] = perf_counter()
        else:
            duration = (perf_counter() - gc_starts.pop(generation)) * 1000
            if generation == 2 or duration >= 10:
                pauses.append({"generation": generation, "ms": duration, "phase": metrics.phase,
                               "collected": details["collected"], "uncollectable": details["uncollectable"]})

    with ExitStack() as stack:
        gc.callbacks.append(observe_gc)
        stack.callback(gc.callbacks.remove, observe_gc)
        stack.enter_context(metrics.instrument())
        if qt:
            with (
                patch("qt_ui.view_model.scan_folders", metrics.timed(scan, "scan")),
                patch("qt_ui.view_model.prepare_report", metrics.timed(prepare_report, "prepare_ui")),
            ):
                probe.wait_for_idle(probe.model.start_scan)
            probe.heartbeat.stop()
            snapshot = probe.model.snapshot
            if snapshot is None:
                raise RuntimeError(window.notice_label.text())
            report = snapshot.report
        else:
            report = metrics.timed(scan, "scan")((root,), Event())
    elapsed = perf_counter() - started
    cpu = process_time() - cpu_start
    rss = peak_rss_bytes()
    verify(report, case, mode)
    result = {
        "case": case, "mode": mode, "wall_s": elapsed, "cpu_s": cpu,
        "cpu_percent_of_one_core": 100 * cpu / elapsed, "peak_scan_rss": rss,
        "seconds": dict(metrics.seconds), "raw_file_bytes": dict(metrics.bytes),
        "successful_calls": dict(metrics.calls), "gc_pauses": pauses, "qt": None,
    }
    if qt:
        from tools.gui_probe import delay_summary

        result["qt"] = {
            "platform": app.platformName(),
            "heartbeat": delay_summary(probe.delays),
            "bind_ms": window.bind_ms,
        }
        with patch("qt_ui.view_model.scan_folders", scan):
            result["qt"]["cancellation"] = probe.cancellation(snapshot, 50)
        window.close()
        app.processEvents()
    if destination is not None:
        exports = {}
        for extension in ("md", "json"):
            path = destination / f"{mode}-{case}.{extension}"
            started = perf_counter()
            export_report(report, path)
            exports[extension] = {"seconds": perf_counter() - started, "bytes": path.stat().st_size}
        result["exports"] = exports
        result["peak_export_rss"] = peak_rss_bytes()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Сравнение сканирования на синтетических данных.")
    parser.add_argument("case", choices=CASES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--mode", choices=("legacy", "fast", "full", "deep"), default="legacy")
    parser.add_argument("--qt", action="store_true")
    parser.add_argument("--exports", type=Path)
    options = parser.parse_args()
    root = options.directory.resolve(strict=True) / options.case
    if options.generate:
        generate(root, options.case)
        return
    result = measure(root, options.case, options.mode, options.exports, options.qt)
    print(json.dumps({"environment": environment_data(), **result}, ensure_ascii=True))


if __name__ == "__main__":
    main()
