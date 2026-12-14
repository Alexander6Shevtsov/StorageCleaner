import hashlib
import json
import stat
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import BinaryIO, Literal

from core.errors import check_cancel
from core.hashing import open_verified_file, stream_hash
from models.scan_result import (
    ArchiveEntry,
    ArchiveNameAmbiguity,
    FileFingerprint,
    ZipManifest,
)

UTF8_FLAG = 0x800


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    max_entries: int = 50_000
    max_total_bytes: int = 8 * 1024**3
    max_entry_bytes: int = 2 * 1024**3
    max_compression_ratio: float = 1000.0
    max_directory_bytes: int = 32 * 1024**2

    def __post_init__(self) -> None:
        if min(
            self.max_entries,
            self.max_total_bytes,
            self.max_entry_bytes,
            self.max_directory_bytes,
        ) < 1:
            raise ValueError("Лимиты ZIP должны быть положительными")
        if not 1 <= self.max_compression_ratio < float("inf"):
            raise ValueError("Недопустимый лимит степени сжатия ZIP")


def _validate_sizes(
    file_size: int,
    compressed_size: int,
    limits: ArchiveLimits,
) -> None:
    if file_size > limits.max_entry_bytes:
        raise ValueError("Превышен лимит размера записи ZIP")
    if file_size and (
        compressed_size == 0
        or file_size > compressed_size * limits.max_compression_ratio
    ):
        raise ValueError("Превышен лимит степени сжатия ZIP")


def _unicode_path_name(extra: bytes, raw_filename: bytes) -> str | None:
    offset = 0
    unicode_filename: str | None = None
    while offset < len(extra):
        if len(extra) - offset < 4:
            raise zipfile.BadZipFile("Повреждено дополнительное поле ZIP")
        field_kind = int.from_bytes(extra[offset:offset + 2], "little")
        field_size = int.from_bytes(extra[offset + 2:offset + 4], "little")
        offset += 4
        ending = offset + field_size
        if ending > len(extra):
            raise zipfile.BadZipFile("Дополнительное поле ZIP усечено")
        if field_kind == 0x7075:
            if unicode_filename is not None:
                raise ValueError("Повторяющееся поле Unicode Path ZIP")
            payload = extra[offset:ending]
            if len(payload) < 5 or payload[0] != 1:
                raise ValueError("Некорректная версия Unicode Path ZIP")
            checksum = int.from_bytes(payload[1:5], "little")
            if checksum != zlib.crc32(raw_filename):
                raise ValueError("CRC32 имени Unicode Path ZIP не совпадает")
            unicode_filename = payload[5:].decode("utf-8")
            if (
                not unicode_filename
                or "\x00" in unicode_filename
                or unicode_filename.startswith("\ufeff")
            ):
                raise ValueError("Недопустимое имя Unicode Path ZIP")
            if unicode_filename.endswith("/") != raw_filename.endswith(b"/"):
                raise ValueError("Unicode Path ZIP изменяет тип записи")
        offset = ending
    return unicode_filename


