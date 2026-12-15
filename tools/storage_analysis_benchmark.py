import argparse
import gc
import json
import os
import resource
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter, process_time

from PySide6.QtCore import QEventLoop, QSettings, QTimer, Qt

SOURCE = Path(__file__).resolve().parents[1]


def milliseconds(start):
    return round((perf_counter() - start) * 1000, 3)


def peak_mib():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2)


def current_mib():
    measured = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True)
    return round(int(measured) / 1024, 2)


def wait_for(condition):
    if condition():
        return
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(2)
    poll.timeout.connect(lambda: loop.quit() if condition() else None)
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    poll.start()
    deadline.start(30_000)
    loop.exec()
    if not condition():
        raise RuntimeError("Timed out waiting for a benchmark task")


def inventory_fixture(count):
    from models.scan_result import FileFingerprint, FileRecord, ScanIssue, ScanMode, ScanResult

    root = Path("/synthetic-storage")
    storage_fields = hasattr(FileRecord, "allocated_blocks")
    shared_directory = hasattr(FileRecord, "directory")

    def records():
        for index in range(count):
            if index % 100 == 0:
                folder = root / f"area-{index // 10_000:03d}" / f"folder-{index // 100:05d}"
                prefix = f"Synthetic storage/{folder.parent.name}/{folder.name}"
            stem = "capture" if index % 4 == 0 else "asset"
            extension = "mov" if index % 3 == 0 else "bin"
            name = f"{stem}-{index:07d}.{extension}"
            size = (index * 104_729) % (8 * 1024**3)
            fingerprint = FileFingerprint(1, index + 1, size, 1_760_000_000 * 10**9, 0, 1)
            if shared_directory:
                blocks = 8 if index % 25 == 0 else (size + 511) // 512
                yield FileRecord(directory=folder, name=name, file=f"{prefix}/{name}",
                                 fingerprint=fingerprint, allocated_blocks=blocks, scan_root=root)
            elif storage_fields:
                path = folder / name
                name = path.name
                blocks = 8 if index % 25 == 0 else (size + 511) // 512
                yield FileRecord(path, f"{prefix}/{name}", None, fingerprint,
                                 allocated_blocks=blocks, scan_root=root)
            else:
                path = folder / name
                name = path.name
                yield FileRecord(path, f"{prefix}/{name}", None, fingerprint)

    return ScanResult(
        datetime(2026, 1, 1, tzinfo=timezone.utc), ("Synthetic storage",), tuple(records()), (), (),
        tuple(ScanIssue(f"Excluded/area-{index:03d}", "Fixture permission denied", "access")
              for index in range(150)), scan_roots=(root,), mode=ScanMode.FAST, zip_analyzed=False,
    )


