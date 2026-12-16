import json
import os
import stat
from dataclasses import replace
from unittest.mock import patch

from core.errors import ScanCancelled
from core.scanner import scan_folders
from models.scan_result import ScanIssue, ScanMode
from services import report_service
from services.report_service import (
    export_report,
    format_bytes,
    markdown_preview,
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

    def test_export_uses_owner_only_posix_permissions_with_permissive_umask(self) -> None:
        self.write_file("private.bin")
        report = scan_folders([self.root], self.cancel)
        previous_mask = os.umask(0)
        try:
            for extension in (".json", ".md"):
                with self.subTest(extension=extension):
                    destination = self.root / f"private{extension}"
                    export_report(report, destination)
                    self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        finally:
            os.umask(previous_mask)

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
            report_service, "open", create=True, side_effect=PermissionError("Нет доступа")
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

    def test_fast_report_distinguishes_unhashed_files_and_disabled_zip(self) -> None:
        self.write_file("one.bin", b"one")
        self.write_file("two.zip", b"broken")
        self.write_file("three.bin", b"three")
        report = scan_folders([self.root], self.cancel, mode=ScanMode.FAST)
        data = report_data(report)
        self.assertEqual(data["mode"], "fast")
        self.assertEqual(data["version"], "2.1")
        self.assertFalse(data["zip_analyzed"])
        self.assertEqual([entry["sha256"] for entry in data["inventory"]], [None, None, None])
        self.assertIn("SHA-256 не вычислялся", markdown_report(report))
        destination = self.root / "fast.json"
        with patch("services.report_service.report_data", side_effect=AssertionError):
            export_report(report, destination)
        self.assertEqual(json.loads(destination.read_text()), data)

    def test_bounded_preview_matches_full_prefix_and_skips_late_entries(self) -> None:
        self.write_file("start.bin")
        report = scan_folders([self.root], self.cancel)
        report = replace(report, issues=(
            ScanIssue("first", "x" * 2048), ScanIssue("late", "leave for export"),
        ))
        full = markdown_report(report)
        with patch.object(report_service, "_escape_markdown", wraps=report_service._escape_markdown) as escape:
            limit = full.index("first") + 12
            preview, truncated = markdown_preview(report, limit, self.cancel)
        self.assertEqual(preview, full[:limit])
        self.assertTrue(truncated)
        self.assertFalse(any(call.args == ("late",) for call in escape.call_args_list))
