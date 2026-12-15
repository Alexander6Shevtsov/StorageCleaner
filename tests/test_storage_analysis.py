import os
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from core.errors import ScanCancelled
from core.scanner import scan_folders
from core.storage_analysis import FILE_PAGE_SIZE, FileQuery, analyze_folders, select_file_pages, select_files
from models.scan_result import FileFingerprint, FileRecord, ScanIssue, ScanMode, ScanResult, ScanRoot, StorageCapacity
from services.report_service import markdown_report, report_data
from tests.support import FilesystemTestCase


def file_record(
    root: Path, relative: str, size: int, inode: int, *,
    blocks: int | None = None, device: int = 1, links: int = 1,
) -> FileRecord:
    return FileRecord(
        root / relative, f"{root}/{relative}", None, FileFingerprint(device, inode, size, 0, 0, links),
        allocated_blocks=blocks, scan_root=root,
    )


def report_with(*records: FileRecord, **options) -> ScanResult:
    return ScanResult(datetime(2026, 1, 1, tzinfo=timezone.utc), (), records, (), (), (), **options)


class StorageAnalysisTests(unittest.TestCase):
    def test_nested_totals_counts_shares_basis_and_order(self) -> None:
        root = Path("/data")
        report = report_with(
            file_record(root, "smaller/a.bin", 20, 1, blocks=0),
            file_record(root, "largest/sub/a.bin", 60, 2, blocks=3),
            file_record(root, "largest/b.bin", 10, 3),
            file_record(root, "largest/c.bin", 10, 5, blocks=3),
            file_record(root, "root.bin", 10, 4, blocks=1),
        )
        total = analyze_folders(report, Event()).total
        top, = total.children
        largest, smaller = top.children
        subfolder, = largest.children
        self.assertEqual((total.logical_bytes, total.files, total.allocated_bytes, total.unknown_blocks),
                         (110, 5, 7 * 512, 1))
        self.assertEqual((largest.logical_bytes, largest.files, largest.direct_paths), (80, 3, 2))
        self.assertEqual((subfolder.logical_bytes, smaller.logical_bytes, top.direct_paths), (60, 20, 1))
        self.assertEqual(top.logical_bytes, total.logical_bytes)

    def test_separate_volume_beneath_a_scan_root_has_its_own_totals(self) -> None:
        root = Path("/")
        nested = Path("/System/Volumes/Data")
        report = report_with(
            file_record(root, "usr/first.bin", 90, 5, device=1, links=2),
            file_record(nested, "Users/second.bin", 60, 5, device=2, links=2),
        )
        total = analyze_folders(report, Event()).total
        self.assertEqual(total.logical_bytes, 150)
        self.assertEqual([(folder.path, folder.logical_bytes) for folder in total.children],
                         [("/", 90), (str(nested), 60)])
        self.assertEqual([child.path for child in total.children[0].children], ["/usr"])

    def test_folder_index_rolls_up_interleaved_branches_and_preserves_ties(self) -> None:
        root = Path("/data")
        report = report_with(
            file_record(root, "first/file.bin", 1, 1, blocks=1),
            file_record(root, "second/deep/sub/file.bin", 5, 2, blocks=2),
            file_record(root, "first/deep/sub/file.bin", 4, 3, blocks=1),
            file_record(root, "second/other.bin", 0, 4, blocks=0),
        )
        total = analyze_folders(report, Event()).total
        top, = total.children
        first, second = top.children
        self.assertEqual((first.path, second.path), ("/data/first", "/data/second"))
        self.assertEqual((first.logical_bytes, second.logical_bytes, total.logical_bytes), (5, 5, 10))
        self.assertEqual((first.allocated_bytes, second.allocated_bytes, total.allocated_bytes),
                         (1024, 1024, 2048))
        self.assertEqual(first.children[-1].children[0].direct_paths, 1)

    def test_size_pages_include_all_ties_once_in_either_direction(self) -> None:
        root = Path("/data")
        inventory = tuple(
            file_record(root, f"{position}.bin", position % 3, position)
            for position in range(FILE_PAGE_SIZE * 2 + 7)
        )
        for ascending in (True, False):
            with self.subTest(ascending=ascending):
                cancel = Event()
                query = FileQuery(ascending=ascending)
                page = select_files(inventory, query, cancel)
                found = list(page.records)
                self.assertEqual(len(found), FILE_PAGE_SIZE)
                while page.next_cursor is not None:
                    page = select_files(inventory, query, cancel, page.next_cursor)
                    self.assertEqual(page.matches, len(inventory))
                    found.extend(page.records)
                order = sorted(enumerate(inventory), key=lambda row: (row[1].size, row[0]), reverse=not ascending)
                self.assertEqual(found, [record for _, record in order])

    def test_prefetched_pages_preserve_cursors_and_count_across_windows(self) -> None:
        root = Path("/data")
        inventory = tuple(
            file_record(root, f"{position}.bin", position % 3, position)
            for position in range(FILE_PAGE_SIZE * 5 + 7)
        )
        for ascending in (True, False):
            with self.subTest(ascending=ascending):
                query = FileQuery(ascending=ascending)
                cancel = Event()
                first = select_file_pages(inventory, query, cancel).pages
                second = select_file_pages(inventory, query, cancel, first[-1].next_cursor).pages
                self.assertEqual(len(first), 4)
                self.assertIsNone(second[-1].next_cursor)
                self.assertTrue(all(page.matches == len(inventory) for page in (*first, *second)))
                order = sorted(range(len(inventory)), key=lambda index: (inventory[index].size, index),
                               reverse=not ascending)
                self.assertEqual([record for page in (*first, *second) for record in page.records],
                                 [inventory[index] for index in order])

    def test_compact_record_keeps_path_components_after_replacement(self) -> None:
        root = Path("/data")
        directory = root / "Поездки"
        fingerprint = FileFingerprint(1, 2, 3, 4, 5, 1)
        filename = "Cafe\u0301.tar.gz"
        compact = FileRecord(directory=directory, name=filename, file=f"Disk/{filename}",
                             fingerprint=fingerprint, scan_root=root)
        legacy = FileRecord(directory / filename, compact.file, None, fingerprint, scan_root=root)
        self.assertEqual(compact, legacy)
        updated = replace(compact, sha256="test")
        self.assertIs(updated.directory, directory)
        self.assertEqual((updated.path, updated.suffix), (directory / filename, ".gz"))
        moved = replace(updated, path=root / ".profile")
        self.assertEqual((moved.path, moved.suffix), (root / ".profile", ""))
        for filename in ("..hidden", "example.", "example..", "....", ".hidden.zip"):
            path = root / filename
            self.assertEqual(replace(updated, path=path).suffix, path.suffix)

    def test_file_filters_combine_and_respect_exact_extension_and_directory(self) -> None:
        root = Path("/data")
        target = file_record(root, "Media/Demo.MOV", 100, 1)
        inventory = (
            target, file_record(root, "Media/demo.mov.bak", 100, 2),
            file_record(root, "Mediabox/demo.mov", 100, 3), file_record(root, "Media/demo2.mov", 99, 4),
            file_record(root, "Media/child/demo.mov", 120, 5), file_record(root, "Media/other.mov", 150, 6),
        )
        filtered = select_files(inventory, FileQuery(100, " DEMO ", ".mOv", "/MEDIA/"), Event())
        self.assertEqual(filtered.records, (inventory[4], target))
        direct = select_files(inventory, FileQuery(directory=root / "Media", root=root), Event())
        self.assertEqual(set(direct.records), {target, inventory[1], inventory[3], inventory[5]})

    def test_cancellation_during_both_analyses_discards_partial_work(self) -> None:
        root = Path("/data")
        report = report_with(*(file_record(root, f"{position}.bin", 1, position) for position in range(512)))
        for analyze in (lambda cancel: select_files(report.inventory, FileQuery(), cancel),
                        lambda cancel: analyze_folders(report, cancel)):
            cancel = Event()
            with patch.object(cancel, "is_set", side_effect=(False, False, True)):
                with self.assertRaises(ScanCancelled):
                    analyze(cancel)

    def test_partial_coverage_and_unavailable_blocks_and_capacity_are_explicit(self) -> None:
        root = Path("/data")
        report = report_with(file_record(root, "file.bin", 10, 1), scan_roots=(root,),
                             root_bindings=(ScanRoot(root, "/data", (), volume_uuid="VOL"),))
        for partial in (replace(report, found_count=2), replace(report, issues=(ScanIssue("skip", "access", "access"),))):
            with patch("core.storage_analysis.selected_apfs_capacities", side_effect=OSError):
                result = analyze_folders(partial, Event())
            self.assertTrue(result.incomplete)
            self.assertEqual(result.total.files, 1)
            self.assertEqual(result.total.unknown_blocks, 1)
            self.assertEqual(result.capacities, ())
        self.assertFalse(analyze_folders(report_with(), Event()).incomplete)

    def test_container_capacity_for_two_selected_volumes_is_counted_once(self) -> None:
        roots = Path("/data"), Path("/other")
        bindings = tuple(ScanRoot(root, str(root), (), volume_uuid=uuid)
                         for root, uuid in zip(roots, ("vol-a", "vol-b"), strict=True))
        report = report_with(scan_roots=roots, root_bindings=bindings)
        container = {
            "APFSContainerUUID": "container", "CapacityCeiling": 500, "CapacityFree": 200,
            "Volumes": [{"APFSVolumeUUID": "VOL-A"}, {"APFSVolumeUUID": "VOL-B"}],
        }
        with patch("core.scan_scope._diskutil", return_value={"Containers": [container]}):
            result = analyze_folders(report, Event())
        self.assertEqual(result.capacities, (StorageCapacity("container", 500, 200),))

    def test_json_and_markdown_keep_existing_schemas(self) -> None:
        root = Path("/data")
        record = file_record(root, "file.bin", 10, 1, blocks=2)
        for version in ("2.0", "2.1"):
            report = report_with(record, version=version)
            legacy = replace(report, inventory=(replace(record, allocated_blocks=None, scan_root=None),))
            self.assertEqual(report_data(legacy), report_data(report))
            self.assertEqual(markdown_report(legacy), markdown_report(report))
            self.assertEqual(report_data(report)["version"], version)


