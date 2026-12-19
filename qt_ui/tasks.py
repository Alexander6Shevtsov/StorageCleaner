from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock

from PySide6.QtCore import QObject, QThread, Slot

from core.errors import ScanCancelled
from core.storage_analysis import FilePages, FolderAnalysis
from models.cleanup import CleanupPlan, CleanupResult
from models.recovery import RecoveryItem
from models.scan_result import ScanProgress
from qt_ui.presentation import PreparedReport
from services.cleanup_plan import CleanupSelection


@dataclass(frozen=True, slots=True)
class TaskProgress:
    stage: str
    processed: int = 0
    total: int = 0
    filename: str = ""
    cancellable: bool = True
    scan: ScanProgress | None = None


@dataclass(frozen=True, slots=True)
class CleanupOutcome:
    result: CleanupResult
    snapshot: PreparedReport | None
    refresh_error: str = ""
    recovery: tuple[RecoveryItem, ...] | None = None


@dataclass(frozen=True, slots=True)
class RecoveryOutcome:
    items: tuple[RecoveryItem, ...]
    restored: tuple[Path, ...] = ()
    errors: tuple[str, ...] = ()
    snapshot: PreparedReport | None = None
    refresh_error: str = ""
    scan_changed: bool = False


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    value: TaskValue | None = None
    error: str = ""
    cancelled: bool = False


type ProgressSink = Callable[[TaskProgress], None]
type TaskValue = PreparedReport | CleanupOutcome | RecoveryOutcome | Path | FilePages | FolderAnalysis | CleanupSelection | CleanupPlan
type TaskOperation = Callable[[Event, ProgressSink], TaskValue]


class TaskThread(QThread):
    def __init__(self, operation: TaskOperation, parent: QObject) -> None:
        super().__init__(parent)
        self.operation = operation
        self.cancel = Event()
        self.outcome = TaskOutcome(error="Задача не вернула результат")
        self.lock = Lock()
        self.latest: TaskProgress | None = None

    def publish(self, update: TaskProgress) -> None:
        with self.lock:
            self.latest = update

    def take_progress(self) -> TaskProgress | None:
        with self.lock:
            latest = self.latest
            self.latest = None
        return latest

    def run(self) -> None:
        try:
            value = self.operation(self.cancel, self.publish)
            self.outcome = TaskOutcome(value=value)
        except ScanCancelled:
            self.outcome = TaskOutcome(cancelled=True)
        except FileExistsError:
            self.outcome = TaskOutcome(
                error="Файл уже существует. Выберите новое имя; перезапись отключена."
            )
        except Exception as failure:
            self.outcome = TaskOutcome(
                error=f"{type(failure).__name__}: {failure}"
            )


class ReplaceableTask(QObject):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.worker: TaskThread | None = None
        self.pending: tuple[TaskOperation, Callable[[TaskOutcome], None]] | None = None
        self.done: Callable[[TaskOutcome], None] | None = None

    def submit(self, operation: TaskOperation, done: Callable[[TaskOutcome], None]) -> None:
        self.cancel()
        self.pending = operation, done
        if self.worker is None:
            self.start_next()

    def start_next(self) -> None:
        if self.pending is not None:
            operation, self.done = self.pending
            self.pending = None
            self.worker = TaskThread(operation, self)
            self.worker.finished.connect(self.finish)
            self.worker.start()

    @Slot()
    def finish(self) -> None:
        worker = self.worker
        if worker is None or self.sender() is not worker:
            return
        self.worker = None
        done, self.done = self.done, None
        worker.deleteLater()
        if done is not None and not worker.cancel.is_set():
            done(worker.outcome)
        if self.worker is None:
            self.start_next()

    def cancel(self) -> None:
        self.pending = None
        self.done = None
        if self.worker is not None:
            self.worker.cancel.set()

    def shutdown(self) -> None:
        self.cancel()
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.wait()
            worker.deleteLater()
