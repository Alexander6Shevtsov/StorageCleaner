import heapq
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import groupby
from operator import attrgetter
from pathlib import Path
from plistlib import InvalidFileException
from threading import Event

from core.errors import check_cancel
from core.scan_scope import selected_apfs_capacities
from models.scan_result import FileRecord, ScanResult, StorageCapacity

FILE_PAGE_SIZE = 200
type FileCursor = tuple[int, int]


@dataclass(frozen=True, slots=True)
class FileQuery:
    minimum_bytes: int = 0
    name: str = ""
    extension: str = ""
    path: str = ""
    ascending: bool = False
    directory: Path | None = None
    root: Path | None = None


@dataclass(frozen=True, slots=True)
class FilePage:
    records: tuple[FileRecord, ...]
    matches: int
    next_cursor: FileCursor | None


@dataclass(frozen=True, slots=True)
class FilePages:
    pages: tuple[FilePage, ...]


@dataclass(slots=True)
class _InventoryDirectory:
    directory: Path | None = None
    path: str = ""
    folded: str = ""

    def update(self, record: FileRecord) -> bool:
        if self.directory is record.directory:
            return False
        self.directory = record.directory
        self.path = str(record.directory)
        self.folded = self.path.rstrip("/").casefold() + "/"
        return True


def select_files(
    inventory: tuple[FileRecord, ...], query: FileQuery, cancel: Event,
    cursor: FileCursor | None = None,
) -> FilePage:
    return select_file_pages(inventory, query, cancel, cursor, page_count=1).pages[0]


def select_file_pages(
    inventory: tuple[FileRecord, ...], query: FileQuery, cancel: Event,
    cursor: FileCursor | None = None, *, page_count: int = 4,
) -> FilePages:
    check_cancel(cancel)
    name = query.name.strip().casefold()
    extension = query.extension.strip().casefold().removeprefix(".")
    path = query.path.strip().casefold()
    directory = str(query.directory) if query.directory is not None else ""
    matches = 0
    location = _InventoryDirectory()
    limit = FILE_PAGE_SIZE * page_count + 1
    ranked: list[FileCursor] = []
    ascending = query.ascending
    heapify = heapq.heapify_max if ascending else heapq.heapify
    replace_top = heapq.heapreplace_max if ascending else heapq.heapreplace
    for index, record in enumerate(inventory):
        if index % 256 == 0:
            check_cancel(cancel)
        size = record.fingerprint.size
        if size < query.minimum_bytes or name and name not in record.name.casefold():
            continue
        if extension and record.suffix[1:].casefold() != extension:
            continue
        if directory or path:
            location.update(record)
            if directory and (record.scan_root not in (None, query.root) or location.path != directory):
                continue
            if path and path not in location.folded and path not in location.folded + record.name.casefold():
                continue
        matches += 1
        if cursor is not None and ((size, index) <= cursor if ascending else (size, index) >= cursor):
            continue
        if len(ranked) < limit:
            ranked.append((size, index))
            if len(ranked) == limit:
                heapify(ranked)
        elif (size < ranked[0][0] if ascending else size >= ranked[0][0]):
            replace_top(ranked, (size, index))

    ranked.sort(reverse=not ascending)
    check_cancel(cancel)
    pages = []
    for start in range(0, min(len(ranked), FILE_PAGE_SIZE * page_count), FILE_PAGE_SIZE):
        end = start + FILE_PAGE_SIZE
        pages.append(FilePage(
            tuple(inventory[index] for _, index in ranked[start:end]), matches,
            ranked[end - 1] if len(ranked) > end else None,
        ))
    return FilePages(tuple(pages) or (FilePage((), matches, None),))


@dataclass(slots=True)
class FolderUsage:
    path: str
    logical_bytes: int = 0
    allocated_bytes: int = 0
    unknown_blocks: int = 0
    files: int = 0
    direct_paths: int = 0
    children: Sequence[FolderUsage] = ()


@dataclass(frozen=True, slots=True)
class FolderAnalysis:
    total: FolderUsage
    capacities: tuple[StorageCapacity, ...]
    incomplete: bool


