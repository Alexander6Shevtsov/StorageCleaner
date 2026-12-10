import argparse
import hashlib
import io
import json
import os
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

CHUNK_SIZE = 1024 * 1024
GENERATOR_ID = "StorageCleaner synthetic dataset v1"


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    large_file_bytes: int
    population_files: int
    max_total_bytes: int

    def __post_init__(self) -> None:
        if self.large_file_bytes < 1 or self.population_files < 0:
            raise ValueError("Недопустимый размер профиля")
        if self.max_total_bytes <= self.large_file_bytes:
            raise ValueError("Лимит профиля должен оставлять место манифесту")


PROFILES = (
    Profile("small", 6_000_000, 32, 10_000_000),
    Profile("medium", 60_000_000, 256, 100_000_000),
    Profile("large", 600_000_000, 2048, 1_000_000_000),
)


class GeneratedFile(TypedDict):
    path: str
    size: int
    sha256: str


class ExpectedDuplicate(TypedDict):
    files: list[str]
    size: int
    sha256: str
    possible_local_bytes: int


class ExpectedResults(TypedDict):
    file_count: int
    total_bytes: int
    unique_file_bytes: int
    possible_local_bytes: int
    exact_duplicates: list[ExpectedDuplicate]
    zip_content_matches: list[list[str]]
    issue_files: list[str]
    ambiguous_files: list[str]


class DatasetManifest(TypedDict):
    generator: str
    profile: str
    max_total_bytes: int
    python_version: str
    zlib_version: str
    scan_directory: str
    cancellation_file: str
    files: list[GeneratedFile]
    expected: ExpectedResults


@dataclass(slots=True)
class _ByteBudget:
    limit: int
    written: int = 0

    def reserve(self, count: int) -> None:
        if self.written + count > self.limit:
            raise ValueError("Превышен суммарный лимит профиля")
        self.written += count


@contextmanager
def _existing_directory(directory: Path) -> Iterator[int]:
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("Генератор требует POSIX и поддержки O_NOFOLLOW")
    absolute = Path(os.path.abspath(directory))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(absolute.anchor, flags)
    try:
        for component in absolute.parts[1:]:
            following = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = following
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def new_output_directory(destination: Path) -> Iterator[tuple[Path, int]]:
    if destination.name in ("", ".", ".."):
        raise ValueError("Укажите имя нового каталога")
    parent = destination.parent.resolve(strict=True)
    canonical = parent / destination.name
    with _existing_directory(parent) as parent_descriptor:
        os.mkdir(destination.name, mode=0o700, dir_fd=parent_descriptor)
        descriptor = os.open(
            destination.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=parent_descriptor,
        )
        try:
            yield canonical, descriptor
        finally:
            os.close(descriptor)


