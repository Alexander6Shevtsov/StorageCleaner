from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event

from core.errors import ScanCancelled, check_cancel
from core.scanner import scan_folders
from models.scan_result import ScanProgress, ScanResult
from services.report_service import MARKDOWN_PREVIEW_LIMIT, export_report, markdown_preview


@dataclass(frozen=True, slots=True)
class ScanCompleted:
    report: ScanResult
    preview: str


@dataclass(frozen=True, slots=True)
class ScanStopped:
    pass


@dataclass(frozen=True, slots=True)
class TaskFailed:
    error: str
    file_exists: bool = False


@dataclass(frozen=True, slots=True)
class ExportCompleted:
    path: Path


type WorkerEvent = ScanCompleted | ScanStopped | TaskFailed | ExportCompleted


def run_scan(
    roots: tuple[Path, ...],
    cancel: Event,
    events: Queue[WorkerEvent],
    progress: Queue[ScanProgress],
) -> None:
    def notify(update: ScanProgress) -> None:
        try:
            progress.put_nowait(update)
        except Full:
            try:
                progress.get_nowait()
            except Empty:
                pass
            progress.put_nowait(update)

    try:
        report = scan_folders(roots, cancel, notify)
        preview, truncated = markdown_preview(report, MARKDOWN_PREVIEW_LIMIT, cancel)
        if truncated:
            preview += "\n\nПоказано начало отчёта. Полные данные доступны в экспорте."
        check_cancel(cancel)
        events.put(ScanCompleted(report, preview))
    except ScanCancelled:
        events.put(ScanStopped())
    except Exception as failure:
        events.put(TaskFailed(f"{type(failure).__name__}: {failure}"))


def run_export(
    report: ScanResult,
    destination: Path,
    events: Queue[WorkerEvent],
) -> None:
    try:
        export_report(report, destination)
        events.put(ExportCompleted(destination))
    except FileExistsError:
        events.put(TaskFailed(
            "Файл уже существует. Выберите новое имя; перезапись отключена.",
            file_exists=True,
        ))
    except Exception as failure:
        events.put(TaskFailed(f"{type(failure).__name__}: {failure}"))
