import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import BinaryIO, Protocol

from core.errors import FileChangedError, check_cancel
from models.scan_result import FileFingerprint

CHUNK_SIZE = 1024 * 1024


class ReadableStream(Protocol):
    def read(self, size: int = -1, /) -> bytes:
        ...


@contextmanager
def open_directory(directory: Path) -> Iterator[int]:
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("Безопасный обход требует POSIX и поддержки O_NOFOLLOW")
    absolute = Path(os.path.abspath(directory))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(absolute.anchor, flags)
    try:
        for component in absolute.parts[1:]:
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        yield descriptor
    finally:
        os.close(descriptor)


def read_fingerprint(path: Path) -> FileFingerprint:
    with open_directory(path.parent) as directory:
        status = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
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
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or FileFingerprint.from_stat(opened) != before
                ):
                    raise FileChangedError("Файл изменился до чтения")
                yield stream, before
                after = FileFingerprint.from_stat(os.fstat(stream.fileno()))
                named = os.stat(
                    path.name, dir_fd=directory, follow_symlinks=False
                )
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
) -> tuple[str, FileFingerprint]:
    check_cancel(cancel)
    with open_verified_file(path, expected) as (stream, before):
        digest, count = stream_hash(stream, cancel, before.size)
        if count != before.size:
            raise FileChangedError("Размер файла изменился при чтении")
    check_cancel(cancel)
    return digest, before
