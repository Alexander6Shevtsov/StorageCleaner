import threading
from queue import Queue
from unittest.mock import patch

from core.scanner import scan_folders
from models.scan_result import ScanProgress, ScanResult
from services.report_service import markdown_report
from tests.support import FilesystemTestCase
from ui.scan_worker import (
    ExportCompleted,
    ScanCompleted,
    ScanStopped,
    TaskFailed,
    WorkerEvent,
    run_export,
    run_scan,
)


class ScanWorkerTests(FilesystemTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.events: Queue[WorkerEvent] = Queue()
        self.updates: Queue[ScanProgress] = Queue(maxsize=1)

    def test_background_scan_reports_via_queue(self) -> None:
        self.write_file("data.bin")
        worker = threading.Thread(
            target=run_scan,
            args=((self.root,), self.cancel, self.events, self.updates),
        )
        worker.start()
        self.addCleanup(worker.join, 5)
        event = self.events.get(timeout=5)
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(event, ScanCompleted)
        if isinstance(event, ScanCompleted):
            self.assertEqual(event.report.file_count, 1)
            self.assertIn("data.bin", event.preview)

    def test_progress_queue_remains_bounded(self) -> None:
        for index in range(25):
            self.write_file(f"{index:04d}.bin")
        run_scan((self.root,), self.cancel, self.events, self.updates)
        self.assertIsInstance(self.events.get_nowait(), ScanCompleted)
        self.assertEqual(self.updates.qsize(), 1)
        self.assertEqual(self.updates.get_nowait().current, 25)

    def test_cancelled_worker_returns_no_report(self) -> None:
        self.cancel.set()
        run_scan((self.root,), self.cancel, self.events, self.updates)
        self.assertIsInstance(self.events.get_nowait(), ScanStopped)
        self.assertTrue(self.events.empty())

    def test_unexpected_error_is_reported_at_worker_boundary(self) -> None:
        with patch(
            "ui.scan_worker.scan_folders", side_effect=TypeError("broken")
        ):
            run_scan((self.root,), self.cancel, self.events, self.updates)
        event = self.events.get_nowait()
        self.assertIsInstance(event, TaskFailed)
        if isinstance(event, TaskFailed):
            self.assertIn("TypeError", event.error)

    def test_cancel_after_rendering_discards_report(self) -> None:
        def cancelled_preview(
            report: ScanResult, limit: int, cancel: threading.Event
        ) -> tuple[str, bool]:
            preview = markdown_report(report)
            cancel.set()
            return preview[:limit], len(preview) > limit

        with patch(
            "ui.scan_worker.markdown_preview", side_effect=cancelled_preview
        ):
            run_scan((self.root,), self.cancel, self.events, self.updates)
        self.assertIsInstance(self.events.get_nowait(), ScanStopped)

    def test_export_worker_reports_success(self) -> None:
        report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.json"
        run_export(report, destination, self.events)
        self.assertEqual(
            self.events.get_nowait(), ExportCompleted(destination)
        )
        self.assertTrue(destination.is_file())

    def test_export_worker_reports_existing_file(self) -> None:
        destination = self.write_file("report.md", b"original")
        report = scan_folders([self.root], self.cancel)
        run_export(report, destination, self.events)
        event = self.events.get_nowait()
        self.assertIsInstance(event, TaskFailed)
        if isinstance(event, TaskFailed):
            self.assertTrue(event.file_exists)
        self.assertEqual(destination.read_bytes(), b"original")

    def test_export_worker_reports_write_failure(self) -> None:
        report = scan_folders([self.root], self.cancel)
        with patch(
            "ui.scan_worker.export_report",
            side_effect=OSError("Диск недоступен"),
        ):
            run_export(report, self.root / "report.json", self.events)
        event = self.events.get_nowait()
        self.assertIsInstance(event, TaskFailed)
        if isinstance(event, TaskFailed):
            self.assertIn("Диск недоступен", event.error)
