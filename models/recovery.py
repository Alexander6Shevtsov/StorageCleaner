from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from models.cleanup import CleanupStatus
from models.scan_result import DirectoryIdentity, FileRecord


class CleanupPhase(StrEnum):
    PLANNED = "planned"
    PREPARING = "preparing"
    STAGING = "staging"
    STAGED = "staged"
    TRASH = "trash"
    RECEIPT = "receipt"
    RECALL = "recall"
    RESTORE = "restore"
    REVIEW = "review"
    FINISHED = "finished"


@dataclass(frozen=True, slots=True)
class JournalRecord:
    id: str
    batch: str
    target: FileRecord
    keeper: Path | None
    created: str
    phase: CleanupPhase
    stage_identity: DirectoryIdentity | None
    status: CleanupStatus | None
    detail: str
    trash_path: Path | None


class RecoveryState(StrEnum):
    READY = "Можно восстановить"
    OCCUPIED = "Исходный путь занят"
    SHADOWED = "Есть более новая запись"
    ORIGINAL = "Файл на исходном месте"
    NOT_STARTED = "Перенос не начинался"
    UNKNOWN = "Требуется ручная проверка"
    COMPLETED = "Завершено"


@dataclass(frozen=True, slots=True)
class RecoveryItem:
    record: JournalRecord
    stage_path: Path
    state: RecoveryState
    detail: str = ""
    from_trash: bool = False

    @property
    def unresolved(self) -> bool:
        return self.state in (RecoveryState.READY, RecoveryState.OCCUPIED, RecoveryState.UNKNOWN)
