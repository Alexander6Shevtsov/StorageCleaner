from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from models.scan_result import FileRecord


class CleanupMode(StrEnum):
    STRICT = "Строгий"
    CONTENT = "По содержимому"


@dataclass(frozen=True, slots=True)
class CleanupItem:
    keeper: FileRecord
    target: FileRecord


@dataclass(frozen=True, slots=True)
class CleanupPlan:
    items: tuple[CleanupItem, ...]
    mode: CleanupMode = CleanupMode.STRICT
    report_created_utc: datetime | None = None

    @property
    def logical_bytes(self) -> int:
        return sum(item.target.size for item in self.items)


class CleanupStatus(StrEnum):
    MOVED = "Перемещён"
    SKIPPED = "Пропущен"
    FAILED = "Ошибка"
    RESTORED = "Восстановлен"


@dataclass(frozen=True, slots=True)
class CleanupEntry:
    item: CleanupItem
    status: CleanupStatus
    detail: str = ""
    trash_path: Path | None = None


@dataclass(frozen=True, slots=True)
class CleanupResult:
    entries: tuple[CleanupEntry, ...]
    cancelled: bool

    @property
    def logical_bytes(self) -> int:
        return sum(
            entry.item.target.size for entry in self.entries if entry.status == CleanupStatus.MOVED
        )
