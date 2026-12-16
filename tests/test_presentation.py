from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import PropertyMock, patch

from core.errors import ScanCancelled
from models.scan_result import ExactDuplicateGroup, FileFingerprint, FileRecord, ScanResult, ZipContentGroup
from qt_ui import presentation
from qt_ui.presentation import TableRow, prepare_report


class PresentationCancellationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cancel = Event()
        self.root = Path("/synthetic-presentation")
        self.records = tuple(
            FileRecord(
                directory=self.root, name=f"{index:04d}.bin", file=f"Disk/{index:04d}.bin",
                sha256="a" * 64, fingerprint=FileFingerprint(1, index + 1, 64, 0, 0, 1),
                scan_root=self.root,
            )
            for index in range(64)
        )
        group = ExactDuplicateGroup(
            "a" * 64, 64, tuple(record.file for record in self.records), len(self.records),
            64 * (len(self.records) - 1),
        )
        self.report = ScanResult(
            datetime.now(UTC), (str(self.root),), self.records, (group,), (), (),
            scan_roots=(self.root,),
        )

    def assert_row_construction_cancelled(self, report: ScanResult) -> None:
        original = presentation._file_row

        def create_row(record: FileRecord) -> TableRow:
            self.cancel.set()
            return original(record)

        with patch.object(presentation, "_file_row", side_effect=create_row) as build:
            with self.assertRaises(ScanCancelled):
                prepare_report(report, self.cancel)
            self.assertEqual(build.call_count, 1)

    def test_exact_duplicate_group_cancels_during_member_row_construction(self) -> None:
        self.assert_row_construction_cancelled(self.report)

    def test_zip_content_group_cancels_during_member_row_construction(self) -> None:
        group = ZipContentGroup("b" * 64, self.records, 1)
        report = replace(self.report, exact_duplicates=(), zip_content_matches=(group,))
        self.assert_row_construction_cancelled(report)

    def test_search_text_construction_cancels_before_next_member(self) -> None:
        def make_detail() -> str:
            self.cancel.set()
            return "summary"

        with patch.object(TableRow, "detail", new_callable=PropertyMock, side_effect=make_detail) as detail:
            with self.assertRaises(ScanCancelled):
                prepare_report(self.report, self.cancel)
            self.assertEqual(detail.call_count, 1)

    def test_completed_search_text_preserves_order_and_original_format(self) -> None:
        prepared = prepare_report(self.report, self.cancel)
        (group,) = prepared.duplicates
        self.assertEqual(len(group.children), len(self.records))
        self.assertEqual(tuple(row.record for row in group.children), self.records)
        expected = "\n".join(row.detail for row in (group.summary, *group.children)).casefold()
        self.assertEqual(group.search_text, expected)
        self.assertFalse(prepared.tables_truncated)
