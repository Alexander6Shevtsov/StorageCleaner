import json
import struct
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from core.archives import ArchiveLimits
from core.scanner import scan_folders
from services.report_service import export_report, markdown_report, report_data
from tests.support import FilesystemTestCase


@dataclass(frozen=True, slots=True)
class RawMember:
    filename: bytes
    content: bytes = b"synthetic image"
    flags: int = 0
    extra: bytes = b""
    local_extra: bytes | None = None
    local_filename: bytes | None = None
    local_flags: int | None = None


def unicode_path(
    raw_filename: bytes,
    filename: str | bytes,
    version: int = 1,
    checksum: int | None = None,
) -> bytes:
    encoded = (
        filename.encode("utf-8") if isinstance(filename, str) else filename
    )
    checksum = zlib.crc32(raw_filename) if checksum is None else checksum
    payload = struct.pack("<BI", version, checksum) + encoded
    return struct.pack("<HH", 0x7075, len(payload)) + payload


class ArchiveNameTests(FilesystemTestCase):
    def write_raw_archive(
        self,
        relative: str,
        members: Sequence[RawMember],
        comment: bytes = b"",
    ) -> Path:
        local_parts: list[bytes] = []
        directory_parts: list[bytes] = []
        offset = 0
        for member in members:
            checksum = zlib.crc32(member.content)
            content_size = len(member.content)
            local_extra = (
                member.extra
                if member.local_extra is None else member.local_extra
            )
            local_filename = (
                member.filename
                if member.local_filename is None else member.local_filename
            )
            local_flags = (
                member.flags
                if member.local_flags is None else member.local_flags
            )
            deferred = bool(member.flags & 8)
            local_header = struct.pack(
                "<4s5H3I2H", b"PK\x03\x04", 20, local_flags, 0, 0, 33,
                0 if deferred else checksum,
                0 if deferred else content_size,
                0 if deferred else content_size,
                len(local_filename), len(local_extra),
            )
            descriptor = (
                struct.pack(
                    "<4s3I", b"PK\x07\x08", checksum,
                    content_size, content_size,
                )
                if deferred else b""
            )
            local_record = (
                local_header + local_filename + local_extra
                + member.content + descriptor
            )
            local_parts.append(local_record)
            directory_parts.append(struct.pack(
                "<4s6H3I5H2I", b"PK\x01\x02", 3 << 8 | 20, 20,
                member.flags, 0, 0, 33, checksum, content_size, content_size,
                len(member.filename), len(member.extra), 0, 0, 0,
                0o100644 << 16, offset,
            ) + member.filename + member.extra)
            offset += len(local_record)
        directory = b"".join(directory_parts)
        ending = struct.pack(
            "<4s4H2IH", b"PK\x05\x06", 0, 0, len(members), len(members),
            len(directory), offset, len(comment),
        )
        return self.write_file(
            relative, b"".join(local_parts) + directory + ending + comment
        )

    def test_unicode_path_restores_cyrillic_name(self) -> None:
        filename = "ауауццуампа.jpg"
        raw_filename = filename.encode("utf-8")
        source = self.write_raw_archive("mac.zip", [RawMember(
            raw_filename, flags=8,
            extra=unicode_path(raw_filename, filename),
        )])
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].filename, filename)
        self.assertTrue(manifest.content_comparison_safe)

    def test_ambiguous_name_does_not_match_confirmed_cp437(self) -> None:
        raw_filename = "ауауццуампа.jpg".encode("utf-8")
        legacy_name = raw_filename.decode("cp437")
        self.write_raw_archive("unmarked.zip", [RawMember(raw_filename)])
        self.write_raw_archive("confirmed.zip", [RawMember(
            legacy_name.encode("utf-8"), flags=0x800,
        )])
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.zip_content_matches, ())
        self.assertEqual(report.possible_local_bytes, 0)

    def test_ambiguous_utf8_is_an_explicit_alternative(self) -> None:
        filename = "ауауццуампа.jpg"
        raw_filename = filename.encode("utf-8")
        source = self.write_raw_archive("mac.zip", [RawMember(
            raw_filename, flags=8,
        )])
        manifest = self.manifest(source)
        self.assertEqual(
            manifest.entries[0].filename, raw_filename.decode("cp437")
        )
        self.assertFalse(manifest.content_comparison_safe)
        self.assertEqual(
            manifest.name_ambiguities[0].utf8_filename, filename
        )
        self.assertEqual(
            manifest.name_ambiguities[0].raw_filename_hex, raw_filename.hex()
        )

    def test_utf8_flag_preserves_multilingual_names(self) -> None:
        for index, filename in enumerate((
            "ауауццуампа.jpg", "café.txt", "日本語.txt",
            "ملف.txt", "photo-📷.jpg", "e\u0301.txt",
        )):
            with self.subTest(filename=filename):
                source = self.write_raw_archive(f"{index}.zip", [RawMember(
                    filename.encode("utf-8"), flags=0x800,
                )])
                manifest = self.manifest(source)
                self.assertEqual(manifest.entries[0].filename, filename)
                self.assertTrue(manifest.content_comparison_safe)
                self.assertEqual(manifest.name_ambiguities, ())

    def test_ascii_latin_names_need_no_encoding_guess(self) -> None:
        filename = "folder/plain-file_123.txt"
        source = self.write_raw_archive("ascii.zip", [RawMember(
            filename.encode("ascii"),
        )])
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].filename, filename)
        self.assertTrue(manifest.content_comparison_safe)

    def test_correct_cp437_latin_names_are_preserved(self) -> None:
        for index, filename in enumerate(("café.txt", "grün.txt")):
            with self.subTest(filename=filename):
                source = self.write_raw_archive(f"{index}.zip", [RawMember(
                    filename.encode("cp437"),
                )])
                manifest = self.manifest(source)
                self.assertEqual(manifest.entries[0].filename, filename)
                self.assertTrue(manifest.content_comparison_safe)

    def test_valid_cp437_spelling_is_not_rewritten_as_utf8(self) -> None:
        raw_filename = b"\xc3\xa9.txt"
        source = self.write_raw_archive("ambiguous.zip", [RawMember(
            raw_filename,
        )])
        manifest = self.manifest(source)
        self.assertEqual(
            manifest.entries[0].filename, raw_filename.decode("cp437")
        )
        self.assertEqual(manifest.name_ambiguities[0].utf8_filename, "é.txt")
        self.assertFalse(manifest.content_comparison_safe)

    def test_confirmed_cp437_and_utf8_can_match(self) -> None:
        filename = "café.txt"
        first = self.write_raw_archive("cp437.zip", [RawMember(
            filename.encode("cp437"),
        )])
        second = self.write_raw_archive("utf8.zip", [RawMember(
            filename.encode("utf-8"), flags=0x800,
        )])
        self.assertEqual(
            self.manifest(first).content_sha256,
            self.manifest(second).content_sha256,
        )
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(len(report.zip_content_matches), 1)

    def test_unicode_path_can_exist_only_in_local_header(self) -> None:
        filename = "фото.jpg"
        raw_filename = filename.encode("utf-8")
        source = self.write_raw_archive("local.zip", [RawMember(
            raw_filename, local_extra=unicode_path(raw_filename, filename),
        )])
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].filename, filename)
        self.assertTrue(manifest.content_comparison_safe)

    def test_unicode_path_can_exist_only_in_central_directory(self) -> None:
        filename = "фото.jpg"
        raw_filename = filename.encode("utf-8")
        source = self.write_raw_archive("central.zip", [RawMember(
            raw_filename, extra=unicode_path(raw_filename, filename),
            local_extra=b"",
        )])
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].filename, filename)
        self.assertTrue(manifest.content_comparison_safe)

    def test_legacy_unicode_path_matches_flagged_utf8(self) -> None:
        filename = "фото.jpg"
        raw_filename = filename.encode("cp1251")
        legacy = self.write_raw_archive("legacy.zip", [RawMember(
            raw_filename, extra=unicode_path(raw_filename, filename),
        )])
        flagged = self.write_raw_archive("utf8.zip", [RawMember(
            filename.encode("utf-8"), flags=0x800,
        )])
        self.assertEqual(self.manifest(legacy).entries[0].filename, filename)
        self.assertEqual(
            self.manifest(legacy).content_sha256,
            self.manifest(flagged).content_sha256,
        )

    def test_unicode_path_agrees_with_utf8_flag(self) -> None:
        filename = "фото.jpg"
        raw_filename = filename.encode("utf-8")
        source = self.write_raw_archive("both.zip", [RawMember(
            raw_filename, flags=0x800,
            extra=unicode_path(raw_filename, filename),
        )])
        self.assertEqual(self.manifest(source).entries[0].filename, filename)

    def test_ambiguous_name_does_not_match_confirmed_utf8(self) -> None:
        raw_filename = "фото.jpg".encode("utf-8")
        self.write_raw_archive("ambiguous.zip", [RawMember(raw_filename)])
        self.write_raw_archive("utf8.zip", [RawMember(
            raw_filename, flags=0x800,
        )])
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.zip_content_matches, ())

    def test_two_ambiguous_archives_are_not_grouped(self) -> None:
        members = [RawMember(b"\xc3\xa9.txt")]
        self.write_raw_archive("first.zip", members, comment=b"first")
        self.write_raw_archive("second.zip", members, comment=b"second")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.zip_content_matches, ())
        self.assertEqual(report.exact_duplicates, ())
        self.assertEqual(len(report.issues), 2)

    def test_ambiguous_archives_still_have_byte_duplicate_groups(self) -> None:
        source = self.write_raw_archive("first.zip", [RawMember(
            "фото.jpg".encode("utf-8"),
        )])
        self.write_file("copy.zip", source.read_bytes())
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertEqual(report.zip_content_matches, ())
        self.assertEqual(report.possible_local_bytes, source.stat().st_size)

    def test_unicode_path_crc_is_checked_before_zipfile_parsing(self) -> None:
        raw_filename = b"legacy.jpg"
        source = self.write_raw_archive("crc.zip", [RawMember(
            raw_filename,
            extra=unicode_path(
                raw_filename, "фото.jpg",
                checksum=zlib.crc32(raw_filename) ^ 0xFFFFFFFF,
            ),
        )])
        with patch("core.archives.zipfile.ZipFile") as constructor:
            with self.assertRaisesRegex(ValueError, "CRC32"):
                self.manifest(source)
        constructor.assert_not_called()

    def test_unknown_unicode_path_version_is_rejected(self) -> None:
        source = self.write_raw_archive("version.zip", [RawMember(
            b"legacy.jpg", extra=unicode_path(b"legacy.jpg", "фото.jpg", 2),
        )])
        with self.assertRaisesRegex(ValueError, "версия"):
            self.manifest(source)

    def test_invalid_unicode_path_utf8_is_rejected(self) -> None:
        source = self.write_raw_archive("invalid.zip", [RawMember(
            b"legacy.jpg", extra=unicode_path(b"legacy.jpg", b"\xff"),
        )])
        with self.assertRaises(UnicodeDecodeError):
            self.manifest(source)

    def test_truncated_unicode_path_payload_is_rejected(self) -> None:
        source = self.write_raw_archive("short.zip", [RawMember(
            b"legacy.jpg", extra=struct.pack("<HH", 0x7075, 4) + b"1234",
        )])
        with self.assertRaisesRegex(ValueError, "версия"):
            self.manifest(source)

    def test_duplicate_unicode_path_fields_are_rejected(self) -> None:
        extra = unicode_path(b"legacy.jpg", "фото.jpg")
        source = self.write_raw_archive("duplicate.zip", [RawMember(
            b"legacy.jpg", extra=extra + extra,
        )])
        with self.assertRaisesRegex(ValueError, "Повторяющееся поле"):
            self.manifest(source)

    def test_unicode_path_cannot_override_utf8_flag(self) -> None:
        raw_filename = "первое.jpg".encode("utf-8")
        source = self.write_raw_archive("conflict.zip", [RawMember(
            raw_filename, flags=0x800,
            extra=unicode_path(raw_filename, "второе.jpg"),
        )])
        with self.assertRaisesRegex(ValueError, "противоречит"):
            self.manifest(source)

    def test_local_unicode_path_cannot_override_utf8_flag(self) -> None:
        raw_filename = "первое.jpg".encode("utf-8")
        source = self.write_raw_archive("local-conflict.zip", [RawMember(
            raw_filename, flags=0x800,
            local_extra=unicode_path(raw_filename, "второе.jpg"),
        )])
        with self.assertRaisesRegex(ValueError, "противоречит"):
            self.manifest(source)

    def test_local_and_central_unicode_paths_must_agree(self) -> None:
        source = self.write_raw_archive("paths.zip", [RawMember(
            b"legacy.jpg", extra=unicode_path(b"legacy.jpg", "первое.jpg"),
            local_extra=unicode_path(b"legacy.jpg", "второе.jpg"),
        )])
        with self.assertRaisesRegex(ValueError, "заголовков ZIP не совпадают"):
            self.manifest(source)

    def test_local_and_central_utf8_flags_must_agree(self) -> None:
        source = self.write_raw_archive("flags.zip", [RawMember(
            b"plain.txt", flags=0x800, local_flags=0,
        )])
        with self.assertRaisesRegex(ValueError, "Флаги UTF-8"):
            self.manifest(source)

    def test_local_and_central_raw_names_must_agree(self) -> None:
        source = self.write_raw_archive("raw-names.zip", [RawMember(
            b"central.txt", local_filename=b"local.txt",
        )])
        with self.assertRaisesRegex(zipfile.BadZipFile, "Локальное имя"):
            self.manifest(source)

    def test_unicode_name_collisions_prevent_content_read(self) -> None:
        source = self.write_raw_archive("collision.zip", [
            RawMember(b"first", extra=unicode_path(b"first", "имя.txt")),
            RawMember(b"second", extra=unicode_path(b"second", "имя.txt")),
        ])
        with patch("core.archives.stream_hash") as reader:
            with self.assertRaisesRegex(ValueError, "декодированное имя"):
                self.manifest(source)
        reader.assert_not_called()

    def test_unicode_paths_cannot_hide_duplicate_raw_names(self) -> None:
        source = self.write_raw_archive("raw-collision.zip", [
            RawMember(b"same", extra=unicode_path(b"same", "первое.txt")),
            RawMember(b"same", extra=unicode_path(b"same", "второе.txt")),
        ])
        with self.assertRaisesRegex(ValueError, "Повторяющееся имя записи"):
            self.manifest(source)

    def test_nul_in_raw_name_is_rejected(self) -> None:
        source = self.write_raw_archive("nul.zip", [
            RawMember(b"name\x00.txt"),
        ])
        with self.assertRaisesRegex(ValueError, "Недопустимое имя"):
            self.manifest(source)

    def test_invalid_unicode_path_names_are_rejected(self) -> None:
        invalid_names = "", "name\x00.txt", "\ufeffname.txt"
        for index, filename in enumerate(invalid_names):
            with self.subTest(filename=filename):
                source = self.write_raw_archive(f"{index}.zip", [RawMember(
                    b"legacy.txt",
                    extra=unicode_path(b"legacy.txt", filename),
                )])
                with self.assertRaisesRegex(ValueError, "Недопустимое имя"):
                    self.manifest(source)

    def test_unicode_path_cannot_change_directory_type(self) -> None:
        source = self.write_raw_archive("directory.zip", [RawMember(
            b"file", extra=unicode_path(b"file", "папка/"),
        )])
        with self.assertRaisesRegex(ValueError, "тип записи"):
            self.manifest(source)

    def test_unknown_extra_fields_do_not_change_cp437_decoding(self) -> None:
        extra = struct.pack("<HH", 0x9999, 3) + b"abc"
        source = self.write_raw_archive("unknown.zip", [RawMember(
            "café.txt".encode("cp437"), extra=extra,
        )])
        self.assertEqual(self.manifest(source).entries[0].filename, "café.txt")

    def test_truncated_local_extra_field_is_rejected(self) -> None:
        source = self.write_raw_archive("truncated.zip", [RawMember(
            b"plain.txt", local_extra=b"\x75\x70\x05",
        )])
        with self.assertRaisesRegex(zipfile.BadZipFile, "дополнительное поле"):
            self.manifest(source)

    def test_local_metadata_is_limited_before_content_read(self) -> None:
        extra = struct.pack("<HH", 0x9999, 200) + b"x" * 200
        source = self.write_raw_archive("metadata.zip", [RawMember(
            b"plain.txt", local_extra=extra,
        )])
        with patch("core.archives.stream_hash") as reader:
            with self.assertRaisesRegex(ValueError, "метаданных имён"):
                self.manifest(source, ArchiveLimits(max_directory_bytes=100))
        reader.assert_not_called()

    def test_invalid_utf8_under_utf8_flag_is_rejected(self) -> None:
        source = self.write_raw_archive("invalid-flag.zip", [RawMember(
            b"\xff.txt", flags=0x800,
        )])
        with self.assertRaises(UnicodeDecodeError):
            self.manifest(source)

    def test_invalid_name_metadata_keeps_stable_raw_hash(self) -> None:
        source = self.write_raw_archive("invalid.zip", [RawMember(
            b"legacy.jpg", extra=unicode_path(b"legacy.jpg", "фото.jpg", 2),
        )])
        before = source.read_bytes()
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertIsNone(report.inventory[0].archive)
        self.assertEqual(len(report.issues), 1)
        self.assertEqual(source.read_bytes(), before)

    def test_unicode_normalization_does_not_merge_distinct_names(self) -> None:
        for index, filename in enumerate(("é.txt", "e\u0301.txt")):
            self.write_raw_archive(f"{index}.zip", [RawMember(
                filename.encode("utf-8"), flags=0x800,
            )])
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.zip_content_matches, ())

    def test_confirmed_unicode_names_survive_json_export(self) -> None:
        filename = "ауауццуампа.jpg"
        raw_filename = filename.encode("utf-8")
        self.write_raw_archive("mac.zip", [RawMember(
            raw_filename, extra=unicode_path(raw_filename, filename),
        )])
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.json"
        export_report(report, destination)
        exported = json.loads(destination.read_text(encoding="utf-8"))
        archive = exported["inventory"][0]["zip"]
        self.assertEqual(archive["entries"][0][0], filename)
        self.assertTrue(archive["content_comparison_safe"])
        self.assertEqual(archive["name_ambiguities"], [])

    def test_ambiguous_names_are_explicit_in_json_and_markdown(self) -> None:
        filename = "ауауццуампа.jpg"
        raw_filename = filename.encode("utf-8")
        self.write_raw_archive("mac.zip", [RawMember(raw_filename, flags=8)])
        report = scan_folders([self.root], self.cancel)
        exported = report_data(report)
        serialized = json.loads(json.dumps(exported))
        archive = serialized["inventory"][0]["zip"]
        self.assertFalse(archive["content_comparison_safe"])
        self.assertEqual(
            archive["entries"][0][0], raw_filename.decode("cp437")
        )
        self.assertEqual(archive["name_ambiguities"], [{
            "cp437_filename": raw_filename.decode("cp437"),
            "utf8_filename": filename,
            "raw_filename_hex": raw_filename.hex(),
        }])
        self.assertIn(filename, markdown_report(report))
        self.assertEqual(len(report.issues), 1)

    def test_unicode_path_does_not_write_or_change_files(self) -> None:
        filename = "../фото.jpg"
        source = self.write_raw_archive("paths.zip", [RawMember(
            b"legacy.jpg", extra=unicode_path(b"legacy.jpg", filename),
        )])
        before = source.read_bytes()
        initial_paths = set(self.root.iterdir())
        self.assertEqual(self.manifest(source).entries[0].filename, filename)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(set(self.root.iterdir()), initial_paths)
