import argparse
import gc
import hashlib
import heapq
import json
import os
import resource
import sqlite3
import subprocess
from array import array
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter, process_time

from core.hashing import hash_file, partial_hash_file, read_fingerprint
from core.macos_files import without_materialization
from tools.benchmark import peak_rss_bytes


def measure_gc(count: int, thresholds: tuple[int, ...] | None) -> dict:
    from tools.storage_analysis_benchmark import inventory_fixture

    previous = gc.get_threshold()
    initial = gc.get_stats()
    pauses = []
    starts = {}

    def observe(action, details):
        generation = details["generation"]
        if action == "start":
            starts[generation] = perf_counter()
        else:
            elapsed = (perf_counter() - starts.pop(generation)) * 1000
            if generation == 2 or elapsed > 10:
                pauses.append({"ms": elapsed, **details})

    gc.callbacks.append(observe)
    started = perf_counter()
    try:
        if thresholds is not None:
            gc.set_threshold(*thresholds)
        report = inventory_fixture(count)
        built = perf_counter()
        rss = peak_rss_bytes()
        tracked = gc.get_objects()
        types = Counter(type(item).__qualname__ for item in tracked)
        del tracked, report
    finally:
        gc.callbacks.remove(observe)
        gc.set_threshold(*previous)
    stats = [{key: value - old[key] for key, value in new.items()}
             for old, new in zip(initial, gc.get_stats(), strict=True)]
    return {"files": count, "thresholds": thresholds or previous, "restored": gc.get_threshold(),
            "build_s": built - started, "peak_rss": rss, "tracked_types": types.most_common(12),
            "gc_stats": stats, "pauses": pauses}


def key(index: int) -> int:
    return index * 104_729 % (8 * 1024**3)


def filename(index: int) -> str:
    return f"/synthetic/area-{index // 10_000}/folder-{index // 100}/asset-{index:07d}.bin"


def measure_layout(count: int, layout: str) -> dict:
    started = perf_counter()
    with TemporaryDirectory(prefix="storage-layout-") as temporary:
        if layout == "sqlite":
            database = Path(temporary) / "inventory.db"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("CREATE TABLE inventory(ordinal INTEGER PRIMARY KEY, size INTEGER, path TEXT)")
                connection.executemany("INSERT INTO inventory VALUES (?, ?, ?)",
                                       ((index, key(index), filename(index)) for index in range(count)))
                connection.execute("CREATE INDEX rank ON inventory(size DESC, ordinal DESC)")
                connection.commit()
                built = perf_counter()
                page = connection.execute(
                    "SELECT size, ordinal FROM inventory ORDER BY size DESC, ordinal DESC LIMIT 200"
                ).fetchall()
            payload = database.stat().st_size
        else:
            sizes = array("Q")
            offsets = array("Q", [0])
            paths = bytearray()
            for index in range(count):
                sizes.append(key(index))
                paths.extend(filename(index).encode())
                offsets.append(len(paths))
            built = perf_counter()
            page = heapq.nlargest(200, ((size, index) for index, size in enumerate(sizes)))
            payload = len(paths) + sizes.itemsize * len(sizes) + offsets.itemsize * len(offsets)
        elapsed = perf_counter()
    return {"files": count, "layout": layout, "build_s": built - started,
            "page_s": elapsed - built, "peak_rss": peak_rss_bytes(), "payload_bytes": payload,
            "page_checksum": hashlib.sha256(repr(page).encode()).hexdigest()}


def digest(job):
    path, fingerprint, partial = job
    with without_materialization():
        if partial:
            return partial_hash_file(path, fingerprint, Event()).hex()
        return hash_file(path, Event(), fingerprint)[0]


def measure_hash(root: Path, partial: bool, executor: str, workers: int) -> dict:
    with without_materialization():
        jobs = [(path, read_fingerprint(path), partial) for path in sorted(root.glob("*/*.bin"))]
    if not jobs:
        raise ValueError("Expected generated *.bin fixtures")
    cpu = process_time()
    started = perf_counter()
    if executor == "serial":
        results = list(map(digest, jobs))
    else:
        pool_type = ThreadPoolExecutor if executor == "threads" else ProcessPoolExecutor
        with pool_type(max_workers=workers) as pool:
            results = list(pool.map(digest, jobs, buffersize=workers * 2))
    return {"files": len(jobs), "executor": executor, "workers": workers, "partial": partial,
            "seconds": perf_counter() - started, "cpu_s": process_time() - cpu,
            "child_cpu_s": sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2]),
            "parent_peak_rss": peak_rss_bytes(),
            "digest_checksum": hashlib.sha256("".join(results).encode()).hexdigest()}


