import fcntl
import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import BinaryIO
from unicodedata import normalize

from core import macos_files
from core.errors import FileChangedError, check_cancel
from core.hashing import CHUNK_SIZE, open_directory_chain, stream_hash
from models.scan_result import (
    CleanupEvidence, CleanupMetadata, DirectoryIdentity, FileFingerprint, FileRecord,
)

STAGING_PREFIX = ".storagecleaner-recovery-"
PROTECTED_NAMES = frozenset({
    "applications", "library", "system", "private", "bin", "sbin", "usr",
    "etc", "var", "dev", "cores", "opt", ".trash", ".trashes", ".spotlight-v100",
    ".fseventsd", ".documentrevisions-v100", ".temporaryitems", ".vol",
    "mobile documents", "cloudstorage", "backups.backupdb", ".mobilebackups",
    ".ds_store", ".localized", "icon\r",
})
PACKAGE_SUFFIXES = (".app", ".bundle", ".framework", ".plugin", ".kext", ".appex", ".pkg")
DOCUMENT_PACKAGE_SUFFIXES = (
    ".pages", ".numbers", ".key", ".rtfd", ".photoslibrary", ".photolibrary",
    ".imovielibrary", ".fcpbundle", ".band", ".logicx", ".sparsebundle",
    ".xcodeproj", ".xcworkspace", ".xcassets", ".playground", ".playgroundbook",
)


def _fold(name: str) -> str:
    return normalize("NFKC", name).casefold()


def require_allowed_path(path: Path, root: Path) -> None:
    if (
        not path.is_absolute() or not root.is_absolute() or root not in path.parents
        or ".." in path.parts
    ):
        raise FileChangedError("Путь находится вне исходной папки сканирования")
    names = tuple(_fold(name) for name in path.parts[1:])
    if len(names) >= 3 and names[0] in ("users", "volumes"):
        if names[1] == "shared" or names[1] in PROTECTED_NAMES:
            raise FileChangedError("Пропущен общий или системный каталог")
        contents = names[2:]
    elif names[:2] == ("private", "tmp"):
        contents = names[2:]
    elif len(names) >= 7 and names[:3] == ("private", "var", "folders") and names[5] == "t":
        contents = names[6:]
    else:
        raise FileChangedError("Пропущен системный или неизвестный каталог")
    if any(
        name in PROTECTED_NAMES or name.startswith(STAGING_PREFIX)
        or name.endswith((".icloud", *PACKAGE_SUFFIXES))
        for name in contents
    ) or any(name.endswith(DOCUMENT_PACKAGE_SUFFIXES) for name in contents[:-1]):
        raise FileChangedError("Пропущен системный каталог, пакет или облачный файл")


def require_secure_directory(path: Path, descriptor: int, status: os.stat_result) -> None:
    mode = status.st_mode
    if (
        status.st_uid not in (0, os.geteuid())
        or (mode & 0o022 and not (status.st_uid == 0 and mode & stat.S_ISVTX))
        or any(tag != macos_files.ACL_EXTENDED_DENY for tag in macos_files.acl_tags(descriptor))
    ):
        raise FileChangedError("Родительская папка доступна для чужих изменений")
    macos_files.require_plain_directory(path)


def record_directory_volume(
    volumes: list[str], path: Path, descriptor: int, status: os.stat_result,
) -> None:
    require_secure_directory(path, descriptor, status)
    volumes.append(macos_files.volume_uuid(descriptor))


def _require_regular(status: os.stat_result) -> None:
    if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
        raise FileChangedError("Пропущена ссылка или специальный файл")
    if status.st_flags or status.st_uid != os.geteuid() or status.st_mode & 0o7022:
        raise FileChangedError("Пропущен файл с особыми флагами, владельцем или правами")


def _metadata(descriptor: int, status: os.stat_result) -> CleanupMetadata:
    if macos_files.acl_tags(descriptor):
        raise FileChangedError("Пропущен файл с расширенным списком прав доступа")
    return CleanupMetadata(
        status.st_mode, status.st_uid, status.st_gid, status.st_flags,
        macos_files.attribute_hashes(descriptor),
    )


def _stat_at(directory: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=directory, follow_symlinks=False)


def _stat_key(status: os.stat_result) -> tuple:
    return (
        FileFingerprint.from_stat(status), DirectoryIdentity.from_stat(status),
        status.st_mode, status.st_uid, status.st_gid, status.st_flags,
    )


@contextmanager
def _open_regular(directory: int, name: str) -> Iterator[tuple[BinaryIO, os.stat_result]]:
    before = _stat_at(directory, name)
    _require_regular(before)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if _stat_key(opened) != _stat_key(before):
            raise FileChangedError("Файл подменён при открытии")
        yield stream, opened


def capture_evidence(
    record: FileRecord, root: Path, parents: tuple[DirectoryIdentity, ...],
) -> CleanupEvidence:
    require_allowed_path(record.path, root)
    volumes: list[str] = []
    with open_directory_chain(
        record.path.parent, parents,
        lambda path, descriptor, status: record_directory_volume(volumes, path, descriptor, status),
    ) as (directory, _), _open_regular(directory, record.path.name) as (stream, status):
        descriptor = stream.fileno()
        if FileFingerprint.from_stat(status) != record.fingerprint:
            raise FileChangedError("Файл изменился после чтения")
        identity = DirectoryIdentity.from_stat(status)
        volume = macos_files.volume_identity(descriptor)
        metadata = _metadata(descriptor, status)
        if (
            _stat_key(os.fstat(descriptor)) != _stat_key(status)
            or _stat_key(_stat_at(directory, record.path.name)) != _stat_key(status)
        ):
            raise FileChangedError("Файл изменился при проверке метаданных")
        if volumes[-1] != macos_files.volume_uuid(descriptor):
            raise FileChangedError("Том файла отличается от родительского каталога")
        return CleanupEvidence(
            root, parents, volume, identity.birth_ns, identity.generation, metadata, tuple(volumes),
        )


