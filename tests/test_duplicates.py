import os
import zipfile

from core.duplicates import find_exact_duplicates, find_zip_content_matches
from core.errors import ScanCancelled
from core.scanner import scan_folders
from tests.support import FilesystemTestCase


class DuplicateTests(FilesystemTestCase):
    def test_identical_and_renamed_files(self) -> None:
        self.write_file("first.bin")
        self.write_file("renamed.data")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertEqual(report.possible_local_bytes, len(b"example"))

    def test_same_names_with_different_content(self) -> None:
        self.write_file("first/data.bin", b"first")
        self.write_file("second/data.bin", b"other")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.exact_duplicates, ())

    def test_same_sizes_with_different_content(self) -> None:
        self.write_file("first.bin", b"1234")
        self.write_file("second.bin", b"4321")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.exact_duplicates, ())

    def test_three_files_count_only_two_redundant_copies(self) -> None:
        for filename in ("first", "second", "third"):
            self.write_file(filename, b"12345")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(
            report.exact_duplicates[0].distinct_file_identities, 3
        )
        self.assertEqual(report.possible_local_bytes, 10)

    def test_empty_duplicate_files_have_no_savings(self) -> None:
        for filename in ("first", "second", "third"):
            self.write_file(filename, b"")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(len(report.exact_duplicates[0].files), 3)
        self.assertEqual(report.possible_local_bytes, 0)

    def test_overlapping_and_repeated_roots_do_not_repeat_paths(self) -> None:
        self.write_file("first.bin")
        self.write_file("nested/second.bin")
        for roots in (
            [self.root, self.root / "nested", self.root],
            [self.root / "nested", self.root],
        ):
            with self.subTest(roots=roots):
                report = scan_folders(roots, self.cancel)
                self.assertEqual(report.file_count, 2)
                self.assertEqual(report.possible_local_bytes, 7)

    def test_hardlinks_alone_do_not_free_space(self) -> None:
        source = self.write_file("first.bin")
        os.link(source, self.root / "alias.bin")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.file_count, 2)
        self.assertEqual(
            report.exact_duplicates[0].distinct_file_identities, 1
        )
        self.assertEqual(report.possible_local_bytes, 0)
        self.assertEqual(report.total_bytes, 14)
        self.assertEqual(report.unique_file_bytes, 7)

    def test_hardlinks_and_independent_copy(self) -> None:
        source = self.write_file("first.bin")
        os.link(source, self.root / "alias.bin")
        self.write_file("copy.bin")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(
            report.exact_duplicates[0].distinct_file_identities, 2
        )
        self.assertEqual(report.possible_local_bytes, 7)

    def test_unscanned_hardlinks_prevent_overestimated_savings(self) -> None:
        first = self.write_file("selected/first.bin")
        second = self.write_file("selected/second.bin")
        os.link(first, self.root / "outside-first.bin")
        os.link(second, self.root / "outside-second.bin")
        report = scan_folders([self.root / "selected"], self.cancel)
        self.assertEqual(report.possible_local_bytes, 0)

    def test_unscanned_hardlink_can_retain_one_identity(self) -> None:
        source = self.write_file("selected/first.bin")
        os.link(source, self.root / "outside.bin")
        self.write_file("selected/second.bin")
        self.write_file("selected/third.bin")
        report = scan_folders([self.root / "selected"], self.cancel)
        self.assertEqual(report.possible_local_bytes, 14)

    def test_zip_content_matches_are_not_added_to_exact_savings(self) -> None:
        first = self.write_zip("first.zip", [("data", b"value" * 100)])
        self.write_file("copy.zip", first.read_bytes())
        self.write_zip(
            "compressed.zip", [("data", b"value" * 100)], zipfile.ZIP_DEFLATED
        )
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertEqual(len(report.zip_content_matches), 1)
        self.assertEqual(report.possible_local_bytes, first.stat().st_size)

    def test_separate_duplicate_groups_sum_once(self) -> None:
        self.write_file("first", b"123")
        self.write_file("second", b"123")
        self.write_file("third", b"abcde")
        self.write_file("fourth", b"abcde")
        self.write_file("fifth", b"abcde")
        report = scan_folders([self.root], self.cancel)
        self.assertEqual(report.possible_local_bytes, 13)
        self.assertEqual(
            [group.possible_local_bytes for group in report.exact_duplicates],
            [10, 3],
        )

    def test_grouping_honors_cancellation(self) -> None:
        self.cancel.set()
        for grouping in (find_exact_duplicates, find_zip_content_matches):
            with self.subTest(grouping=grouping):
                with self.assertRaises(ScanCancelled):
                    grouping([], self.cancel)