def measure_cycles(root: Path, count: int) -> dict:
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings

    from models.scan_result import ScanMode, ScanScope
    from qt_ui.application import create_application
    from qt_ui.main_window import MainWindow
    from qt_ui.navigation import Section
    from tools.qt_benchmark import QtBenchmark
    from tools.storage_analysis_benchmark import wait_for

    application = create_application(["StorageCleaner repeated scan"])
    application.setQuitOnLastWindowClosed(False)

    def resident_mib() -> float:
        output = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True)
        return int(output) / 1024

    with TemporaryDirectory(prefix="storage-cycles-") as directory:
        settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(application, settings)
        window.show()
        application.processEvents()
        probe = QtBenchmark(window, 120_000)
        probe.model.update_scope(ScanScope.FOLDERS)
        probe.model.update_scan_policy(ScanMode.FAST, False)
        probe.model.add_roots((root,))
        cycles = []
        for _ in range(count):
            probe.delays.clear()
            started = perf_counter()
            probe.start_heartbeat()
            probe.wait_for_idle(probe.model.start_scan)
            probe.heartbeat.stop()
            duration = perf_counter() - started
            snapshot = probe.model.snapshot
            if snapshot is None or not snapshot.report.inventory or snapshot.report.issues:
                raise RuntimeError(window.notice_label.text())
            delays = sorted(probe.delays)
            cycles.append({"files": snapshot.report.file_count, "seconds": duration,
                           "delay_ms_p99": delays[(99 * len(delays) - 1) // 100] if delays else None})
            del snapshot
            for page in (window.results.large_files, window.results.folders):
                window.results.tabs.setCurrentWidget(page)
                wait_for(lambda: window.results.storage_worker.worker is None)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            cycles[-1]["resident_mib"] = resident_mib()
        cancellation = probe.cancellation(probe.model.snapshot, 50)
        window.navigate(Section.SCAN)
        probe.model.start_scan()
        if not probe.model.busy:
            raise RuntimeError("Expected an active rescan at close")
        window.close()
        wait_for(lambda: not window.isVisible())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        with subprocess.Popen(["ps", "-axo", "pid=,ppid="], stdout=subprocess.PIPE, text=True) as monitor:
            output, _ = monitor.communicate()
        children = [pid for pid, parent in (map(int, row.split()) for row in output.splitlines())
                    if parent == os.getpid() and pid != monitor.pid]
        return {"platform": application.platformName(), "cycles": cycles, "cancellation": cancellation,
                "scan_worker_joined": probe.model.worker is None,
                "storage_worker_joined": window.results.storage_worker.worker is None,
                "snapshot_released": probe.model.snapshot is None,
                "remaining_child_processes": children,
                "resident_after_close_mib": resident_mib(), "peak_rss": peak_rss_bytes()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated performance experiments on generated data")
    commands = parser.add_subparsers(dest="experiment", required=True)
    garbage = commands.add_parser("gc")
    garbage.add_argument("--files", type=int, default=1_000_000)
    garbage.add_argument("--thresholds", nargs=3, type=int)
    layout = commands.add_parser("layout")
    layout.add_argument("representation", choices=("sqlite", "array"))
    layout.add_argument("--files", type=int, default=1_000_000)
    hashing = commands.add_parser("hash")
    hashing.add_argument("fixture", type=Path)
    hashing.add_argument("executor", choices=("serial", "threads", "processes"))
    hashing.add_argument("--workers", type=int, default=2)
    hashing.add_argument("--partial", action="store_true")
    cycles = commands.add_parser("cycles")
    cycles.add_argument("fixture", type=Path)
    cycles.add_argument("--repeat", type=int, default=3)
    options = parser.parse_args()
    if options.experiment == "gc":
        result = measure_gc(options.files, options.thresholds)
    elif options.experiment == "layout":
        result = measure_layout(options.files, options.representation)
    elif options.experiment == "hash":
        result = measure_hash(options.fixture, options.partial, options.executor, options.workers)
    else:
        result = measure_cycles(options.fixture, options.repeat)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
