from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from os import stat_result
from pathlib import Path
from typing import Literal, Self


class ScanMode(StrEnum):
    FAST = "fast"
    FULL = "full"


class ScanScope(StrEnum):
    FOLDERS = "folders"
    MAC = "mac"
    EXTERNAL = "external"

    @property
    def title(self) -> str:
        return {
            ScanScope.FOLDERS: "Выбранные папки",
            ScanScope.MAC: "Весь Mac",
            ScanScope.EXTERNAL: "Внешние накопители",
        }[self]


class ScanStage(StrEnum):
    INVENTORY = "Сбор списка файлов"
    SAMPLING = "Выборочное чтение крупных файлов"
    ANALYSIS = "Анализ файлов"
    VERIFICATION = "Проверка результатов"


@dataclass(frozen=True, slots=True)
class FileFingerprint:
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int
    links: int

    @classmethod
    def from_stat(cls, status: stat_result) -> Self:
        return cls(
            device=status.st_dev,
            inode=status.st_ino,
            size=status.st_size,
            modified_ns=status.st_mtime_ns,
            changed_ns=status.st_ctime_ns,
            links=status.st_nlink,
        )

    @property
    def identity(self) -> tuple[int, int]:
        return self.device, self.inode


@dataclass(frozen=True, slots=True)
class DirectoryIdentity:
    device: int
    inode: int
    birth_ns: int
    generation: int

    @classmethod
    def from_stat(cls, status: stat_result) -> Self:
        birth_ns = getattr(status, "st_birthtime_ns", None)
        if birth_ns is None:
            birth_ns = round(getattr(status, "st_birthtime", 0) * 1_000_000_000)
        return cls(
            status.st_dev, status.st_ino, birth_ns, getattr(status, "st_gen", 0),
        )


@dataclass(frozen=True, slots=True)
class ScanRoot:
    path: Path
    label: str
    chain: tuple[DirectoryIdentity, ...]
    fsid: tuple[int, int] | None = None
    volume_uuid: str = ""


@dataclass(frozen=True, slots=True)
class StorageCapacity:
    container_uuid: str
    total_bytes: int
    free_bytes: int


@dataclass(frozen=True, slots=True)
class CleanupMetadata:
    mode: int
    owner: int
    group: int
    flags: int
    attributes: tuple[tuple[bytes, str], ...]


@dataclass(frozen=True, slots=True)
class CleanupEvidence:
    root: Path
    parents: tuple[DirectoryIdentity, ...]
    volume: tuple[int, int]
    birth_ns: int
    generation: int
    metadata: CleanupMetadata
    directory_volumes: tuple[str, ...] = ()


@dataclass(frozen=True, order=True, slots=True)
class ArchiveEntry:
    filename: str
    kind: Literal["file", "directory", "symlink"]
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ArchiveNameAmbiguity:
    cp437_filename: str
    utf8_filename: str
    raw_filename_hex: str


@dataclass(frozen=True, slots=True)
class ZipManifest:
    content_sha256: str
    metadata_sha256: str
    entries: tuple[ArchiveEntry, ...]
    name_ambiguities: tuple[ArchiveNameAmbiguity, ...] = ()

    @property
    def content_comparison_safe(self) -> bool:
        return not self.name_ambiguities


@dataclass(frozen=True, slots=True, init=False)
class FileRecord:
    directory: Path
    name: str
    file: str
    sha256: str | None
    fingerprint: FileFingerprint
    archive: ZipManifest | None = None
    cleanup: CleanupEvidence | None = None
    cleanup_blocker: str = ""
    allocated_blocks: int | None = None
    scan_root: Path | None = None
    _path: Path | None = field(init=False, default=None, repr=False, compare=False)

    def __init__(
        self, path: Path | None = None, file: str | None = None, sha256: str | None = None,
        fingerprint: FileFingerprint | None = None, archive: ZipManifest | None = None,
        cleanup: CleanupEvidence | None = None, cleanup_blocker: str = "",
        allocated_blocks: int | None = None, scan_root: Path | None = None,
        *, directory: Path | None = None, name: str = "",
    ) -> None:
        if path is not None:
            directory, name = path.parent, path.name
        if directory is None or file is None or fingerprint is None:
            raise TypeError("FileRecord requires a path, display name and fingerprint")
        object.__setattr__(self, "directory", directory)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "file", file)
        object.__setattr__(self, "sha256", sha256)
        object.__setattr__(self, "fingerprint", fingerprint)
        object.__setattr__(self, "archive", archive)
        object.__setattr__(self, "cleanup", cleanup)
        object.__setattr__(self, "cleanup_blocker", cleanup_blocker)
        object.__setattr__(self, "allocated_blocks", allocated_blocks)
        object.__setattr__(self, "scan_root", scan_root)
        object.__setattr__(self, "_path", None)

    @property
    def path(self) -> Path:
        path = self._path
        if path is None:
            path = self.directory / self.name
            object.__setattr__(self, "_path", path)
        return path

    @property
    def suffix(self) -> str:
        name = self.name.lstrip(".")
        dot = name.rfind(".")
        return name[dot:] if dot != -1 else ""

    @property
    def size(self) -> int:
        return self.fingerprint.size

    @property
    def allocated_bytes(self) -> int | None:
        return None if self.allocated_blocks is None else self.allocated_blocks * 512


@dataclass(frozen=True, slots=True)
class ScanIssue:
    file: str
    error: str
    kind: Literal["error", "access", "skip"] = "error"


@dataclass(frozen=True, slots=True)
class ScanProgress:
    current: int
    total: int
    file: str
    sampling: bool = False
    stage: ScanStage = ScanStage.ANALYSIS
    found: int = 0
    analyzed_bytes: int = 0
    errors: int = 0
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class ExactDuplicateGroup:
    sha256: str
    size: int
    files: tuple[str, ...]
    distinct_file_identities: int
    possible_local_bytes: int


@dataclass(frozen=True, slots=True)
class ZipContentGroup:
    content_sha256: str
    files: tuple[FileRecord, ...]
    entry_count: int


@dataclass(frozen=True, slots=True)
class ScanResult:
    created_utc: datetime
    folders: tuple[str, ...]
    inventory: tuple[FileRecord, ...]
    exact_duplicates: tuple[ExactDuplicateGroup, ...]
    zip_content_matches: tuple[ZipContentGroup, ...]
    issues: tuple[ScanIssue, ...]
    version: str = "2.0"
    scan_roots: tuple[Path, ...] = ()
    mode: ScanMode = ScanMode.FULL
    zip_analyzed: bool = True
    scope: ScanScope = ScanScope.FOLDERS
    root_bindings: tuple[ScanRoot, ...] = ()
    storage_capacities: tuple[StorageCapacity, ...] = ()
    found_count: int | None = None

    @property
    def file_count(self) -> int:
        return len(self.inventory)

    @property
    def total_bytes(self) -> int:
        return sum(record.size for record in self.inventory)

    @property
    def unique_file_bytes(self) -> int:
        identities: set[tuple[int, int]] = set()
        total = 0
        for record in self.inventory:
            if record.fingerprint.links > 1:
                identity = record.fingerprint.identity
                if identity in identities:
                    continue
                identities.add(identity)
            total += record.size
        return total

    @property
    def possible_local_bytes(self) -> int:
        return sum(
            duplicate_group.possible_local_bytes
            for duplicate_group in self.exact_duplicates
        )