@dataclass(slots=True)
class _FolderIndex:
    paths: list[str] = field(default_factory=list)
    logical: list[int] = field(default_factory=list)
    allocated: list[int] = field(default_factory=list)
    unknown: list[int] = field(default_factory=list)
    files: list[int] = field(default_factory=list)
    direct: list[int] = field(default_factory=list)
    children: dict[int, list[int]] = field(default_factory=dict)

    def add(self, path: str, parent: int | None = None) -> int:
        position = len(self.paths)
        self.paths.append(path)
        self.logical.append(0)
        self.allocated.append(0)
        self.unknown.append(0)
        self.files.append(0)
        self.direct.append(0)
        if parent is not None:
            self.children.setdefault(parent, []).append(position)
        return position

    def roll_up(self, cancel: Event) -> None:
        for position, (parent, children) in enumerate(reversed(self.children.items())):
            if position % 256 == 0:
                check_cancel(cancel)
            for offset, child in enumerate(children):
                if offset % 256 == 0:
                    check_cancel(cancel)
                self.logical[parent] += self.logical[child]
                self.allocated[parent] += self.allocated[child]
                self.unknown[parent] += self.unknown[child]
                self.files[parent] += self.files[child]
            children.sort(key=self.logical.__getitem__, reverse=True)

    def usage(self, position: int) -> FolderUsage:
        children = self.children.get(position)
        return FolderUsage(
            self.paths[position], self.logical[position], self.allocated[position],
            self.unknown[position], self.files[position], self.direct[position],
            _FolderChildren(self, children) if children else (),
        )


@dataclass(frozen=True, repr=False, slots=True)
class _FolderChildren(Sequence[FolderUsage]):
    tree: _FolderIndex
    positions: list[int]

    def __len__(self) -> int:
        return len(self.positions)

    def __getitem__(self, position: int | slice) -> FolderUsage | tuple[FolderUsage, ...]:
        if isinstance(position, slice):
            return tuple(self.tree.usage(child) for child in self.positions[position])
        return self.tree.usage(self.positions[position])


def _legacy_root(directory: str, roots: dict[str, Path]) -> Path:
    ancestor = directory
    while ancestor:
        if ancestor in roots:
            return roots[ancestor]
        if ancestor == "/":
            break
        ancestor = ancestor.rpartition("/")[0] or "/"
    return Path(directory)


def _folder_position(path: str, root: str, positions: dict[str, int], index: _FolderIndex) -> int:
    pending = []
    while path not in positions:
        pending.append(path)
        if path == root:
            parent = 0
            break
        if path == "/":
            raise ValueError("Каталог вне корня сканирования")
        path = path.rpartition("/")[0] or "/"
    else:
        parent = positions[path]
    for path in reversed(pending):
        parent = positions[path] = index.add(path, parent)
    return parent


def analyze_folders(report: ScanResult, cancel: Event) -> FolderAnalysis:
    check_cancel(cancel)
    index = _FolderIndex()
    index.add("")
    roots = {str(root): root for root in report.scan_roots}
    groups: dict[Path, dict[str, int]] = {}
    hardlinks: set[tuple[int, int]] = set()
    for path, siblings in groupby(report.inventory, key=attrgetter("directory")):
        directory = str(path)
        for root, records in groupby(siblings, key=attrgetter("scan_root")):
            root = root or _legacy_root(directory, roots)
            positions = groups.get(root)
            if positions is None:
                positions = groups[root] = {}
            folder = _folder_position(directory, str(root), positions, index)
            logical = allocated = unknown = files = direct = 0
            for position, record in enumerate(records):
                if position % 256 == 0:
                    check_cancel(cancel)
                direct += 1
                fingerprint = record.fingerprint
                if fingerprint.links > 1:
                    identity = fingerprint.identity
                    if identity in hardlinks:
                        continue
                    hardlinks.add(identity)
                files += 1
                logical += fingerprint.size
                if record.allocated_blocks is None:
                    unknown += 1
                else:
                    allocated += record.allocated_blocks * 512
            index.direct[folder] += direct
            index.files[folder] += files
            index.logical[folder] += logical
            index.allocated[folder] += allocated
            index.unknown[folder] += unknown
    groups.clear()
    hardlinks.clear()
    index.roll_up(cancel)
    capacities = report.storage_capacities
    if not capacities:
        selected = set(report.scan_roots)
        uuids = {
            binding.volume_uuid.upper() for binding in report.root_bindings
            if binding.path in selected and binding.volume_uuid
        }
        try:
            capacities = selected_apfs_capacities(cancel, uuids)
        except (OSError, InvalidFileException, KeyError, TypeError, ValueError):
            capacities = ()
    check_cancel(cancel)
    return FolderAnalysis(
        index.usage(0), capacities,
        bool(report.issues) or (report.found_count is not None and report.found_count > report.file_count),
    )
