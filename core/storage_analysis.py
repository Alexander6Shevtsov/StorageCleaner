import heapq
from collections.abc import Iterator
from dataclasses import dataclass, field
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


@dataclass(slots=True)
class _InventoryDirectory:
    root: Path | None = None
    label: str = ""
    path: str = ""
    folded: str = ""

    def update(self, record: FileRecord) -> bool:
        label = record.file.rpartition("/")[0]
        if record.scan_root is not None and self.root == record.scan_root and self.label == label:
            return False
        self.root, self.label = record.scan_root, label
        self.path = str(record.path.parent)
        self.folded = self.path.rstrip("/").casefold() + "/"
        return True


def select_files(
    inventory: tuple[FileRecord, ...], query: FileQuery, cancel: Event,
    cursor: FileCursor | None = None,
) -> FilePage:
    check_cancel(cancel)
    name = query.name.strip().casefold()
    extension = query.extension.strip().casefold().removeprefix(".")
    path = query.path.strip().casefold()
    directory = str(query.directory) if query.directory is not None else ""
    matches = 0

    def candidates() -> Iterator[FileCursor]:
        nonlocal matches
        location = _InventoryDirectory()
        for index, record in enumerate(inventory):
            if index % 256 == 0:
                check_cancel(cancel)
            size = record.size
            if size < query.minimum_bytes:
                continue
            if name and name not in record.path.name.casefold():
                continue
            if extension and record.path.suffix.casefold().removeprefix(".") != extension:
                continue
            if directory or path:
                location.update(record)
                if directory and (record.scan_root not in (None, query.root) or location.path != directory):
                    continue
                if path and path not in location.folded and path not in location.folded + record.path.name.casefold():
                    continue
            matches += 1
            key = (size, index)
            if cursor is None or (key > cursor if query.ascending else key < cursor):
                yield key

    take = heapq.nsmallest if query.ascending else heapq.nlargest
    ranked = take(FILE_PAGE_SIZE + 1, candidates())
    check_cancel(cancel)
    return FilePage(
        tuple(inventory[index] for _, index in ranked[:FILE_PAGE_SIZE]), matches,
        ranked[FILE_PAGE_SIZE - 1] if len(ranked) > FILE_PAGE_SIZE else None,
    )


@dataclass(slots=True)
class FolderUsage:
    path: str
    logical_bytes: int = 0
    allocated_bytes: int = 0
    unknown_blocks: int = 0
    files: int = 0
    direct_paths: int = 0
    children: list[FolderUsage] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FolderAnalysis:
    total: FolderUsage
    capacities: tuple[StorageCapacity, ...]
    incomplete: bool


def _legacy_root(directory: str, roots: dict[str, Path]) -> Path:
    ancestor = directory
    while ancestor:
        if ancestor in roots:
            return roots[ancestor]
        if ancestor == "/":
            break
        ancestor = ancestor.rpartition("/")[0] or "/"
    return Path(directory)


def _add_folder(path: str, root: str, nodes: dict[str, FolderUsage]) -> FolderUsage:
    pending = []
    while path not in nodes:
        pending.append(path)
        if path == root:
            parent = None
            break
        if path == "/":
            raise ValueError("Каталог вне корня сканирования")
        path = path.rpartition("/")[0] or "/"
    else:
        parent = nodes[path]
    for path in reversed(pending):
        folder = FolderUsage(path)
        nodes[path] = folder
        if parent is not None:
            parent.children.append(folder)
        parent = folder
    return nodes[pending[0]]


def _roll_up(folder: FolderUsage, cancel: Event) -> None:
    for position, child in enumerate(folder.children):
        if position % 256 == 0:
            check_cancel(cancel)
        folder.files += child.files
        folder.logical_bytes += child.logical_bytes
        folder.allocated_bytes += child.allocated_bytes
        folder.unknown_blocks += child.unknown_blocks
    folder.children.sort(key=attrgetter("logical_bytes"), reverse=True)


def analyze_folders(report: ScanResult, cancel: Event) -> FolderAnalysis:
    check_cancel(cancel)
    total = FolderUsage("")
    roots = {str(root): root for root in report.scan_roots}
    groups: dict[Path, dict[str, FolderUsage]] = {}
    hardlinks: set[tuple[int, int]] = set()
    last_folder = FolderUsage("")
    location = _InventoryDirectory()
    for index, record in enumerate(report.inventory):
        if index % 256 == 0:
            check_cancel(cancel)
        if location.update(record):
            directory = location.path
            root = record.scan_root or _legacy_root(directory, roots)
            nodes = groups.get(root)
            if nodes is None:
                nodes = groups[root] = {}
            last_folder = nodes.get(directory) or _add_folder(directory, str(root), nodes)
        last_folder.direct_paths += 1
        fingerprint = record.fingerprint
        if fingerprint.links > 1:
            identity = fingerprint.identity
            if identity in hardlinks:
                continue
            hardlinks.add(identity)
        last_folder.files += 1
        last_folder.logical_bytes += fingerprint.size
        if record.allocated_blocks is None:
            last_folder.unknown_blocks += 1
        else:
            last_folder.allocated_bytes += record.allocated_blocks * 512

    for root, nodes in groups.items():
        for index, folder in enumerate(reversed(nodes.values())):
            if index % 256 == 0:
                check_cancel(cancel)
            _roll_up(folder, cancel)
        total.children.append(nodes[str(root)])
    _roll_up(total, cancel)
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
        total, capacities,
        bool(report.issues) or (report.found_count is not None and report.found_count > report.file_count),
    )