@contextmanager
def _relative_parent(root_descriptor: int, relative: Path) -> Iterator[int]:
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError("Требуется относительный путь внутри нового каталога")
    descriptor = os.dup(root_descriptor)
    try:
        for component in relative.parts[:-1]:
            try:
                os.mkdir(component, mode=0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
            following = os.open(
                component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = following
        yield descriptor
    finally:
        os.close(descriptor)


def _write_stream(
    root_descriptor: int,
    relative: Path,
    chunks: Iterable[bytes],
    budget: _ByteBudget,
) -> GeneratedFile:
    digest = hashlib.sha256()
    count = 0
    with _relative_parent(root_descriptor, relative) as parent_descriptor:
        descriptor = os.open(
            relative.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=parent_descriptor,
        )
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                for chunk in chunks:
                    budget.reserve(len(chunk))
                    if stream.write(chunk) != len(chunk):
                        raise OSError("Неполная запись тестовых данных")
                    digest.update(chunk)
                    count += len(chunk)
        finally:
            os.close(descriptor)
    return GeneratedFile(
        path=relative.as_posix(), size=count, sha256=digest.hexdigest()
    )


def _pattern_chunks(seed: str, count: int) -> Iterator[bytes]:
    pattern = hashlib.sha256(seed.encode("utf-8")).digest()
    chunk = (pattern * (CHUNK_SIZE // len(pattern) + 1))[:CHUNK_SIZE]
    remaining = count
    while remaining:
        current = chunk[:min(remaining, CHUNK_SIZE)]
        yield current
        remaining -= len(current)


def _zip_bytes(
    entries: Sequence[tuple[str, bytes]], compression: int,
) -> bytes:
    with io.BytesIO() as buffer:
        with zipfile.ZipFile(buffer, "w") as archive:
            for filename, content in entries:
                member = zipfile.ZipInfo(filename, (2024, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.compress_type = compression
                member.external_attr = (
                    0o40755 if filename.endswith("/") else 0o100644
                ) << 16
                archive.writestr(member, content, compresslevel=9)
        return buffer.getvalue()


def _unmarked_zip(filename: str, content: bytes, unicode_path: bool) -> bytes:
    raw_filename = filename.encode("utf-8")
    checksum = zlib.crc32(content)
    content_size = len(content)
    extra = b""
    if unicode_path:
        payload = struct.pack("<BI", 1, zlib.crc32(raw_filename))
        payload += raw_filename
        extra = struct.pack("<HH", 0x7075, len(payload)) + payload
    local = struct.pack(
        "<4s5H3I2H", b"PK\x03\x04", 20, 8, 0, 0, 33, 0, 0, 0,
        len(raw_filename), len(extra),
    ) + raw_filename + extra + content
    local += struct.pack(
        "<4s3I", b"PK\x07\x08", checksum, content_size, content_size
    )
    central = struct.pack(
        "<4s6H3I5H2I", b"PK\x01\x02", 3 << 8 | 20, 20, 8, 0, 0, 33,
        checksum, content_size, content_size, len(raw_filename), len(extra),
        0, 0, 0, 0o100644 << 16, 0,
    ) + raw_filename + extra
    ending = struct.pack(
        "<4s4H2IH", b"PK\x05\x06", 0, 0, 1, 1,
        len(central), len(local), 0,
    )
    return local + central + ending


def _fixtures() -> list[tuple[str, bytes]]:
    pair = b"renamed duplicate\n" * 64
    triple = b"three independent copies\n" * 64
    entries = [("folder/", b""), ("folder/data.txt", b"archive data\n" * 40)]
    stored = _zip_bytes(entries, zipfile.ZIP_STORED)
    filename = "ауауццуампа.jpg"
    image = b"synthetic image\n"
    return [
        ("duplicates/first.bin", pair),
        ("duplicates/renamed.data", pair),
        ("groups/first.bin", triple),
        ("groups/second.bin", triple),
        ("nested/level-one/level-two/third.bin", triple),
        ("same-size/first.bin", b"a" * 4096),
        ("same-size/second.bin", b"b" * 4096),
        ("nested/one/same-name.bin", b"c" * 4096),
        ("nested/two/same-name.bin", b"d" * 4096),
        ("empty/first.bin", b""),
        ("empty/second.bin", b""),
        ("archives/stored.zip", stored),
        ("archives/stored-copy.zip", stored),
        ("archives/deflated.zip", _zip_bytes(entries, zipfile.ZIP_DEFLATED)),
        ("archives/different.zip", _zip_bytes(
            [("folder/", b""), ("folder/data.txt", b"different\n")],
            zipfile.ZIP_STORED,
        )),
        ("archives/cyrillic.zip", _zip_bytes(
            [(filename, image)], zipfile.ZIP_STORED,
        )),
        ("archives/unicode-path.zip", _unmarked_zip(filename, image, True)),
        ("archives/ambiguous.zip", _unmarked_zip(filename, image, False)),
        ("archives/confirmed-box-name.zip", _zip_bytes(
            [(filename.encode("utf-8").decode("cp437"), image)],
            zipfile.ZIP_STORED,
        )),
        ("archives/broken.zip", b"StorageCleaner deliberately invalid ZIP\n"),
    ]


def _expectations(files: list[GeneratedFile]) -> ExpectedResults:
    by_path = {record["path"]: record for record in files}
    planned_groups = [
        ["duplicates/first.bin", "duplicates/renamed.data"],
        ["groups/first.bin", "groups/second.bin",
         "nested/level-one/level-two/third.bin"],
        ["empty/first.bin", "empty/second.bin"],
        ["archives/stored.zip", "archives/stored-copy.zip"],
    ]
    duplicates: list[ExpectedDuplicate] = []
    for paths in planned_groups:
        first = by_path[paths[0]]
        if any(
            by_path[name]["sha256"] != first["sha256"] for name in paths
        ):
            raise ValueError("Внутренняя ошибка группы тестовых дубликатов")
        duplicates.append(ExpectedDuplicate(
            files=sorted(paths), size=first["size"], sha256=first["sha256"],
            possible_local_bytes=first["size"] * (len(paths) - 1),
        ))
    total_bytes = sum(record["size"] for record in files)
    return ExpectedResults(
        file_count=len(files), total_bytes=total_bytes,
        unique_file_bytes=total_bytes,
        possible_local_bytes=sum(
            group["possible_local_bytes"] for group in duplicates
        ),
        exact_duplicates=duplicates,
        zip_content_matches=[
            ["archives/deflated.zip", "archives/stored-copy.zip",
             "archives/stored.zip"],
            ["archives/cyrillic.zip", "archives/unicode-path.zip"],
        ],
        issue_files=["archives/ambiguous.zip", "archives/broken.zip"],
        ambiguous_files=["archives/ambiguous.zip"],
    )


def generate_dataset(destination: Path, profile: Profile) -> DatasetManifest:
    files: list[GeneratedFile] = []
    budget = _ByteBudget(profile.max_total_bytes)
    with new_output_directory(destination) as (_, descriptor):
        _write_stream(descriptor, Path(".gitignore"), (b"*\n",), budget)
        for relative, content in _fixtures():
            record = _write_stream(
                descriptor, Path("data") / relative, (content,), budget
            )
            record["path"] = relative
            files.append(record)
        for index in range(profile.population_files):
            relative = f"population/batch-{index // 128:03d}/{index:06d}.bin"
            record = _write_stream(
                descriptor, Path("data") / relative,
                _pattern_chunks(f"population-{index}", 4096), budget,
            )
            record["path"] = relative
            files.append(record)
        relative = "large/cancellation.bin"
        record = _write_stream(
            descriptor, Path("data") / relative,
            _pattern_chunks("large-cancellation-v1", profile.large_file_bytes),
            budget,
        )
        record["path"] = relative
        files.append(record)
        files.sort(key=lambda generated: generated["path"])
        manifest = DatasetManifest(
            generator=GENERATOR_ID, profile=profile.name,
            max_total_bytes=profile.max_total_bytes,
            python_version=sys.version.split()[0],
            zlib_version=zlib.ZLIB_RUNTIME_VERSION, scan_directory="data",
            cancellation_file=relative, files=files,
            expected=_expectations(files),
        )
        encoded = (json.dumps(
            manifest, ensure_ascii=False, indent=2, sort_keys=True
        ) + "\n").encode("utf-8")
        _write_stream(descriptor, Path("MANIFEST.json"), (encoded,), budget)
    return manifest


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Создать новый синтетический набор StorageCleaner."
    )
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument(
        "--profile", choices=[profile.name for profile in PROFILES],
        default="small",
    )
    options = parser.parse_args(arguments)
    profile = next(
        configured for configured in PROFILES
        if configured.name == options.profile
    )
    try:
        manifest = generate_dataset(options.destination, profile)
    except (OSError, ValueError) as failure:
        parser.exit(1, f"Ошибка: {failure}. Созданные файлы не удалялись.\n")
    print(f"Создано файлов данных: {manifest['expected']['file_count']}")
    print(f"Проверяйте папку: {options.destination / 'data'}")
    print(f"Ожидания и SHA-256: {options.destination / 'MANIFEST.json'}")


if __name__ == "__main__":
    main()