class NativeStorageMetadataTests(FilesystemTestCase):
    def test_sparse_file_and_overlapping_roots_with_hardlinks(self) -> None:
        sparse = self.write_file("deep/sparse.bin", b"x")
        os.truncate(sparse, 64 * 1024**2)
        alias = self.root / "duplicate.bin"
        os.link(sparse, alias)
        other = self.write_file("another/plain.bin", b"distinct")
        report = scan_folders((sparse.parent, self.root), self.cancel, mode=ScanMode.FAST)
        self.assertEqual({record.path for record in report.inventory}, {sparse, alias, other})
        with patch("core.storage_analysis.selected_apfs_capacities", return_value=()):
            total = analyze_folders(report, self.cancel).total
        self.assertEqual(total.logical_bytes, sparse.stat().st_size + other.stat().st_size)
        self.assertEqual(total.files, 2)
        scan_root, = total.children
        self.assertEqual(scan_root.path, str(self.root))
        self.assertEqual(sum(item.direct_paths for item in scan_root.children) + scan_root.direct_paths, 3)
        if not hasattr(sparse.stat(), "st_blocks"):
            self.assertEqual(total.unknown_blocks, 2)
        else:
            expected = (sparse.stat().st_blocks + other.stat().st_blocks) * 512
            self.assertEqual(total.allocated_bytes, expected)
            self.assertEqual(total.unknown_blocks, 0)
            self.assertLess(sparse.stat().st_blocks * 512, sparse.stat().st_size)
            self.assertEqual(
                {record.path: record.allocated_blocks for record in report.inventory},
                {path: path.stat().st_blocks for path in (sparse, alias, other)},
            )