def _preflight_directory(
    stream: BinaryIO,
    file_size: int,
    cancel: Event,
    limits: ArchiveLimits,
) -> tuple[bytes, ...]:
    check_cancel(cancel)
    tail_size = min(file_size, 65_557)
    stream.seek(file_size - tail_size)
    tail = stream.read(tail_size)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise zipfile.BadZipFile("Не найден каталог ZIP")
    header = tail[offset:offset + 22]
    comment_size = int.from_bytes(header[20:22], "little")
    if offset + 22 + comment_size != len(tail):
        raise zipfile.BadZipFile("Некорректное окончание ZIP")
    end_offset = file_size - tail_size + offset
    if end_offset >= 20:
        stream.seek(end_offset - 20)
        if stream.read(4) == b"PK\x06\x07":
            raise ValueError(
                "ZIP64 не поддерживается для сравнения содержимого"
            )
    disk_number = int.from_bytes(header[4:6], "little")
    directory_disk = int.from_bytes(header[6:8], "little")
    disk_entries = int.from_bytes(header[8:10], "little")
    entry_count = int.from_bytes(header[10:12], "little")
    directory_size = int.from_bytes(header[12:16], "little")
    directory_offset = int.from_bytes(header[16:20], "little")
    if disk_number or directory_disk or disk_entries != entry_count:
        raise ValueError("Многотомные ZIP не поддерживаются")
    if (
        entry_count == 0xFFFF
        or directory_size == 0xFFFFFFFF
        or directory_offset == 0xFFFFFFFF
    ):
        raise ValueError("ZIP64 не поддерживается для сравнения содержимого")
    if entry_count > limits.max_entries:
        raise ValueError("Превышен лимит количества записей ZIP")
    if directory_size > limits.max_directory_bytes:
        raise ValueError("Превышен лимит размера каталога ZIP")
    start_offset = end_offset - directory_size
    if start_offset < 0 or directory_offset > start_offset:
        raise zipfile.BadZipFile("Некорректное смещение каталога ZIP")
    stream.seek(start_offset)
    actual_entries = 0
    total_bytes = 0
    raw_names: list[bytes] = []
    while stream.tell() < end_offset:
        check_cancel(cancel)
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            raise zipfile.BadZipFile("Повреждён каталог ZIP")
        actual_entries += 1
        if actual_entries > limits.max_entries:
            raise ValueError("Превышен лимит количества записей ZIP")
        compressed_size = int.from_bytes(header[20:24], "little")
        member_size = int.from_bytes(header[24:28], "little")
        filename_size = int.from_bytes(header[28:30], "little")
        extra_size = int.from_bytes(header[30:32], "little")
        member_comment_size = int.from_bytes(header[32:34], "little")
        member_disk = int.from_bytes(header[34:36], "little")
        member_offset = int.from_bytes(header[42:46], "little")
        if member_disk:
            raise ValueError("Многотомные ZIP не поддерживаются")
        if 0xFFFFFFFF in (compressed_size, member_size, member_offset):
            raise ValueError(
                "ZIP64 не поддерживается для сравнения содержимого"
            )
        compression = int.from_bytes(header[10:12], "little")
        if compression not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("Поддерживаются только ZIP Store и Deflate")
        if int.from_bytes(header[8:10], "little") & 1:
            raise ValueError("Зашифрованный ZIP не поддерживается")
        _validate_sizes(member_size, compressed_size, limits)
        total_bytes += member_size
        if total_bytes > limits.max_total_bytes:
            raise ValueError("Превышен лимит суммарного размера записей ZIP")
        next_offset = (
            stream.tell() + filename_size + extra_size + member_comment_size
        )
        if next_offset > end_offset:
            raise zipfile.BadZipFile("Запись выходит за границы каталога ZIP")
        raw_filename = stream.read(filename_size)
        extra = stream.read(extra_size)
        if len(raw_filename) != filename_size or len(extra) != extra_size:
            raise zipfile.BadZipFile("Метаданные имени ZIP усечены")
        if not raw_filename or b"\x00" in raw_filename:
            raise ValueError("Недопустимое имя записи ZIP")
        unicode_filename = _unicode_path_name(extra, raw_filename)
        flags = int.from_bytes(header[8:10], "little")
        if flags & UTF8_FLAG:
            filename = raw_filename.decode("utf-8")
            if unicode_filename is not None and unicode_filename != filename:
                raise ValueError("Unicode Path ZIP противоречит флагу UTF-8")
        raw_names.append(raw_filename)
        stream.seek(next_offset)
    if actual_entries != entry_count or stream.tell() != end_offset:
        raise zipfile.BadZipFile(
            "Количество записей каталога ZIP не совпадает"
        )
    check_cancel(cancel)
    stream.seek(0)
    return tuple(raw_names)


def _decode_member_name(
    stream: BinaryIO,
    member: zipfile.ZipInfo,
    raw_filename: bytes,
    file_size: int,
) -> tuple[str, ArchiveNameAmbiguity | None, int]:
    stream.seek(member.header_offset)
    local_header = stream.read(30)
    if len(local_header) != 30 or local_header[:4] != b"PK\x03\x04":
        raise zipfile.BadZipFile("Повреждён локальный заголовок ZIP")
    local_flags = int.from_bytes(local_header[6:8], "little")
    if (local_flags ^ member.flag_bits) & UTF8_FLAG:
        raise ValueError("Флаги UTF-8 заголовков ZIP не совпадают")
    filename_size = int.from_bytes(local_header[26:28], "little")
    extra_size = int.from_bytes(local_header[28:30], "little")
    metadata_size = 30 + filename_size + extra_size
    if member.header_offset + metadata_size > file_size:
        raise zipfile.BadZipFile("Локальные метаданные ZIP выходят за границы")
    local_filename = stream.read(filename_size)
    local_extra = stream.read(extra_size)
    if len(local_extra) != extra_size or local_filename != raw_filename:
        raise zipfile.BadZipFile("Локальное имя ZIP не совпадает с каталогом")
    central_unicode = _unicode_path_name(member.extra, raw_filename)
    local_unicode = _unicode_path_name(local_extra, raw_filename)
    if (
        central_unicode is not None
        and local_unicode is not None
        and central_unicode != local_unicode
    ):
        raise ValueError("Поля Unicode Path заголовков ZIP не совпадают")
    unicode_filename = central_unicode or local_unicode
    ambiguity: ArchiveNameAmbiguity | None = None
    if member.flag_bits & UTF8_FLAG:
        filename = raw_filename.decode("utf-8")
        if unicode_filename is not None and unicode_filename != filename:
            raise ValueError("Unicode Path ZIP противоречит флагу UTF-8")
    elif unicode_filename is not None:
        filename = unicode_filename
    else:
        filename = raw_filename.decode("cp437")
        try:
            utf8_filename = raw_filename.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            if utf8_filename != filename:
                ambiguity = ArchiveNameAmbiguity(
                    cp437_filename=filename,
                    utf8_filename=utf8_filename,
                    raw_filename_hex=raw_filename.hex(),
                )
                metadata_size += len(raw_filename) * 2
                metadata_size += len(utf8_filename.encode("utf-8"))
    metadata_size += len(filename.encode("utf-8"))
    return filename, ambiguity, metadata_size


