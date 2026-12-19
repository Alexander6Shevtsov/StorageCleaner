from collections.abc import Iterator, Sequence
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


@dataclass(frozen=True, slots=True, eq=False)
class IndexedCleanupItems(Sequence[CleanupItem]):
    records: tuple[FileRecord, ...]
    data: bytes
    logical_bytes: int

    def __len__(self) -> int:
        return len(self.data) // 16

    def __getitem__(self, index: int | slice) -> CleanupItem | tuple[CleanupItem, ...]:
        if isinstance(index, slice):
            return tuple(self[row] for row in range(*index.indices(len(self))))
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        pair = index * 2
        ordinals = memoryview(self.data).cast("Q")
        return CleanupItem(self.records[ordinals[pair]], self.records[ordinals[pair + 1]])

    def __iter__(self) -> Iterator[CleanupItem]:
        ordinals = iter(memoryview(self.data).cast("Q"))
        for keeper, target in zip(ordinals, ordinals, strict=True):
            yield CleanupItem(self.records[keeper], self.records[target])

    def __eq__(self, other: object) -> bool:
        if isinstance(other, IndexedCleanupItems) and self.records is other.records:
            return self.data == other.data
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(first == second for first, second in zip(self, other))


@dataclass(frozen=True, slots=True)
class CleanupPlan:
    items: tuple[CleanupItem, ...] | IndexedCleanupItems
    mode: CleanupMode = CleanupMode.STRICT
    report_created_utc: datetime | None = None

    @property
    def logical_bytes(self) -> int:
        if isinstance(self.items, IndexedCleanupItems):
            return self.items.logical_bytes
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
