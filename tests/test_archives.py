import stat
import zipfile
from threading import Event
from typing import BinaryIO
from unittest.mock import patch

from core.archives import ArchiveLimits, zip_manifest
from core.errors import FileChangedError, ScanCancelled
from core.hashing import hash_file, stream_hash
from core.scanner import scan_folders
from tests.support import FilesystemTestCase


class ArchiveTests(FilesystemTestCase):
    def test_different_compression_same_content(self) -> None:
        entries = [("folder/", b""), ("folder/data.json", b'{"value": 123}')]
        first = self.write_zip("first.zip", entries)
        second = self.write_zip("second.zip", entries, zipfile.ZIP_DEFLATED)
        first_manifest = self.manifest(first)
        second_manifest = self.manifest(second)
        self.assertNotEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(
            first_manifest.content_sha256, second_manifest.content_sha256
        )
        self.assertNotEqual(
            first_manifest.metadata_sha256, second_manifest.metadata_sha256
        )
        self.assertEqual(len(first_manifest.entries), 2)

    def test_reordered_entries_preserve_only_content_hash(self) -> None:
        entries = [("first", b"data"), ("second", b"value")]
        first = self.manifest(self.write_zip("first.zip", entries))
        second = self.manifest(self.write_zip(
            "second.zip", list(reversed(entries))
        ))
        self.assertEqual(first.content_sha256, second.content_sha256)
        self.assertNotEqual(first.metadata_sha256, second.metadata_sha256)

    def test_different_content_is_not_equal(self) -> None:
        first = self.manifest(self.write_zip("first.zip", [("data", b"1234")]))
        second = self.manifest(self.write_zip(
            "second.zip", [("data", b"4321")]
        ))
        self.assertNotEqual(first.content_sha256, second.content_sha256)

    def test_different_names_are_not_equal(self) -> None:
        first = self.manifest(self.write_zip(
            "first.zip", [("first", b"same")]
        ))
        second = self.manifest(self.write_zip(
            "second.zip", [("other", b"same")]
        ))
        self.assertNotEqual(first.content_sha256, second.content_sha256)

    def test_extra_empty_directory_distinguishes_archives(self) -> None:
        self.write_zip("first.zip", [("data.json", b"{}")])
        self.write_zip("second.zip", [("data.json", b"{}"), ("empty/", b"")])
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.zip_content_matches, ())

    def test_empty_archives(self) -> None:
        first = self.manifest(self.write_zip("first.zip", [], comment=b"one"))
        second = self.manifest(self.write_zip(
            "second.zip", [], comment=b"two"
        ))
        self.assertEqual(first.entries, ())
        self.assertEqual(first.content_sha256, second.content_sha256)
        self.assertNotEqual(first.metadata_sha256, second.metadata_sha256)

    def test_broken_archive_remains_in_raw_inventory(self) -> None:
        self.write_file("broken.zip", b"not a zip")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertIsNone(report.inventory[0].archive)
        self.assertEqual(len(report.issues), 1)
        self.assertIn("ZIP:", report.issues[0].error)

    def test_duplicate_names_preserve_only_exact_matches(self) -> None:
        with self.assertWarnsRegex(UserWarning, "Duplicate name"):
            first = self.write_zip(
                "first.zip", [("data", b"one"), ("data", b"two")]
            )
        self.write_file("copy.zip", first.read_bytes())
        with self.assertWarnsRegex(UserWarning, "Duplicate name"):
            self.write_zip(
                "reversed.zip", [("data", b"two"), ("data", b"one")]
            )
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 3)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertEqual(report.zip_content_matches, ())
        self.assertEqual(len(report.issues), 3)
        self.assertTrue(all(
            "Повторяющееся" in issue.error for issue in report.issues
        ))

    def test_entry_count_limit_runs_before_zipfile_parsing(self) -> None:
        source = self.write_zip(
            "many.zip", [("first", b"a"), ("second", b"b")]
        )
        _, fingerprint = hash_file(source, self.cancel)
        with patch("core.archives.zipfile.ZipFile") as archive_constructor:
            with self.assertRaisesRegex(ValueError, "количества"):
                zip_manifest(
                    source, fingerprint, self.cancel,
                    ArchiveLimits(max_entries=1),
                )
        archive_constructor.assert_not_called()

    def test_forged_entry_count_does_not_bypass_preflight_limit(self) -> None:
        source = self.write_zip(
            "forged.zip", [("first", b"a"), ("second", b"b")]
        )
        payload = bytearray(source.read_bytes())
        offset = payload.rfind(b"PK\x05\x06")
        payload[offset + 8:offset + 12] = b"\x01\x00\x01\x00"
        source.write_bytes(payload)
        with patch("core.archives.zipfile.ZipFile") as archive_constructor:
            with self.assertRaisesRegex(ValueError, "количества"):
                self.manifest(source, ArchiveLimits(max_entries=1))
        archive_constructor.assert_not_called()

    def test_directory_size_limit(self) -> None:
        source = self.write_zip("directory.zip", [("filename", b"a")])
        with self.assertRaisesRegex(ValueError, "каталога"):
            self.manifest(source, ArchiveLimits(max_directory_bytes=10))

    def test_single_entry_size_limit(self) -> None:
        source = self.write_zip("large.zip", [("data", b"12345")])
        with self.assertRaisesRegex(ValueError, "размера записи"):
            self.manifest(source, ArchiveLimits(max_entry_bytes=4))

    def test_total_uncompressed_size_limit(self) -> None:
        source = self.write_zip(
            "large.zip", [("first", b"1234"), ("second", b"1234")]
        )
        with self.assertRaisesRegex(ValueError, "суммарного"):
            self.manifest(source, ArchiveLimits(max_total_bytes=7))

    def test_compression_ratio_limit(self) -> None:
        source = self.write_zip(
            "ratio.zip", [("data", b"x" * 10_000)], zipfile.ZIP_DEFLATED
        )
        with self.assertRaisesRegex(ValueError, "степени сжатия"):
            self.manifest(source, ArchiveLimits(max_compression_ratio=2.0))

    def test_corrupted_crc_is_reported(self) -> None:
        source = self.write_zip("crc.zip", [("data", b"known-payload")])
        payload = source.read_bytes().replace(
            b"known-payload", b"wrong-payload", 1
        )
        source.write_bytes(payload)
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertIsNone(report.inventory[0].archive)
        self.assertEqual(len(report.issues), 1)
        self.assertIn("CRC", report.issues[0].error)

    def test_encrypted_flag_is_rejected(self) -> None:
        source = self.write_zip("encrypted.zip", [("data", b"a")])
        payload = bytearray(source.read_bytes())
        offset = payload.index(b"PK\x01\x02")
        payload[offset + 8:offset + 10] = b"\x01\x00"
        source.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "Зашифрованный"):
            self.manifest(source)

    def test_unsupported_compression_is_rejected(self) -> None:
        source = self.write_zip("unsupported.zip", [("data", b"a")])
        payload = bytearray(source.read_bytes())
        offset = payload.index(b"PK\x01\x02")
        payload[offset + 10:offset + 12] = (
            zipfile.ZIP_LZMA.to_bytes(2, "little")
        )
        source.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "Store и Deflate"):
            self.manifest(source)

    def test_zip64_directory_is_rejected(self) -> None:
        source = self.write_zip("zip64.zip", [("data", b"a")])
        payload = bytearray(source.read_bytes())
        offset = payload.rfind(b"PK\x05\x06")
        payload[offset + 8:offset + 12] = b"\xff\xff\xff\xff"
        source.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "ZIP64"):
            self.manifest(source)

    def test_multidisk_archive_is_rejected(self) -> None:
        source = self.write_zip("multidisk.zip", [("data", b"a")])
        payload = bytearray(source.read_bytes())
        offset = payload.rfind(b"PK\x05\x06")
        payload[offset + 4:offset + 6] = b"\x01\x00"
        source.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "Многотомные"):
            self.manifest(source)

    def test_member_paths_are_not_extracted(self) -> None:
        source = self.write_zip("paths.zip", [("../escape.txt", b"data")])
        before = set(self.root.iterdir())
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].filename, "../escape.txt")
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertFalse((self.root.parent / "escape.txt").exists())

    def test_member_symlink_is_hashed_as_data(self) -> None:
        source = self.root / "symbolic.zip"
        with zipfile.ZipFile(source, "x") as archive:
            member = zipfile.ZipInfo("alias", (2024, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, b"../target")
        manifest = self.manifest(source)
        self.assertEqual(manifest.entries[0].kind, "symlink")
        self.assertEqual(manifest.entries[0].size, len(b"../target"))

    def test_cancel_before_archive_read(self) -> None:
        source = self.write_zip("cancel.zip", [("data", b"a")])
        _, fingerprint = hash_file(source, self.cancel)
        self.cancel.set()
        with patch("core.archives.open_verified_file") as opener:
            with self.assertRaises(ScanCancelled):
                zip_manifest(source, fingerprint, self.cancel)
        opener.assert_not_called()

    def test_cancel_during_member_read(self) -> None:
        source = self.write_zip("cancel.zip", [("data", b"a")])

        def interrupted_hash(
            stream: BinaryIO,
            cancel: Event,
            maximum_bytes: int | None = None,
        ) -> tuple[str, int]:
            cancel.set()
            return stream_hash(stream, cancel, maximum_bytes)

        with patch("core.archives.stream_hash", side_effect=interrupted_hash):
            with self.assertRaises(ScanCancelled):
                self.manifest(source)

    def test_archive_modified_during_read_is_rejected(self) -> None:
        source = self.write_zip("changed.zip", [("data", b"a")])
        payload = source.read_bytes()

        def changed_hash(
            stream: BinaryIO,
            cancel: Event,
            maximum_bytes: int | None = None,
        ) -> tuple[str, int]:
            result = stream_hash(stream, cancel, maximum_bytes)
            source.write_bytes(payload + b"changed")
            return result

        with patch("core.archives.stream_hash", side_effect=changed_hash):
            with self.assertRaises(FileChangedError):
                self.manifest(source)

    def test_invalid_archive_limits(self) -> None:
        for factory in (
            lambda: ArchiveLimits(max_entries=0),
            lambda: ArchiveLimits(max_total_bytes=-1),
            lambda: ArchiveLimits(max_entry_bytes=0),
            lambda: ArchiveLimits(max_directory_bytes=0),
            lambda: ArchiveLimits(max_compression_ratio=0.5),
            lambda: ArchiveLimits(max_compression_ratio=float("inf")),
            lambda: ArchiveLimits(max_compression_ratio=float("nan")),
        ):
            with self.subTest(factory=factory):
                with self.assertRaises(ValueError):
                    factory()