def sample(source, count, strategy):
    sys.path.insert(0, str(source))
    from qt_ui.application import create_application
    from qt_ui.main_window import MainWindow
    from qt_ui.navigation import Section
    from qt_ui.presentation import prepare_report
    from qt_ui.tasks import TaskThread

    phase = "fixture"
    pauses = []
    starts = {}
    cpu_start = process_time()
    wall_start = perf_counter()

    def gc_callback(action, details):
        generation = details["generation"]
        if action == "start":
            starts[generation] = perf_counter()
        else:
            elapsed = milliseconds(starts.pop(generation))
            if elapsed >= 10 or generation == 2:
                pauses.append({"phase": phase, "generation": generation, "ms": elapsed,
                               "collected": details["collected"], "uncollectable": details["uncollectable"]})

    gc.callbacks.append(gc_callback)
    try:
        report = inventory_fixture(count)
        metrics = {"files": count, "fixture_peak_rss_mib": peak_mib(),
                   "fixture_duration_ms": milliseconds(wall_start), "gc_thresholds": gc.get_threshold()}
        if strategy:
            phase = strategy
            started = perf_counter()
            if strategy == "full-sort":
                first = sorted(report.inventory, key=lambda record: record.size, reverse=True)[:200]
            else:
                from core.storage_analysis import FileQuery, select_files
                first = select_files(report.inventory, FileQuery(), Event()).records
            metrics.update(strategy=strategy, duration_ms=milliseconds(started),
                           rows=len(first), peak_rss_mib=peak_mib(), gc_pauses_ge_10_ms=pauses)
            return metrics
        with TemporaryDirectory(prefix="storage-benchmark-") as directory:
            application = create_application(["StorageCleaner benchmark"])
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(application, settings, None)
            window.show()
            application.processEvents()
            metrics["platform"] = application.platformName()
            results = window.results
            heartbeat = QTimer()
            heartbeat.setTimerType(Qt.TimerType.PreciseTimer)
            heartbeat.setInterval(10)
            beats = []
            last_beat = perf_counter()

            def beat():
                nonlocal last_beat
                beats.append(milliseconds(last_beat))
                last_beat = perf_counter()

            heartbeat.timeout.connect(beat)
            heartbeat.start()

            def run_phase(name, operation):
                nonlocal phase, last_beat
                phase = name
                application.processEvents()
                beats.clear()
                last_beat = started = perf_counter()
                cpu = process_time()
                operation()
                cpu_ms = (process_time() - cpu) * 1000
                duration = milliseconds(started)
                received = len(beats)
                wait_for(lambda: len(beats) > received)
                ordered = sorted(beats)
                metrics[name] = {
                    "duration_ms": duration, "cpu_ms": round(cpu_ms, 3), "heartbeat_samples": len(beats),
                    "p50_heartbeat_ms": statistics.median(beats),
                    "p95_heartbeat_ms": ordered[(95 * len(beats) - 1) // 100],
                    "p99_heartbeat_ms": ordered[(99 * len(beats) - 1) // 100],
                    "max_heartbeat_ms": max(beats),
                }

            def prepare():
                worker = TaskThread(lambda cancel, _: prepare_report(report, cancel), window)
                finished = []
                worker.finished.connect(lambda: finished.append(True))
                worker.start()
                wait_for(lambda: finished)
                if worker.outcome.error:
                    raise RuntimeError(worker.outcome.error)
                window.show_report(worker.outcome.value)
                window.navigate(Section.RESULTS)
                application.processEvents()
                worker.deleteLater()

            def measure_cancel(operation):
                requested = []

                def cancel():
                    requested.append(perf_counter())
                    worker.cancel.set()

                worker = TaskThread(operation, window)
                finished = []
                worker.finished.connect(lambda: finished.append(perf_counter()))
                worker.start()
                QTimer.singleShot(4, cancel)
                wait_for(lambda: finished and requested)
                worker.deleteLater()
                return {
                    "delay_ms": round(max(0, finished[0] - requested[0]) * 1000, 3),
                    "cancelled": worker.outcome.cancelled,
                }

            def switch(first, second):
                timings = []
                for page in (first, second) * 6:
                    started = perf_counter()
                    results.tabs.setCurrentWidget(page)
                    page.repaint()
                    application.processEvents()
                    timings.append(milliseconds(started))
                return {"median_ms": statistics.median(timings), "max_ms": max(timings)}

            def scroll(table):
                timings = []
                bar = table.verticalScrollBar()
                for index in range(1, 31):
                    started = perf_counter()
                    bar.setValue(index * bar.maximum() // 30)
                    table.viewport().repaint()
                    application.processEvents()
                    timings.append(milliseconds(started))
                return {"p95_ms": sorted(timings)[28], "max_ms": max(timings), "range": bar.maximum()}

            run_phase("shared_results", prepare)
            metrics["shared_peak_rss_mib"] = peak_mib()
            phase = "shared_cancel"
            metrics[phase] = measure_cancel(lambda cancel, _: prepare_report(report, cancel))
            phase = "legacy_ui"
            metrics["legacy_tabs"] = switch(results.duplicates, results.issues)
            metrics["issues_scroll"] = scroll(results.issues.tree)
            if hasattr(results, "large_files"):
                from core.storage_analysis import FileQuery, analyze_folders, select_files

                files, folders = results.large_files, results.folders

                def open_files():
                    results.tabs.setCurrentWidget(files)
                    wait_for(lambda: files.page is not None)

                def open_folders():
                    results.tabs.setCurrentWidget(folders)
                    wait_for(lambda: folders.analysis is not None)

                run_phase("files_first_page", open_files)
                metrics["files_scroll"] = scroll(files.table)
                run_phase("files_next_page", lambda: (files.next.click(), wait_for(lambda: files.page is not None)))
                run_phase("files_sort", lambda: (files.sort(1), wait_for(lambda: files.page is not None)))

                def filter_files():
                    files.minimum.setValue(16)
                    files.name.setText("capture")
                    files.extension.setText("mov")
                    files.path.setText("area")
                    files.load()
                    wait_for(lambda: files.page is not None)

                run_phase("files_filter", filter_files)
                metrics["filter_matches"] = files.page.matches
                run_phase("folders_first_view", open_folders)
                folders.open_folder(folders.model.index(0, 0))
                if folders.model.rowCount() > 1:
                    folders.open_folder(folders.model.index(0, 0))
                run_phase("folders_sort", lambda: folders.sort(1))
                metrics["folders_scroll"] = scroll(folders.table)
                metrics["storage_tabs"] = switch(files, folders)
                phase = "files_cancel"
                metrics[phase] = measure_cancel(
                    lambda cancel, _: select_files(report.inventory, FileQuery(path="area"), cancel),
                )
                phase = "folders_cancel"
                metrics[phase] = measure_cancel(lambda cancel, _: analyze_folders(report, cancel))

            metrics["peak_rss_mib"] = peak_mib()
            metrics["resident_with_report_mib"] = current_mib()
            heartbeat.stop()
            window.close()
            application.processEvents()
            del report
            metrics["resident_after_close_mib"] = current_mib()
            metrics["gc_pauses"] = pauses
            metrics["cpu_ms"] = (process_time() - cpu_start) * 1000
            metrics["wall_ms"] = milliseconds(wall_start)
            return metrics
    finally:
        gc.callbacks.remove(gc_callback)


def main():
    parser = argparse.ArgumentParser(description="Compare StorageCleaner Results with a Git archive of main")
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--files", type=int, nargs="+", default=[100_000, 500_000, 1_000_000])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--platform", default="cocoa")
    parser.add_argument("--strategy", choices=("bounded-page", "full-sort"))
    parser.add_argument("--single", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.single:
        print(json.dumps(sample(options.source.resolve(), options.files[0], options.strategy)))
        return
    env = {**os.environ, "QT_QPA_PLATFORM": options.platform}
    runs = []
    sources = [("feature", options.source)] if options.baseline is None else [
        ("main", options.baseline), ("feature", options.source),
    ]
    for count in options.files:
        for run in range(1, options.repeat + 1):
            for label, source in sources:
                command = [
                    sys.executable, "-B", __file__, "--single", "--files", str(count), "--source", str(source),
                ]
                if options.strategy:
                    command.extend(("--strategy", options.strategy))
                output = subprocess.check_output(command, env=env, text=True)
                runs.append({"checkout": label, "run": run, **json.loads(output)})
                print(f"{label}, {count:,}, run {run}: done", file=sys.stderr)
    print(json.dumps({"python": sys.version.split()[0], "platform": options.platform, "runs": runs}, indent=2))


if __name__ == "__main__":
    main()