@dataclass(frozen=True, slots=True)
class VerifiedFile:
    record: FileRecord
    directory: int
    stream: BinaryIO

    def check_at(
        self, directory: int, name: str, *, staged: bool = False, after_trash: bool = False,
    ) -> os.stat_result:
        descriptor = self.stream.fileno()
        status = os.fstat(descriptor)
        if after_trash:
            _require_regular(status)
            _metadata(descriptor, status)
            status = os.fstat(descriptor)
        _require_regular(status)
        if _stat_key(_stat_at(directory, name)) != _stat_key(status):
            raise FileChangedError("Файл в каталоге подменён")
        fingerprint = FileFingerprint.from_stat(status)
        expected = self.record.fingerprint
        if staged:
            fingerprint = FileFingerprint(
                fingerprint.device, fingerprint.inode, fingerprint.size,
                fingerprint.modified_ns, expected.changed_ns, fingerprint.links,
            )
        evidence = self.record.cleanup
        identity = DirectoryIdentity.from_stat(status)
        if evidence is None:
            raise FileChangedError("Нет проверенных данных сканирования")
        metadata = _metadata(descriptor, status)
        if after_trash and all(name != b"com.apple.macl" for name, _ in evidence.metadata.attributes):
            metadata = replace(
                metadata,
                attributes=tuple((name, value) for name, value in metadata.attributes if name != b"com.apple.macl"),
            )
        if (
            fingerprint != expected
            or (identity.birth_ns, identity.generation) != (evidence.birth_ns, evidence.generation)
            or macos_files.volume_identity(descriptor) != evidence.volume
            or metadata != evidence.metadata
            or _stat_key(os.fstat(descriptor)) != _stat_key(status)
        ):
            raise FileChangedError("Файл или его метаданные изменились после сканирования")
        return status

    def check_path(self) -> None:
        evidence = self.record.cleanup
        if evidence is None:
            raise FileChangedError("Нет проверенных данных сканирования")
        with open_directory_chain(
            self.record.path.parent, evidence.parents, require_secure_directory,
        ):
            pass

    def check_name(self, directory: int, name: str, expected: os.stat_result) -> None:
        if (
            _stat_key(_stat_at(directory, name)) != _stat_key(expected)
            or _stat_key(os.fstat(self.stream.fileno())) != _stat_key(expected)
        ):
            raise FileChangedError("Путь к проверенному файлу изменился")

    def check_live_name(self, expected: os.stat_result) -> None:
        evidence = self.record.cleanup
        if evidence is None:
            raise FileChangedError("Нет проверенных данных сканирования")
        with open_directory_chain(self.record.path.parent, evidence.parents) as (directory, _):
            self.check_name(directory, self.record.path.name, expected)

    def hash_at(
        self, directory: int, name: str, cancel: Event, *,
        staged: bool = False, after_trash: bool = False,
    ) -> os.stat_result:
        before = self.check_at(directory, name, staged=staged, after_trash=after_trash)
        self.stream.seek(0)
        digest, count = stream_hash(self.stream, cancel, self.record.size)
        after = self.check_at(directory, name, staged=staged, after_trash=after_trash)
        if (
            digest != self.record.sha256 or count != self.record.size
            or _stat_key(before) != _stat_key(after)
        ):
            raise FileChangedError("Размер, SHA-256 или метаданные изменились")
        return after


def verify_staged_pair(
    keeper: VerifiedFile, target: VerifiedFile, stage: int, cancel: Event,
) -> tuple[os.stat_result, os.stat_result]:
    keeper_name = keeper.record.path.name
    target_name = target.record.path.name
    retained = keeper.check_at(keeper.directory, keeper_name)
    staged = target.check_at(stage, target_name, staged=True)
    keeper.stream.seek(0)
    target.stream.seek(0)
    digest = hashlib.sha256()
    remaining = target.record.size
    while True:
        check_cancel(cancel)
        limit = min(CHUNK_SIZE, remaining + 1)
        remove_data = target.stream.read(limit)
        keep_data = keeper.stream.read(limit)
        check_cancel(cancel)
        if remove_data != keep_data or len(remove_data) > remaining:
            raise FileChangedError("Байты сохраняемого и перемещаемого файлов различаются")
        if not remove_data:
            break
        remaining -= len(remove_data)
        digest.update(remove_data)
    if remaining or digest.hexdigest() != keeper.record.sha256 or keeper.record.sha256 != target.record.sha256:
        raise FileChangedError("Размер или SHA-256 пары изменились")
    current_stage = target.check_at(stage, target_name, staged=True)
    current_keeper = keeper.check_at(keeper.directory, keeper_name)
    if _stat_key(current_stage) != _stat_key(staged) or _stat_key(current_keeper) != _stat_key(retained):
        raise FileChangedError("Файл изменился при повторном чтении пары")
    return retained, staged


@contextmanager
def verify_file(record: FileRecord, cancel: Event) -> Iterator[VerifiedFile]:
    evidence = record.cleanup
    if evidence is None or record.sha256 is None:
        raise FileChangedError("Нет проверенных данных сканирования")
    check_cancel(cancel)
    require_allowed_path(record.path, evidence.root)
    with open_directory_chain(
        record.path.parent, evidence.parents, require_secure_directory,
    ) as (directory, _), _open_regular(directory, record.path.name) as (stream, status):
        verified = VerifiedFile(record, directory, stream)
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as failure:
            raise FileChangedError("Файл заблокирован другим процессом") from failure
        verified.hash_at(directory, record.path.name, cancel)
        verified.check_path()
        yield verified
