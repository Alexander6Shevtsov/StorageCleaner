import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from time import perf_counter

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from core.errors import check_cancel
from core.hashing import validate_file
from core.scanner import scan_folders
from models.scan_result import FileRecord, ScanProgress
from qt_ui.presentation import PreparedReport, prepare_report
from qt_ui.tasks import ProgressSink, TaskOperation, TaskProgress, TaskThread
from services.report_service import export_report


class CleanerViewModel(QObject):
    roots_changed = Signal()
    busy_changed = Signal(bool)
    report_ready = Signal(object)
    progress_changed = Signal(object)
    elapsed_changed = Signal(float)
    notice = Signal(str, bool)
    close_ready = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.roots: tuple[Path, ...] = ()
        self.snapshot: PreparedReport | None = None
        self.worker: TaskThread | None = None
        self.task_kind = ""
        self.closing = False
        self.started_at = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(75)
        self.timer.timeout.connect(self.poll_progress)

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def add_roots(self, paths: tuple[Path, ...]) -> None:
        if self.busy or self.closing:
            return
        roots = list(self.roots)
        for path in paths:
            absolute = Path(os.path.abspath(path))
            if absolute not in roots:
                roots.append(absolute)
        self.roots = tuple(roots)
        self.roots_changed.emit()

    def remove_roots(self, positions: tuple[int, ...]) -> None:
        if self.busy or self.closing:
            return
        self.roots = tuple(
            path for position, path in enumerate(self.roots)
            if position not in positions
        )
        self.roots_changed.emit()

    @Slot()
    def start_scan(self) -> None:
        if self.busy or self.closing:
            return
        if not self.roots:
            self.notice.emit("Добавьте хотя бы одну папку для сканирования.", True)
            return
        roots = self.roots

        def operation(cancel: Event, publish: ProgressSink) -> PreparedReport:
            publish(TaskProgress("Сбор списка файлов"))

            def notify(update: ScanProgress) -> None:
                publish(TaskProgress(
                    "Чтение файлов и проверка SHA-256 / ZIP",
                    max(update.current - 1, 0), update.total, update.file,
                ))

            report = scan_folders(roots, cancel, notify)
            publish(TaskProgress("Подготовка таблиц и отчёта"))
            prepared = prepare_report(report, cancel)
            check_cancel(cancel)
            return prepared

        self.begin_task(operation, "scan")

    def start_export(self, destination: Path) -> None:
        snapshot = self.snapshot
        if self.busy or self.closing or snapshot is None:
            return
        report = snapshot.report

        def operation(cancel: Event, publish: ProgressSink) -> Path:
            check_cancel(cancel)
            publish(TaskProgress("Формирование и сохранение отчёта"))
            export_report(report, destination)
            return destination

        self.begin_task(operation, "export")

    def reveal_file(self, record: FileRecord) -> None:
        if sys.platform != "darwin" or not record.path.is_absolute():
            self.notice.emit("Для этого пути показ в Finder недоступен.", True)
            return

        def operation(cancel: Event, publish: ProgressSink) -> Path:
            check_cancel(cancel)
            publish(TaskProgress("Проверка расположения файла"))
            try:
                validate_file(record.path, record.fingerprint)
            except (OSError, ValueError) as failure:
                raise OSError(
                    "Файл перемещён, изменился или больше недоступен."
                ) from failure
            subprocess.run(
                ["/usr/bin/open", "-R", str(record.path)],
                check=True, timeout=10, capture_output=True,
            )
            return record.path

        self.begin_task(operation, "reveal")

    def begin_task(self, operation: TaskOperation, kind: str) -> None:
        if self.busy or self.closing:
            return
        worker = TaskThread(operation, self)
        self.worker = worker
        self.task_kind = kind
        self.started_at = perf_counter()
        worker.finished.connect(self.finish_task)
        self.busy_changed.emit(True)
        notices = {
            "scan": "Сканирование выполняется только для чтения.",
            "export": "Сохраняем новый файл отчёта…",
            "reveal": "Проверяем расположение файла…",
        }
        self.notice.emit(notices[kind], False)
        self.progress_changed.emit(TaskProgress(
            "Сбор списка файлов" if kind == "scan" else "Экспорт отчёта"
        ))
        self.timer.start()
        worker.start()

    @Slot()
    def poll_progress(self) -> None:
        worker = self.worker
        if worker is not None:
            update = worker.take_progress()
            if update is not None:
                self.progress_changed.emit(update)
            self.elapsed_changed.emit(perf_counter() - self.started_at)

    @Slot()
    def cancel_scan(self) -> None:
        worker = self.worker
        if worker is not None and self.task_kind == "scan":
            worker.cancel.set()
            self.notice.emit("Запрошена отмена. Ожидаем завершения чтения…", False)

    def request_close(self) -> bool:
        self.closing = True
        if not self.busy:
            return True
        self.cancel_scan()
        if self.task_kind == "export":
            self.notice.emit("Окно закроется после завершения экспорта…", False)
        return False

    @Slot()
    def finish_task(self) -> None:
        worker = self.worker
        if worker is None:
            return
        self.poll_progress()
        self.timer.stop()
        outcome = worker.outcome
        cancelled = outcome.cancelled or (
            self.task_kind == "scan" and worker.cancel.is_set()
        )
        self.worker = None
        kind = self.task_kind
        self.task_kind = ""
        worker.deleteLater()
        if self.closing:
            self.busy_changed.emit(False)
            self.close_ready.emit()
            return
        if cancelled:
            suffix = (
                " Показан предыдущий завершённый результат."
                if self.snapshot is not None else " Неполный отчёт не сохранён."
            )
            self.notice.emit("Сканирование отменено." + suffix, False)
        elif outcome.error:
            self.notice.emit(outcome.error, True)
        elif isinstance(outcome.value, PreparedReport):
            self.snapshot = outcome.value
            self.report_ready.emit(outcome.value)
            self.notice.emit("Сканирование завершено. Результаты готовы.", False)
        elif isinstance(outcome.value, Path):
            message = (
                "Файл показан в Finder." if kind == "reveal"
                else f"Отчёт сохранён: {outcome.value}"
            )
            self.notice.emit(message, False)
        self.busy_changed.emit(False)
