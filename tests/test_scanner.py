import hashlib
import os
import zipfile
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

from core.archives import ArchiveLimits
from core.errors import ScanCancelled
from core.hashing import hash_file, open_directory
from core.scanner import scan_folders
from models.scan_result import FileFingerprint, ScanProgress, ZipManifest
from services.report_service import markdown_report
from tests.support import FilesystemTestCase


class ScannerTests(FilesystemTestCase):
    def test_original_duplicates_and_zip_content_scenario(self) -> None:
        self.write_file("first.bin")
        self.write_file("renamed.bin")
        self.write_file("different.bin", b"another")
        entries = [("folder/", b""), ("folder/data.json", b'{"value": 123}')]
        first = self.write_zip("first.zip", entries)
        self.write_zip("second.zip", entries, zipfile.ZIP_DEFLATED)
        self.write_file("copy.zip", first.read_bytes())
        self.write_file("broken.zip", b"not a zip")
        (self.root / "link.bin").symlink_to(self.root / "first.bin")
        before = {
            source.name: hashlib.sha256(source.read_bytes()).hexdigest()
            for source in self.root.iterdir() if not source.is_symlink()
        }
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 7)
        self.assertEqual(len(report.exact_duplicates), 2)
        self.assertEqual(len(report.zip_content_matches), 1)
        self.assertEqual(report.zip_content_matches[0].entry_count, 2)
        self.assertEqual(len(report.issues), 2)
        self.assertIn("renamed.bin", markdown_report(report))
        after = {
            source.name: hashlib.sha256(source.read_bytes()).hexdigest()
            for source in self.root.iterdir() if not source.is_symlink()
        }
        self.assertEqual(before, after)

    def test_empty_root_and_empty_selection(self) -> None:
        for roots in ([], [self.root]):
            with self.subTest(roots=roots):
                report = scan_folders(roots, self.cancel)
                self.assertEqual(report.file_count, 0)
                self.assertEqual(report.total_bytes, 0)
                self.assertEqual(report.issues, ())

    def test_missing_root_is_reported(self) -> None:
        report = scan_folders([self.root / "missing"], self.cancel)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_file_root_is_reported(self) -> None:
        source = self.write_file("file.bin")
        report = scan_folders([source], self.cancel)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_symbolic_root_is_not_followed(self) -> None:
        source = self.write_file("target/data.bin")
        symbolic = self.root / "alias"
        symbolic.symlink_to(source.parent, target_is_directory=True)
        report = scan_folders([symbolic], self.cancel)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_symbolic_directory_cycle_is_not_followed(self) -> None:
        self.write_file("folder/data.bin")
        (self.root / "folder/cycle").symlink_to(
            self.root, target_is_directory=True
        )
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertEqual(len(report.issues), 1)

    def test_special_file_is_skipped(self) -> None:
        os.mkfifo(self.root / "pipe")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_cancel_before_scan(self) -> None:
        self.cancel.set()
        with self.assertRaises(ScanCancelled):
            scan_folders([self.root], self.cancel)

    def test_cancel_from_progress_does_not_return_partial_report(self) -> None:
        self.write_file("data.bin")

        def cancel_scan(update: ScanProgress) -> None:
            self.assertEqual(update.current, 1)
            self.cancel.set()

        with self.assertRaises(ScanCancelled):
            scan_folders([self.root], self.cancel, cancel_scan)

    def test_cancel_during_directory_enumeration(self) -> None:
        self.write_file("data.bin")
        original_scandir = os.scandir

        @contextmanager
        def interrupted_scandir(
            descriptor: int,
        ) -> Iterator[Iterator[os.DirEntry[str]]]:
            with original_scandir(descriptor) as entries:
                self.cancel.set()
                yield entries

        with patch("core.scanner.os.scandir", side_effect=interrupted_scandir):
            with self.assertRaises(ScanCancelled):
                scan_folders([self.root], self.cancel)

    def test_file_access_error_does_not_abort_other_files(self) -> None:
        self.write_file("blocked.bin")
        self.write_file("readable.bin", b"other")

        def selective_hash(
            source: Path,
            cancel: Event,
            expected: FileFingerprint | None,
        ) -> tuple[str, FileFingerprint]:
            if source.name == "blocked.bin":
                raise PermissionError("Нет доступа")
            return hash_file(source, cancel, expected)

        with patch("core.scanner.hash_file", side_effect=selective_hash):
            report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertTrue(report.inventory[0].file.endswith("readable.bin"))
        self.assertEqual(len(report.issues), 1)
        self.assertIn("Нет доступа", report.issues[0].error)

    def test_directory_access_error_does_not_abort_other_files(self) -> None:
        self.write_file("blocked/data.bin")
        self.write_file("readable.bin")

        def selective_directory(
            directory: Path,
        ) -> AbstractContextManager[int]:
            if directory.name == "blocked":
                raise PermissionError("Нет доступа к папке")
            return open_directory(directory)

        with patch(
            "core.scanner.open_directory", side_effect=selective_directory
        ):
            report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 1)
        self.assertEqual(len(report.issues), 1)

    def test_file_modified_after_inventory_is_excluded(self) -> None:
        source = self.write_file("data.bin", b"first")

        def change_before_read(update: ScanProgress) -> None:
            if update.file.endswith(f"/{source.name}"):
                source.write_bytes(b"other")

        report = scan_folders([self.root], self.cancel, change_before_read)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_previously_hashed_file_is_revalidated(self) -> None:
        first = self.write_file("first.bin")
        self.write_file("second.bin")

        def change_previous(update: ScanProgress) -> None:
            if update.current == 2:
                first.write_bytes(b"changed")

        report = scan_folders([self.root], self.cancel, change_previous)
        self.assertEqual(report.file_count, 1)
        self.assertEqual(report.exact_duplicates, ())
        self.assertEqual(len(report.issues), 1)

    def test_file_removed_after_inventory_is_reported(self) -> None:
        source = self.write_file("data.bin")

        def remove_before_read(update: ScanProgress) -> None:
            if update.file.endswith(f"/{source.name}"):
                source.unlink()

        report = scan_folders([self.root], self.cancel, remove_before_read)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)

    def test_callback_failure_is_not_hidden(self) -> None:
        self.write_file("data.bin")

        def failed_callback(update: ScanProgress) -> None:
            raise RuntimeError(f"Ошибка обработчика: {update.file}")

        with self.assertRaisesRegex(RuntimeError, "обработчика"):
            scan_folders([self.root], self.cancel, failed_callback)

    def test_scan_preserves_source_data_and_metadata(self) -> None:
        self.write_file("first.bin")
        self.write_zip("archive.zip", [("data", b"value")])

        def snapshot() -> dict[str, tuple[bytes, int, int, int, int]]:
            return {
                source.name: (
                    source.read_bytes(), source.stat().st_size,
                    source.stat().st_mtime_ns, source.stat().st_ctime_ns,
                    source.stat().st_mode,
                )
                for source in self.root.iterdir()
            }

        before = snapshot()
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.issues, ())
        self.assertEqual(snapshot(), before)

    def test_progress_order_and_totals(self) -> None:
        self.write_file("second.bin")
        self.write_file("first.bin")
        updates: list[ScanProgress] = []
        report = scan_folders([self.root], self.cancel, updates.append)
        self.assertEqual([update.current for update in updates], [1, 2])
        self.assertEqual([update.total for update in updates], [2, 2])
        self.assertEqual(
            [update.file for update in updates],
            [record.file for record in report.inventory],
        )

    def test_parent_replaced_with_symlink_is_not_read(self) -> None:
        source = self.write_file("selected/data.bin")
        target = self.write_file("target/data.bin", b"outside selection")
        selected = source.parent

        def replace_parent(update: ScanProgress) -> None:
            if update.current == 1:
                selected.rename(self.root / "moved")
                selected.symlink_to(target.parent, target_is_directory=True)

        with patch("core.hashing.stream_hash") as reader:
            report = scan_folders([selected], self.cancel, replace_parent)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)
        reader.assert_not_called()

    def test_archive_modified_before_failure_is_excluded(self) -> None:
        self.write_zip("changed.zip", [("data", b"value")])

        def changed_archive(
            path: Path,
            _expected: FileFingerprint,
            _cancel: Event,
            _limits: ArchiveLimits | None,
        ) -> ZipManifest:
            path.write_bytes(b"changed")
            raise zipfile.BadZipFile("archive failure")

        with patch("core.scanner.zip_manifest", side_effect=changed_archive):
            report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)
