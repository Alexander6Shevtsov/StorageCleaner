import argparse
import gc
import json
from contextlib import ExitStack
from functools import wraps
from pathlib import Path
from statistics import median
from threading import get_ident
from time import perf_counter, thread_time
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer, Qt, Slot
from PySide6.QtTest import QTest

from core import scanner
from models.scan_result import ScanMode, ScanScope
from qt_ui import view_model
from qt_ui.application import CleanerApplication, create_application
from qt_ui.main_window import MainWindow
from tools.benchmark import environment_data, peak_rss_bytes

PERIOD_MS = 16


class ScanTrace:
    def __init__(self) -> None:
        self.started = perf_counter()
        self.previous_beat = self.started
        self.gui = get_ident()
        self.beats: list[tuple[float, float]] = []
        self.phases: list[dict] = []
        self.gc_starts: dict[int, tuple[int, float]] = {}
        self.collections: list[dict] = []
        self.ui_events: list[dict] = []
        self.progress_render: dict[str, dict[str, int | float]] = {}

    def now(self) -> float:
        return (perf_counter() - self.started) * 1000

    def heartbeat(self) -> None:
        now = perf_counter()
        self.beats.append(((self.previous_beat - self.started) * 1000, (now - self.started) * 1000))
        self.previous_beat = now

    def measure(self, name, function, events):
        @wraps(function)
        def timed(*args, **kwargs):
            before = self.now()
            cpu = thread_time()
            try:
                return function(*args, **kwargs)
            finally:
                end = self.now()
                if events is self.phases or end - before >= 10:
                    events.append({
                        "name": name, "start_ms": before, "end_ms": end,
                        "thread_cpu_ms": (thread_time() - cpu) * 1000,
                    })

        return timed

    def track_gc(self, event: str, info: dict) -> None:
        thread = get_ident()
        generation = info["generation"]
        now = self.now()
        if event == "start":
            self.gc_starts[thread] = generation, now
        elif (previous := self.gc_starts.pop(thread, None)) is not None:
            if now - previous[1] >= 10:
                self.collections.append({
                    "generation": generation, "thread": "gui" if thread == self.gui else "worker",
                    "start_ms": previous[1], "end_ms": now, "collected": info["collected"],
                })

    def wrap_notify(self, function):
        def notify(application, receiver, event):
            if get_ident() != self.gui:
                return function(application, receiver, event)
            before = self.now()
            cpu = thread_time()
            try:
                return function(application, receiver, event)
            finally:
                after = self.now()
                if after - before >= 20:
                    self.ui_events.append({
                        "name": event.type().name, "receiver": type(receiver).__name__,
                        "start_ms": before, "end_ms": after, "thread_cpu_ms": (thread_time() - cpu) * 1000,
                    })

        return notify

    def measure_progress(self, name, function):
        metrics = {"calls": 0, "wall_ms": 0.0, "thread_cpu_ms": 0.0}
        self.progress_render[name] = metrics

        @wraps(function)
        def timed(value):
            started = perf_counter()
            cpu = thread_time()
            try:
                function(value)
            finally:
                metrics["calls"] += 1
                metrics["wall_ms"] += (perf_counter() - started) * 1000
                metrics["thread_cpu_ms"] += (thread_time() - cpu) * 1000

        return timed

    def summary(self) -> dict:
        longest = sorted(self.beats, key=lambda beat: beat[1] - beat[0], reverse=True)
        slow = []
        for before, after in longest[:5]:
            slow.append({
                "start_ms": before, "end_ms": after, "delay_ms": max(after - before - PERIOD_MS, 0),
                "phases": [item["name"] for item in self.phases
                           if before < item["end_ms"] and item["start_ms"] < after],
                "gc": [item for item in self.collections
                       if before < item["end_ms"] and item["start_ms"] < after],
                "gui_events": [item for item in self.ui_events
                               if before < item["end_ms"] and item["start_ms"] < after],
            })
        cutoff = min(len(longest) // 20, len(longest) - 1)
        low, high = longest[cutoff]
        return {
            "heartbeat_samples": len(longest), "heartbeat_p95_delay_ms": max(high - low - PERIOD_MS, 0),
            "longest_heartbeat_gaps": slow, "phases": self.phases, "gc_over_10ms": self.collections,
        }


def compare_run(dataset: Path, expected: int, timeout: int, *, profile_progress: bool = False) -> dict:
    application = create_application(["StorageCleaner comparison", "-platform", "cocoa"])
    if application.platformName() != "cocoa":
        raise RuntimeError("The benchmark requires native Cocoa.")
    application.setQuitOnLastWindowClosed(False)
    window = MainWindow(application)
    window.theme.set_mode("light")
    window.resize(1040, 730)
    screen = min(application.screens(), key=lambda candidate: (candidate.devicePixelRatio(), candidate.name()))
    window.setScreen(screen)
    window.move(screen.availableGeometry().center() - window.rect().center())
    window.show()
    baseline_layout = window.stack.count() == 6
    scan_section, results_section = (1, 2) if baseline_layout else (0, 1)
    selector = window.scan.scope_selector
    selector.setCurrentIndex(selector.findData(ScanScope.FOLDERS.value))
    model = window.view_model
    model.add_roots((dataset,))
    window.navigate(scan_section)
    QTest.qWait(250)
    if model.scan_mode != ScanMode.FAST or model.analyze_zip:
        raise RuntimeError("The benchmark requires fast scanning without ZIP analysis.")

    trace = ScanTrace()
    loop = QEventLoop()
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    heartbeat = QTimer(timerType=Qt.TimerType.PreciseTimer, interval=PERIOD_MS)
    heartbeat.timeout.connect(trace.heartbeat)
    ready = None

    @Slot(bool)
    def finished(busy: bool) -> None:
        nonlocal ready
        if not busy:
            ready = trace.now()
            QTimer.singleShot(40, loop.quit)

    model.busy_changed.connect(finished)
    with ExitStack() as stack:
        for name in (
            "_collect_candidates", "_count_sizes", "_select_hash_candidates",
            "_validate_inventory", "_analyze_duplicates", "find_exact_duplicates",
        ):
            stack.enter_context(patch.object(scanner, name, trace.measure(name, getattr(scanner, name), trace.phases)))
        for name in ("scan_folders", "prepare_report"):
            stack.enter_context(patch.object(view_model, name, trace.measure(name, getattr(view_model, name), trace.phases)))
        stack.enter_context(patch.object(CleanerApplication, "notify", trace.wrap_notify(CleanerApplication.notify)))
        if profile_progress:
            for name, signal, slot in (
                ("progress", model.progress_changed, window.show_progress),
                ("elapsed", model.elapsed_changed, window.show_elapsed),
            ):
                measured = trace.measure_progress(name, slot)
                signal.disconnect(slot)
                stack.callback(signal.connect, slot)
                signal.connect(measured)
                stack.callback(signal.disconnect, measured)
        gc.callbacks.append(trace.track_gc)
        stack.callback(gc.callbacks.remove, trace.track_gc)
        deadline.start(timeout * 1000)
        trace.previous_beat = perf_counter()
        heartbeat.start()
        started = trace.now()
        window.scan.start_button.click()
        if model.busy:
            loop.exec()
        heartbeat.stop()
        deadline.stop()
    if ready is None:
        worker = model.worker
        window.close()
        if worker is not None:
            worker.wait(5000)
            application.processEvents()
        raise TimeoutError("Cocoa scan did not complete before the deadline.")
    if model.snapshot is None:
        message = window.notice_label.text()
        window.close()
        raise RuntimeError(message or "The scan produced no report.")
    snapshot = model.snapshot
    actual = snapshot.stats.files, snapshot.stats.logical_bytes, snapshot.stats.duplicate_groups, snapshot.stats.issues
    if actual != (expected, 8 * expected, 0, 0):
        raise RuntimeError(f"Unexpected synthetic scan result: {actual}")
    navigation = []
    for _ in range(10):
        window.navigate(scan_section)
        before = perf_counter()
        window.navigate(results_section)
        application.processEvents()
        if window.stack.grab().isNull():
            raise RuntimeError("The results view did not render.")
        navigation.append((perf_counter() - before) * 1000)
    metrics = trace.summary()
    if profile_progress:
        metrics["progress_render"] = trace.progress_render
    metrics.update({
        "files": expected, "ready_ms": ready - started, "peak_rss_bytes": peak_rss_bytes(),
        "navigation_ms": median(navigation), "device_pixel_ratio": window.devicePixelRatioF(),
        "qt_platform": application.platformName(), "environment": environment_data(),
    })
    model.busy_changed.disconnect(finished)
    window.close()
    return metrics


def main() -> None:
    arguments = argparse.ArgumentParser(description="Measure a native scan of a tiny-N synthetic fixture.")
    arguments.add_argument("dataset", type=Path)
    arguments.add_argument("--files", type=int, required=True)
    arguments.add_argument("--timeout", type=int, default=360)
    arguments.add_argument("--profile-progress", action="store_true")
    options = arguments.parse_args()
    metrics = compare_run(
        options.dataset.resolve(strict=True), options.files, options.timeout,
        profile_progress=options.profile_progress,
    )
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
