import hashlib
import os
import sys
import unittest
import zipfile
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from core.archives import ArchiveLimits
from core.errors import ScanCancelled
from core.hashing import (
    CHUNK_SIZE, SAMPLE_SIZE, SF_DATALESS, hash_file, open_directory_chain,
    read_fingerprint_at, stream_hash,
)
from core.scanner import scan_folders
from models.scan_result import FileFingerprint, ScanMode, ScanProgress, ScanStage, ZipManifest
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

        def selective_directory(directory: Path, *args, **kwargs) -> AbstractContextManager:
            if directory.name == "blocked":
                raise PermissionError("Нет доступа к папке")
            return open_directory_chain(directory, *args, **kwargs)

        with patch(
            "core.scanner.open_directory_chain", side_effect=selective_directory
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

    def test_fast_skips_unique_sizes_and_full_hashes_every_record(self) -> None:
        self.write_file("a.bin", b"first")
        self.write_file("b.bin", b"second")
        with patch("core.scanner.hash_file", wraps=hash_file) as read:
            fast = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
            read.assert_not_called()
            full = scan_folders([self.root], self.cancel, mode=ScanMode.FULL, analyze_zip=False)
            self.assertEqual(read.call_count, 2)
        self.assertEqual([record.sha256 for record in fast.inventory], [None, None])
        self.assertEqual(fast.exact_duplicates, ())
        self.assertEqual([record.sha256 for record in full.inventory], [
            hashlib.sha256(b"first").hexdigest(), hashlib.sha256(b"second").hexdigest(),
        ])

    def test_samples_filter_unique_candidates_but_equal_samples_require_full_hashes(self) -> None:
        content = bytearray(CHUNK_SIZE)
        self.write_file("a.bin", content)
        self.write_file("b.bin", content)
        content[2 * SAMPLE_SIZE] = 1
        self.write_file("different-outside-sample.bin", content)
        content[0] = 1
        self.write_file("different-in-sample.bin", content)
        with patch("core.scanner.hash_file", wraps=hash_file) as read:
            report = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
        self.assertEqual(read.call_count, 3)
        group, = report.exact_duplicates
        self.assertEqual([name.rsplit("/", 1)[-1] for name in group.files], ["a.bin", "b.bin"])
        records = {record.path.name: record for record in report.inventory}
        self.assertIsNone(records["different-in-sample.bin"].sha256)
        self.assertIsNotNone(records["different-outside-sample.bin"].sha256)
        self.assertIsNone(records["different-outside-sample.bin"].cleanup)

    def test_equal_full_digests_without_equal_bytes_cannot_authorize_cleanup(self) -> None:
        self.write_file("first.bin", b"abcd")
        self.write_file("second.bin", b"dcba")

        def collision(source, cancel, expected):
            _, fingerprint = hash_file(source, cancel, expected)
            return hashlib.sha256(b"abcd").hexdigest(), fingerprint

        with patch("core.scanner.hash_file", side_effect=collision):
            report = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
        self.assertEqual(report.exact_duplicates, ())
        self.assertTrue(all(record.cleanup is None for record in report.inventory))
        self.assertIn("байты файлов различаются", report.issues[0].error)

    def test_zip_content_is_opt_in_in_fast_mode(self) -> None:
        entries = [("data", b"payload" * 100)]
        first = self.write_zip("first.zip", entries)
        self.write_file("copy.zip", first.read_bytes())
        self.write_zip("packed.zip", entries, zipfile.ZIP_DEFLATED)
        fast = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
        self.assertFalse(fast.zip_analyzed)
        self.assertTrue(all(record.archive is None for record in fast.inventory))
        self.assertEqual(len(fast.exact_duplicates), 1)
        deep = scan_folders([self.root], self.cancel, mode=ScanMode.FAST, analyze_zip=True)
        self.assertTrue(deep.zip_analyzed)
        self.assertEqual(deep.exact_duplicates, fast.exact_duplicates)
        self.assertEqual(len(deep.zip_content_matches), 1)

    def test_fast_revalidates_unhashed_file_and_its_original_parent(self) -> None:
        original = self.write_file("selected/data.bin", b"original")

        def replace_parent(update: ScanProgress) -> None:
            selected = original.parent
            selected.rename(self.root / "moved")
            selected.mkdir()
            os.link(self.root / "moved" / original.name, original)

        report = scan_folders([original.parent], self.cancel, replace_parent, mode=ScanMode.FAST)
        self.assertEqual(report.file_count, 0)
        self.assertEqual(len(report.issues), 1)
        self.assertIn("Родительская папка", report.issues[0].error)

    def test_cancel_during_sampling(self) -> None:
        self.write_file("a.bin", bytes(CHUNK_SIZE))
        self.write_file("b.bin", bytes(CHUNK_SIZE))

        def cancel_on_sample(update: ScanProgress) -> None:
            if update.sampling:
                self.cancel.set()

        with self.assertRaises(ScanCancelled):
            scan_folders([self.root], self.cancel, cancel_on_sample, mode=ScanMode.FAST)

    def test_cancel_during_final_name_validation_discards_inventory(self) -> None:
        self.write_file("a.bin", b"single")
        self.write_file("b.bin", b"another")

        def interrupt(directory: int, name: str) -> FileFingerprint:
            fingerprint = read_fingerprint_at(directory, name)
            self.cancel.set()
            return fingerprint

        with patch("core.scanner.read_fingerprint_at", side_effect=interrupt):
            with self.assertRaises(ScanCancelled):
                scan_folders([self.root], self.cancel, mode=ScanMode.FAST)

    def test_final_validation_keeps_later_batches_after_a_missing_file(self) -> None:
        files = [self.write_file(f"data/{index:03d}.bin", bytes(index)) for index in range(260)]

        def remove_first_at_verification(update: ScanProgress) -> None:
            if update.stage is ScanStage.VERIFICATION:
                files[0].unlink(missing_ok=True)

        report = scan_folders([self.root], self.cancel, remove_first_at_verification,
                              mode=ScanMode.FAST, detailed_progress=True)
        self.assertEqual([record.path for record in report.inventory], files[1:])
        self.assertEqual(len(report.issues), 1)
        self.assertTrue(report.issues[0].file.endswith("/000.bin"))

    @unittest.skipUnless(sys.platform == "darwin", "Флаг dataless доступен в macOS")
    def test_fast_reports_dataless_even_when_file_size_is_unique(self) -> None:
        path = self.write_file("cloud.bin", b"placeholder fixture")
        status = os.stat_result(tuple(path.stat()), {"st_flags": SF_DATALESS})

        def flagged_stat(*, follow_symlinks: bool) -> os.stat_result:
            self.assertFalse(follow_symlinks)
            return status

        @contextmanager
        def flagged_scandir(_directory: int):
            yield iter((SimpleNamespace(name=path.name, stat=flagged_stat),))

        with (
            patch("core.scanner.os.scandir", flagged_scandir),
            patch("core.scanner.hash_file", wraps=hash_file) as read,
        ):
            report = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
        read.assert_not_called()
        self.assertEqual(report.inventory, ())
        self.assertEqual(len(report.issues), 1)
        self.assertIn("облачный placeholder", report.issues[0].error)

    def test_hardlink_reuses_digest_only_after_opening_and_validating_each_alias(self) -> None:
        source = self.write_file("a.bin", b"abc")
        os.link(source, self.root / "b.bin")
        self.write_file("c.bin", b"abc")

        with patch("core.hashing.stream_hash", wraps=stream_hash) as read:
            report = scan_folders([self.root], self.cancel, mode=ScanMode.FULL)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(report.exact_duplicates[0].distinct_file_identities, 2)

        def replace_alias(update: ScanProgress) -> None:
            if update.file.endswith("/b.bin"):
                (self.root / "b.bin").unlink()
                self.write_file("b.bin", b"xyz")

        report = scan_folders([self.root], self.cancel, replace_alias, mode=ScanMode.FULL)
        self.assertEqual([record.path.name for record in report.inventory], ["c.bin"])
        self.assertEqual(report.exact_duplicates, ())
