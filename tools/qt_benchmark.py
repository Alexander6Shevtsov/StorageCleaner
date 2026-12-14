import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import perf_counter
from unittest.mock import patch

from PySide6.QtCore import QAbstractAnimation, QEventLoop, QTimer, Qt, Slot, qVersion
from PySide6.QtWidgets import QApplication

from core.scanner import ProgressCallback, scan_folders
from models.scan_result import ScanMode, ScanResult
from qt_ui.application import create_application
from qt_ui.main_window import MainWindow
from qt_ui.navigation import SECTIONS
from qt_ui.presentation import PreparedReport, prepare_report
from services.report_service import JsonValue, export_report, markdown_preview, markdown_report, report_data
from tools.benchmark import environment_data, load_dataset, peak_rss_bytes, validate_report
from tools.generate_test_data import DatasetManifest, new_output_directory
from tools.gui_probe import delay_summary


class MeasuredWindow(MainWindow):
    def __init__(self, application: QApplication) -> None:
        self.bind_ms: float | None = None
        super().__init__(application)

    @Slot(object)
    def show_report(self, prepared: object) -> None:
        started = perf_counter()
        super().show_report(prepared)
        self.bind_ms = (perf_counter() - started) * 1000


@dataclass(slots=True)
class CancelRequest:
    requested_at: float | None = None
    worker_active: bool = False