def _serialized(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, separators=(",", ":")
    ).encode("ascii") + b"\n"


def zip_manifest(
    path: Path,
    expected: FileFingerprint,
    cancel: Event,
    limits: ArchiveLimits | None = None,
) -> ZipManifest:
    check_cancel(cancel)
    configured = limits if limits is not None else ArchiveLimits()
    entries: list[ArchiveEntry] = []
    ambiguities: list[ArchiveNameAmbiguity] = []
    names: set[str] = set()
    seen_raw_names: set[bytes] = set()
    decoded_names: list[str] = []
    metadata_digest = hashlib.sha256()
    total_read = 0
    name_metadata_bytes = 0
    with open_verified_file(path, expected) as (stream, before):
        raw_names = _preflight_directory(
            stream, before.size, cancel, configured
        )
        with zipfile.ZipFile(stream) as archive:
            members = archive.infolist()
            if len(members) != len(raw_names):
                raise zipfile.BadZipFile("Каталог имён ZIP не совпадает")
            for member, raw_filename in zip(members, raw_names, strict=True):
                check_cancel(cancel)
                if raw_filename in seen_raw_names:
                    raise ValueError("Повторяющееся имя записи ZIP")
                seen_raw_names.add(raw_filename)
                filename, ambiguity, metadata_size = _decode_member_name(
                    stream, member, raw_filename, before.size
                )
                name_metadata_bytes += metadata_size
                if name_metadata_bytes > configured.max_directory_bytes:
                    raise ValueError("Превышен лимит метаданных имён ZIP")
                if filename in names:
                    raise ValueError("Повторяющееся декодированное имя ZIP")
                names.add(filename)
                decoded_names.append(filename)
                if ambiguity is not None:
                    ambiguities.append(ambiguity)
            metadata_digest.update(_serialized(archive.comment.hex()))
            for member, filename, raw_filename in zip(
                members, decoded_names, raw_names, strict=True
            ):
                check_cancel(cancel)
                _validate_sizes(
                    member.file_size, member.compress_size, configured
                )
                remaining = configured.max_total_bytes - total_read
                maximum = min(
                    member.file_size, configured.max_entry_bytes, remaining
                )
                with archive.open(member) as content:
                    digest, count = stream_hash(content, cancel, maximum)
                if count != member.file_size:
                    raise zipfile.BadZipFile("Размер записи ZIP не совпадает")
                total_read += count
                mode = member.external_attr >> 16
                kind: Literal["file", "directory", "symlink"] = "file"
                if member.is_dir():
                    kind = "directory"
                elif stat.S_ISLNK(mode):
                    kind = "symlink"
                entries.append(ArchiveEntry(
                    filename, kind, count, digest
                ))
                metadata_digest.update(_serialized((
                    member.filename,
                    raw_filename.hex(),
                    filename,
                    member.date_time,
                    member.external_attr,
                    member.internal_attr,
                    member.create_system,
                    member.create_version,
                    member.extract_version,
                    member.flag_bits,
                    member.compress_type,
                    member.extra.hex(),
                    member.comment.hex(),
                )))
    ordered_entries = tuple(sorted(entries))
    content_digest = hashlib.sha256()
    for entry in ordered_entries:
        check_cancel(cancel)
        content_digest.update(_serialized((
            entry.filename, entry.kind, entry.size, entry.sha256
        )))
    ordered_ambiguities = tuple(sorted(
        ambiguities, key=lambda name_issue: name_issue.cp437_filename
    ))
    for ambiguity in ordered_ambiguities:
        check_cancel(cancel)
        content_digest.update(_serialized((
            "ambiguous-name", ambiguity.raw_filename_hex,
            ambiguity.utf8_filename,
        )))
    check_cancel(cancel)
    return ZipManifest(
        content_sha256=content_digest.hexdigest(),
        metadata_sha256=metadata_digest.hexdigest(),
        entries=ordered_entries,
        name_ambiguities=ordered_ambiguities,
    )
