import hashlib
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import BinaryIO, Protocol

from core.errors import FileChangedError, check_cancel
from models.scan_result import DirectoryIdentity, FileFingerprint

CHUNK_SIZE = 1024 * 1024
SAMPLE_SIZE = 4096
DIGEST_SAMPLE_MIN_SIZE = CHUNK_SIZE
SF_DATALESS = 0x40000000

type HardlinkDigests = dict[tuple[FileFingerprint, DirectoryIdentity], str]


class ReadableStream(Protocol):
    def read(self, size: int = -1, /) -> bytes:
        ...


@contextmanager
def open_directory(directory: Path) -> Iterator[int]:
    with open_directory_chain(directory, capture=False) as (descriptor, _):
        yield descriptor


@contextmanager
def open_directory_chain(
    directory: Path,
    expected: tuple[DirectoryIdentity, ...] | None = None,
    inspect: Callable[[Path, int, os.stat_result], None] | None = None,
    *,
    capture: bool = True,
) -> Iterator[tuple[int, tuple[DirectoryIdentity, ...]]]:
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("Безопасный обход требует POSIX и поддержки O_NOFOLLOW")
    absolute = Path(os.path.abspath(directory))
    components = absolute.parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if expected is not None and len(expected) != len(components):
        raise FileChangedError("Путь к папке изменился")
    current = Path(absolute.anchor)
    descriptor = os.open(current, flags)
    chain: list[DirectoryIdentity] = []
    try:
        for index, component in enumerate(components):
            if index:
                status = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
                reject_dataless(status)
                if expected is not None and DirectoryIdentity.from_stat(status) != expected[index]:
                    raise FileChangedError("Родительская папка изменилась")
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_descriptor
                if inspect is not None:
                    current /= component
            status = os.fstat(descriptor)
            reject_dataless(status)
            if expected is not None or capture:
                identity = DirectoryIdentity.from_stat(status)
                if expected is not None and identity != expected[index]:
                    raise FileChangedError("Родительская папка изменилась")
                if capture:
                    chain.append(identity)
            if inspect is not None:
                inspect(current, descriptor, status)
        yield descriptor, tuple(chain)
    finally:
        os.close(descriptor)


def reject_dataless(status: os.stat_result) -> None:
    if getattr(status, "st_flags", 0) & SF_DATALESS:
        raise FileChangedError("Пропущен облачный placeholder")


def read_fingerprint(path: Path) -> FileFingerprint:
    with open_directory(path.parent) as directory:
        return read_fingerprint_at(directory, path.name)


def read_fingerprint_at(directory: int, name: str) -> FileFingerprint:
    status = os.stat(name, dir_fd=directory, follow_symlinks=False)
    reject_dataless(status)
    if not stat.S_ISREG(status.st_mode):
        raise FileChangedError("Пропущена ссылка или специальный файл")
    return FileFingerprint.from_stat(status)


def validate_file(path: Path, expected: FileFingerprint) -> None:
    if read_fingerprint(path) != expected:
        raise FileChangedError("Файл изменился во время проверки")


@contextmanager
def open_verified_file(
    path: Path,
    expected: FileFingerprint | None = None,
) -> Iterator[tuple[BinaryIO, FileFingerprint]]:
    with open_directory(path.parent) as directory:
        status = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        reject_dataless(status)
        if not stat.S_ISREG(status.st_mode):
            raise FileChangedError("Пропущена ссылка или специальный файл")
        before = FileFingerprint.from_stat(status)
        if expected is not None and before != expected:
            raise FileChangedError("Файл изменился после составления списка")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(path.name, flags, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                opened = os.fstat(stream.fileno())
                reject_dataless(opened)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or FileFingerprint.from_stat(opened) != before
                ):
                    raise FileChangedError("Файл изменился до чтения")
                yield stream, before
                final = os.fstat(stream.fileno())
                reject_dataless(final)
                after = FileFingerprint.from_stat(final)
                named = os.stat(
                    path.name, dir_fd=directory, follow_symlinks=False
                )
                reject_dataless(named)
                if (
                    after != before
                    or not stat.S_ISREG(named.st_mode)
                    or FileFingerprint.from_stat(named) != before
                ):
                    raise FileChangedError("Файл изменился при чтении")
        finally:
            os.close(descriptor)
    validate_file(path, before)


def stream_hash(
    stream: ReadableStream,
    cancel: Event,
    maximum_bytes: int | None = None,
) -> tuple[str, int]:
    if maximum_bytes is not None and maximum_bytes < 0:
        raise ValueError("Лимит чтения не может быть отрицательным")
    digest = hashlib.sha256()
    count = 0
    while True:
        check_cancel(cancel)
        read_size = CHUNK_SIZE
        if maximum_bytes is not None:
            read_size = min(read_size, maximum_bytes - count + 1)
        chunk = stream.read(read_size)
        check_cancel(cancel)
        if not chunk:
            return digest.hexdigest(), count
        count += len(chunk)
        if maximum_bytes is not None and count > maximum_bytes:
            raise ValueError("Превышен лимит потокового чтения")
        digest.update(chunk)


def hash_file(
    path: Path,
    cancel: Event,
    expected: FileFingerprint | None = None,
    *,
    hardlinks: HardlinkDigests | None = None,
) -> tuple[str, FileFingerprint]:
    check_cancel(cancel)
    key = None
    with open_verified_file(path, expected) as (stream, before):
        if hardlinks is not None and before.links > 1:
            key = before, DirectoryIdentity.from_stat(os.fstat(stream.fileno()))
        digest = hardlinks.get(key) if hardlinks is not None and key is not None else None
        if digest is None:
            digest, count = stream_hash(stream, cancel, before.size)
            if count != before.size:
                raise FileChangedError("Размер файла изменился при чтении")
    check_cancel(cancel)
    if hardlinks is not None and key is not None:
        hardlinks[key] = digest
    return digest, before


def partial_hash_file(path: Path, expected: FileFingerprint, cancel: Event) -> bytes:
    check_cancel(cancel)
    digest = hashlib.sha256()
    with open_verified_file(path, expected) as (stream, before):
        last = before.size - SAMPLE_SIZE
        for offset in (0, last // 2, last):
            check_cancel(cancel)
            chunk = os.pread(stream.fileno(), SAMPLE_SIZE, offset)
            if len(chunk) != SAMPLE_SIZE:
                raise FileChangedError("Размер файла изменился при выборочном чтении")
            digest.update(chunk)
    check_cancel(cancel)
    return digest.digest()


def files_equal(
    first: Path, first_fingerprint: FileFingerprint,
    second: Path, second_fingerprint: FileFingerprint,
    cancel: Event,
) -> bool:
    check_cancel(cancel)
    with (
        open_verified_file(first, first_fingerprint) as (left, _),
        open_verified_file(second, second_fingerprint) as (right, _),
    ):
        if first_fingerprint == second_fingerprint and (
            DirectoryIdentity.from_stat(os.fstat(left.fileno()))
            == DirectoryIdentity.from_stat(os.fstat(right.fileno()))
        ):
            return True
        remaining = first_fingerprint.size
        while remaining:
            check_cancel(cancel)
            length = min(CHUNK_SIZE, remaining)
            left_chunk = left.read(length)
            check_cancel(cancel)
            right_chunk = right.read(length)
            if len(left_chunk) != length or len(right_chunk) != length:
                raise FileChangedError("Размер файла изменился при сравнении")
            if left_chunk != right_chunk:
                return False
            remaining -= length
        check_cancel(cancel)
        return not left.read(1) and not right.read(1)