class QtBenchmark:
    def __init__(self, window: MeasuredWindow, timeout_ms: int) -> None:
        self.window = window
        self.model = window.view_model
        self.timeout_ms = timeout_ms
        self.worker_ms: dict[str, float] = {}
        self.delays: list[float] = []
        self.last_tick = 0.0
        self.heartbeat = QTimer(window)
        self.heartbeat.setTimerType(Qt.TimerType.PreciseTimer)
        self.heartbeat.setInterval(20)
        self.heartbeat.timeout.connect(self.tick)

    def tick(self) -> None:
        current = perf_counter()
        self.delays.append(max((current - self.last_tick) * 1000 - 20, 0))
        self.last_tick = current

    def start_heartbeat(self) -> None:
        self.delays.clear()
        self.last_tick = perf_counter()
        self.heartbeat.start()

    def wait_for_idle(self, action: Callable[[], None]) -> None:
        loop = QEventLoop()
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        self.model.busy_changed.connect(loop.quit)
        try:
            action()
            if self.model.busy:
                timeout.start(self.timeout_ms)
                loop.exec()
            if self.model.busy:
                raise TimeoutError("Фоновая операция не завершилась в срок")
        finally:
            timeout.stop()
            self.model.busy_changed.disconnect(loop.quit)

    def measured_scan(
        self, roots: tuple[Path, ...], cancel: Event,
        notify: ProgressCallback | None = None,
        *, mode: ScanMode, analyze_zip: bool,
    ) -> ScanResult:
        started = perf_counter()
        try:
            return scan_folders(roots, cancel, notify, mode=mode, analyze_zip=analyze_zip)
        finally:
            self.worker_ms["core_scan_ms"] = (perf_counter() - started) * 1000

    def measured_prepare(self, report: ScanResult, cancel: Event) -> PreparedReport:
        started = perf_counter()
        try:
            return prepare_report(report, cancel)
        finally:
            self.worker_ms["prepare_ui_and_preview_ms"] = (perf_counter() - started) * 1000

    def measured_markdown(self, report: ScanResult, limit: int, cancel: Event) -> tuple[str, bool]:
        started = perf_counter()
        try:
            return markdown_preview(report, limit, cancel)
        finally:
            self.worker_ms["markdown_preview_ms"] = (perf_counter() - started) * 1000

    def measured_export(self, report: ScanResult, path: Path) -> None:
        started = perf_counter()
        try:
            export_report(report, path)
        finally:
            self.worker_ms[f"export{path.suffix}_ms"] = (perf_counter() - started) * 1000

    def navigate(self, position: int) -> dict[str, JsonValue]:
        window = self.window
        started = perf_counter()
        window.navigate(position)
        dispatch = perf_counter()
        animation = window.stack.animation
        animated = animation.state() == QAbstractAnimation.State.Running
        if animated:
            loop = QEventLoop()
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            animation.finished.connect(loop.quit)
            timeout.start(1000)
            try:
                loop.exec()
            finally:
                timeout.stop()
                animation.finished.disconnect(loop.quit)
            if animation.state() == QAbstractAnimation.State.Running:
                raise TimeoutError("Переход между разделами не завершился")
        if window.stack.grab().isNull():
            raise RuntimeError("Не удалось отрисовать страницу Qt")
        return {
            "dispatch_ms": (dispatch - started) * 1000,
            "settled_and_grab_ms": (perf_counter() - started) * 1000,
            "animated": animated,
        }

    def table_checks(self, snapshot: PreparedReport) -> dict[str, JsonValue]:
        self.navigate(2)
        table = self.window.duplicates.table
        tree = table.tree
        checks: dict[str, JsonValue] = {}

        def measure(name: str, action: Callable[[], None]) -> None:
            started = perf_counter()
            action()
            changed = perf_counter()
            if table.grab().isNull():
                raise RuntimeError("Пустой снимок таблицы")
            checks[name] = {
                "model_ms": (changed - started) * 1000,
                "with_grab_ms": (perf_counter() - started) * 1000,
                "visible_groups": table.proxy.rowCount(),
            }

        measure("expand_all", table.expand_groups)
        measure("collapse_all", tree.collapseAll)
        digest = snapshot.duplicates[0].summary.digest

        def search() -> None:
            table.search.setText(digest)
            table.apply_search()

        measure("search_full_sha256", search)
        if table.proxy.rowCount() < 1:
            raise ValueError("Поиск по известному SHA-256 не нашёл группу")
        table.search.clear()
        table.apply_search()
        measure("filter_three_copies", lambda: table.filter.setCurrentIndex(2))
        expected = sum((group.summary.copies or 0) >= 3 for group in snapshot.duplicates)
        if table.proxy.rowCount() != expected:
            raise ValueError("Число групп после фильтрации не совпадает с ожидаемым")
        table.filter.setCurrentIndex(0)
        measure("sort_by_size", lambda: tree.sortByColumn(2, Qt.SortOrder.DescendingOrder))
        return checks

    def cancellation(self, previous: PreparedReport, delay_ms: int) -> dict[str, JsonValue]:
        measurement = CancelRequest()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)

        def request() -> None:
            worker = self.model.worker
            if worker is not None:
                measurement.worker_active = worker.isRunning()
                measurement.requested_at = perf_counter()
                self.window.cancel_scan()

        def start() -> None:
            self.model.start_scan()
            timer.start(delay_ms)

        timer.timeout.connect(request)
        self.start_heartbeat()
        try:
            self.wait_for_idle(start)
            observed = perf_counter()
        finally:
            self.heartbeat.stop()
            timer.stop()
        cancelled = self.window.notice_label.text().startswith("Сканирование отменено.")
        preserved = (
            self.model.snapshot is previous and self.window.overview.snapshot is previous
        )
        requested = measurement.requested_at
        if not (cancelled and measurement.worker_active and preserved and requested is not None):
            raise RuntimeError("Отмена активной задачи не подтверждена")
        return {
            "status": "cancelled_while_worker_active",
            "previous_snapshot_preserved": preserved,
            "requested_delay_ms": delay_ms,
            "signal_to_ui_idle_ms": (observed - requested) * 1000,
            "heartbeat": delay_summary(self.delays),
        }

    def run(
        self, data_root: Path, manifest: DatasetManifest, output: Path, delay_ms: int,
    ) -> dict[str, JsonValue]:
        self.window.scan.mode_selector.setCurrentIndex(
            self.window.scan.mode_selector.findData(ScanMode.FULL.value)
        )
        self.window.scan.zip_checkbox.setChecked(True)
        self.model.add_roots((data_root,))
        self.start_heartbeat()
        started = perf_counter()
        with (
            patch("qt_ui.view_model.scan_folders", self.measured_scan),
            patch("qt_ui.view_model.prepare_report", self.measured_prepare),
            patch("qt_ui.presentation.markdown_preview", self.measured_markdown),
        ):
            try:
                self.wait_for_idle(self.model.start_scan)
            finally:
                self.heartbeat.stop()
        ready_ms = (perf_counter() - started) * 1000
        scan_delays = delay_summary(self.delays)
        scan_peak = peak_rss_bytes()
        snapshot = self.model.snapshot
        if snapshot is None:
            raise ValueError(self.window.notice_label.text())
        report_navigation = self.navigate(4)
        stats = snapshot.stats
        validate_report(snapshot.report, data_root, manifest)
        nav = {section: self.navigate(index) for index, (section, _) in enumerate(SECTIONS)}
        table_metrics = self.table_checks(snapshot)
        export_ui: dict[str, JsonValue] = {}
        with patch("qt_ui.view_model.export_report", self.measured_export):
            for suffix in ("json", "md"):
                destination = output / f"report.{suffix}"
                started = perf_counter()
                self.wait_for_idle(lambda: self.model.start_export(destination))
                export_ui[suffix] = (perf_counter() - started) * 1000
                if not self.window.notice_label.text().startswith("Отчёт сохранён:"):
                    raise ValueError(self.window.notice_label.text())
        payload: object = json.loads((output / "report.json").read_text(encoding="utf-8"))
        if payload != report_data(snapshot.report):
            raise ValueError("Экспортированный JSON не совпадает с данными отчёта")
        if (output / "report.md").read_text(encoding="utf-8") != markdown_report(snapshot.report):
            raise ValueError("Экспортированный Markdown не совпадает с полным отчётом")
        cancellation = self.cancellation(snapshot, delay_ms)
        return {
            "status": "completed", "environment": environment_data(), "qt": qVersion(),
            "profile": manifest["profile"], "file_count": stats.files,
            "logical_bytes": stats.logical_bytes, "expected_results_verified": True,
            "directory": str(data_root), "core_and_render_phases_ms": self.worker_ms,
            "logical_mib_per_second": stats.logical_bytes / 1024**2
            / (self.worker_ms["core_scan_ms"] / 1000),
            "peak_rss_after_scan_bytes": scan_peak,
            "peak_process_rss_bytes": peak_rss_bytes(),
            "scan_until_ui_ready_ms": ready_ms, "snapshot_binding_ms": self.window.bind_ms,
            "first_report_navigation": report_navigation,
            "full_scan_heartbeat_delay": scan_delays, "navigation": nav,
            "table": table_metrics, "export_until_ui_idle_ms": export_ui,
            "exports_verified": True, "cancellation": cancellation,
        }


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Один нативный прогон Qt/Cocoa.")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--cancel-delay-ms", type=int, default=1)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    options = parser.parse_args(arguments)
    if sys.platform != "darwin" or options.cancel_delay_ms < 0 or options.timeout_seconds < 1:
        parser.error("Требуются macOS и корректные параметры таймеров")
    root, manifest = load_dataset(options.dataset)
    target = options.destination.parent.resolve(strict=True) / options.destination.name
    if target.is_relative_to(options.dataset.resolve(strict=True)):
        parser.error("Результаты должны находиться вне набора данных")
    application = create_application(["StorageCleaner benchmark", "-platform", "cocoa"])
    if application.platformName() != "cocoa":
        parser.error("Требуется нативная платформа Cocoa")
    with new_output_directory(target) as (output, _):
        with (output / ".gitignore").open("x", encoding="utf-8") as stream:
            stream.write("*\n")
        window = MeasuredWindow(application)
        window.show()
        application.processEvents()
        baseline = peak_rss_bytes()
        probe = QtBenchmark(window, options.timeout_seconds * 1000)
        try:
            metrics = probe.run(root, manifest, output, options.cancel_delay_ms)
        finally:
            window.close()
            if window.view_model.busy:
                application.setQuitOnLastWindowClosed(False)
                try:
                    probe.wait_for_idle(lambda: None)
                except TimeoutError:
                    worker = window.view_model.worker
                    if worker is not None:
                        worker.wait()
                    application.processEvents()
            application.processEvents()
        metrics["baseline_process_peak_rss_bytes"] = baseline
        metrics["window_closed"] = not window.isVisible()
        metrics["worker_active_at_exit"] = window.view_model.busy
        metrics["qt_platform"] = application.platformName()
        metrics["device_pixel_ratio"] = window.devicePixelRatioF()
        with (output / "metrics.json").open("x", encoding="utf-8") as stream:
            json.dump(metrics, stream, ensure_ascii=False, indent=2)
    print(output / "metrics.json")


if __name__ == "__main__":
    main()
