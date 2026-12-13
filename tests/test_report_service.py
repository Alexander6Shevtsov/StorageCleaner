import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from core.errors import ScanCancelled
from core.scanner import scan_folders
from models.scan_result import ScanIssue
from services.report_service import (
    export_report,
    format_bytes,
    markdown_report,
    report_data,
)
from tests.support import FilesystemTestCase


class ReportServiceTests(FilesystemTestCase):
    def test_json_export_round_trip(self) -> None:
        self.write_file("first.bin")
        self.write_file("second.bin")
        self.write_zip("data.zip", [("данные", b"value")])
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.json"
        export_report(report, destination)
        exported = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(exported, report_data(report))
        self.assertEqual(exported["file_count"], 3)
        self.assertEqual(exported["possible_local_bytes"], 7)
        self.assertEqual(exported["version"], "2.0")
        self.assertNotIn(
            str(self.root), destination.read_text(encoding="utf-8")
        )
        archive_record = next(
            record for record in exported["inventory"] if "zip" in record
        )
        self.assertEqual(archive_record["zip"]["entries"][0][0], "данные")

    def test_markdown_export(self) -> None:
        self.write_file("данные.bin")
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.md"
        export_report(report, destination)
        content = destination.read_text(encoding="utf-8")
        self.assertEqual(content, markdown_report(report))
        self.assertIn("данные.bin", content)
        self.assertIn("не гарантирует безопасность удаления", content)

    def test_existing_destination_is_never_overwritten(self) -> None:
        destination = self.write_file("report.json", b"original")
        report = scan_folders([self.root], self.cancel)
        with self.assertRaises(FileExistsError):
            export_report(report, destination)
        self.assertEqual(destination.read_bytes(), b"original")

    def test_symbolic_destination_is_not_followed(self) -> None:
        source = self.write_file("source.bin")
        destination = self.root / "report.md"
        destination.symlink_to(source)
        report = scan_folders([self.root], self.cancel)
        with self.assertRaises(FileExistsError):
            export_report(report, destination)
        self.assertEqual(source.read_bytes(), b"example")

    def test_unsupported_extension_creates_nothing(self) -> None:
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.txt"
        with self.assertRaises(ValueError):
            export_report(report, destination)
        self.assertFalse(destination.exists())

    def test_uppercase_extension(self) -> None:
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.JSON"
        export_report(report, destination)
        self.assertEqual(json.loads(destination.read_text())["file_count"], 0)

    def test_export_permission_error_is_propagated(self) -> None:
        report = scan_folders([self.root], self.cancel)
        with patch.object(
            Path, "open", side_effect=PermissionError("Нет доступа")
        ):
            with self.assertRaises(PermissionError):
                export_report(report, self.root / "report.json")

    def test_failed_json_write_leaves_no_partial_report(self) -> None:
        destination = self.root / "report.json"
        report = scan_folders([self.root], self.cancel)

        def disconnected_encoder(*args, **kwargs):
            yield "{"
            raise OSError("Искусственное прерывание записи")

        before = set(self.root.iterdir())
        with patch.object(json.JSONEncoder, "iterencode", disconnected_encoder):
            with self.assertRaisesRegex(OSError, "прерывание записи"):
                export_report(report, destination)
        self.assertEqual(set(self.root.iterdir()), before)
        export_report(report, destination)
        self.assertEqual(json.loads(destination.read_text()), report_data(report))

    def test_export_does_not_create_parent_directories(self) -> None:
        report = scan_folders([self.root], self.cancel)
        with self.assertRaises(FileNotFoundError):
            export_report(report, self.root / "missing/report.json")
        self.assertFalse((self.root / "missing").exists())

    def test_markdown_escapes_paths_and_error_messages(self) -> None:
        self.write_file("[linked](example).bin")
        report = scan_folders([self.root], self.cancel)
        report = replace(
            report, issues=(ScanIssue("<script>", "\n# heading"),)
        )
        content = markdown_report(report)
        self.assertIn(r"\[linked\]\(example\).bin", content)
        self.assertIn("&lt;script&gt;", content)
        self.assertNotIn("<script>", content)
        self.assertNotIn("\n# heading", content)

    def test_no_export_is_created_by_scan_or_rendering(self) -> None:
        self.write_file("first.bin")
        before = set(self.root.iterdir())
        report = scan_folders([self.root], self.cancel)
        markdown_report(report)
        report_data(report)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_exports_preserve_undecodable_posix_names(self) -> None:
        report = scan_folders([self.root], self.cancel)
        name = "entry-\udcff"
        report = replace(report, issues=(ScanIssue(name, "unreadable"),))
        json_path = self.root / "report.json"
        markdown_path = self.root / "report.md"
        export_report(report, json_path)
        export_report(report, markdown_path)
        self.assertEqual(json.loads(json_path.read_text())["issues"][0]["file"], name)
        self.assertIn(r"entry-\\udcff", markdown_path.read_text(encoding="utf-8"))

    def test_cancelled_rendering(self) -> None:
        report = scan_folders([self.root], self.cancel)
        self.cancel.set()
        with self.assertRaises(ScanCancelled):
            markdown_report(report, self.cancel)

    def test_byte_formatting_is_numeric(self) -> None:
        self.assertEqual(format_bytes(1_048_576), "1.00 MiB (1,048,576 bytes)")
        self.assertEqual(format_bytes(0), "0.00 MiB (0 bytes)")
