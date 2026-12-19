from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Protocol

from core import macos_files
from core.cleanup_safety import VerifiedFile, verify_file
from core.errors import FileChangedError, ScanCancelled
from models.cleanup import CleanupEntry, CleanupPlan, CleanupResult, CleanupStatus
from models.scan_result import ScanProgress, ScanResult
from services.cleanup_journal import JournalError, JournalOperation, JournalSession
from services.cleanup_plan import validate_plan
from services.trash_service import PairChanged, RecoveryRequired


class MoveToTrash(Protocol):
    def move(
        self, keeper: VerifiedFile, target: VerifiedFile, cancel: Event,
        journal: JournalOperation | None = None,
    ) -> Path | None:
        ...


@macos_files.without_materialization()
def run_cleanup(
    report: ScanResult,
    plan: CleanupPlan,
    trash: MoveToTrash,
    cancel: Event,
    notify: Callable[[ScanProgress], None] | None = None,
    *, journal: JournalSession | None = None,
) -> CleanupResult:
    validate_plan(report, plan, cancel=cancel)
    operations = journal.begin(plan) if journal else (None,) * len(plan.items)
    entries = []
    halt_reason = ""
    for index, (item, operation) in enumerate(zip(plan.items, operations, strict=True), 1):
        if halt_reason or cancel.is_set():
            reason = "Отменено" if cancel.is_set() else halt_reason
            entry = CleanupEntry(item, CleanupStatus.SKIPPED, reason)
            if operation:
                operation.finish(entry)
            entries.append(entry)
            continue
        if notify is not None:
            notify(ScanProgress(index, len(plan.items), item.target.file))
        review = False
        try:
            with verify_file(item.target, cancel) as target, verify_file(item.keeper, cancel) as keeper:
                destination = (
                    trash.move(keeper, target, cancel, operation) if operation
                    else trash.move(keeper, target, cancel)
                )
                try:
                    retained = keeper.check_at(keeper.directory, keeper.record.path.name)
                    keeper.check_live_name(retained)
                    detail = ""
                except (OSError, ValueError) as failure:
                    detail = (
                        "Сохраняемый файл изменился или исчез во время переноса. "
                        f"Восстановите перемещённый файл из корзины. {str(failure)!r}"
                    )
                    halt_reason = "Остановлено после исчезновения или изменения сохраняемого файла"
            entry = CleanupEntry(item, CleanupStatus.MOVED, detail, destination)
            review = bool(detail)
        except ScanCancelled:
            entry = CleanupEntry(item, CleanupStatus.SKIPPED, "Отменено")
        except (FileChangedError, FileNotFoundError, NotADirectoryError) as failure:
            entry = CleanupEntry(item, CleanupStatus.SKIPPED, repr(str(failure)))
            if isinstance(failure, PairChanged):
                halt_reason = "Остановлено после изменения файла"
        except Exception as failure:
            entry = CleanupEntry(item, CleanupStatus.FAILED, repr(str(failure)))
            if isinstance(failure, RecoveryRequired):
                halt_reason = "Остановлено после ошибки восстановления"
                review = True
            elif isinstance(failure, JournalError):
                halt_reason = "Остановлено после ошибки записи журнала"
        if operation:
            operation.finish(entry, review=review)
        entries.append(entry)
    return CleanupResult(tuple(entries), cancel.is_set())
