from pathlib import Path
from tkinter import TclError
from unittest.mock import MagicMock, patch

from app_version import __version__
from core.scanner import scan_folders
from models.scan_result import ScanProgress
from tests.support import FilesystemTestCase
from ui.main_window import StorageCleanerApp
from ui.scan_worker import ScanCompleted, ScanStopped


class MainWindowTests(FilesystemTestCase):
    def setUp(self) -> None:
        super().setUp()
        for target in (
            "ui.main_window.ttk.Frame",
            "ui.main_window.ttk.Label",
            "ui.main_window.ttk.Button",
            "ui.main_window.ttk.Progressbar",
            "ui.main_window.ttk.Scrollbar",
            "ui.main_window.tkinter.Listbox",
            "ui.main_window.tkinter.StringVar",
            "ui.main_window.tkinter.Text",
        ):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = MagicMock()
        self.window.after.return_value = "scheduled-callback"
        self.icon_path = Path("/example/assets/app_icon.png")
        self.icon_lookup = self.enterContext(
            patch("ui.main_window.app_icon_path", return_value=self.icon_path)
        )
        self.photo_image = self.enterContext(patch("ui.main_window.tkinter.PhotoImage"))
        self.application = StorageCleanerApp(self.window)

    def test_icon_is_applied_as_default(self) -> None:
        self.photo_image.assert_called_once_with(master=self.window, file=str(self.icon_path))
        self.window.iconphoto.assert_called_once_with(True, self.photo_image.return_value)

    def test_window_opens_without_icon(self) -> None:
        self.icon_lookup.return_value = None
        window = MagicMock()
        StorageCleanerApp(window)
        window.iconphoto.assert_not_called()
        window.title.assert_called_once()

    def test_window_opens_when_tk_cannot_decode_icon(self) -> None:
        self.photo_image.side_effect = TclError("invalid image")
        window = MagicMock()
        StorageCleanerApp(window)
        window.iconphoto.assert_not_called()
        window.title.assert_called_once()

    def test_title_shows_app_version(self) -> None:
        self.window.title.assert_called_once_with(f"StorageCleaner {__version__}")

    def test_background_scan_receives_snapshot_of_roots(self) -> None:
        self.application.roots = [self.root]
        self.application.updates.put(ScanProgress(100, 100, "stale"))
        with patch("ui.main_window.threading.Thread") as constructor:
            self.application.start_scan()
        constructor.return_value.start.assert_called_once()
        self.assertEqual(constructor.call_args.kwargs["args"][0], (self.root,))
        self.assertTrue(self.application.updates.empty())
        self.assertTrue(self.application.running)

    def test_remove_without_selection_preserves_completed_report(self) -> None:
        self.application.roots = [self.root]
        self.application.remove_button = MagicMock()
        self.application.export_button = MagicMock()
        self.application.folder_list.curselection.return_value = ()
        report = scan_folders([self.root], self.cancel)
        self.application.handle_event(ScanCompleted(report, "preview"))
        self.application.remove_button.config.assert_called_with(state="disabled")
        self.application.remove_folder()
        self.assertIs(self.application.report, report)
        self.assertEqual(self.application.roots, [self.root])
        self.application.export_button.config.assert_called_with(state="normal")

    def test_cancel_stays_disabled_when_controls_refresh(self) -> None:
        self.application.running = True
        self.application.cancel_button = MagicMock()
        self.application.cancel_scan()
        self.application.refresh_controls()
        self.application.cancel_button.config.assert_called_with(state="disabled")

    def test_scan_start_failure_restores_controls(self) -> None:
        self.application.roots = [self.root]
        with patch("ui.main_window.threading.Thread") as constructor:
            constructor.return_value.start.side_effect = RuntimeError(
                "no threads"
            )
            with patch("ui.main_window.messagebox.showerror") as showerror:
                self.application.start_scan()
        self.assertFalse(self.application.running)
        showerror.assert_called_once()

    def test_late_completion_is_discarded_after_cancellation(self) -> None:
        report = scan_folders([self.root], self.cancel)
        self.application.cancel_scan()
        self.application.handle_event(ScanCompleted(report, "preview"))
        self.assertIsNone(self.application.report)
        self.assertFalse(self.application.running)

    def test_cancelled_scan_has_no_exportable_result(self) -> None:
        self.application.running = True
        self.application.handle_event(ScanStopped())
        self.assertIsNone(self.application.report)
        self.assertFalse(self.application.running)

    def test_large_preview_is_inserted_in_chunks(self) -> None:
        self.application.show_output("x" * 100_000)
        inserted = self.application.output.insert.call_args.args[1]
        self.assertEqual(len(inserted), 32_768)
        self.assertIsNotNone(self.application.render_identifier)

    def test_close_cancels_callbacks_and_worker_without_joining(self) -> None:
        self.application.render_identifier = "render-callback"
        worker = MagicMock()
        self.application.worker = worker
        self.application.close_window()
        self.assertTrue(self.application.cancel.is_set())
        self.assertTrue(self.application.closed)
        worker.join.assert_not_called()
        self.window.destroy.assert_called_once()
        self.assertEqual(self.window.after_cancel.call_count, 2)

    def test_closed_window_does_not_poll_or_render(self) -> None:
        self.application.close_window()
        self.window.after.reset_mock()
        self.application.poll_events()
        self.window.after.assert_not_called()

    def test_export_requires_explicit_file_selection(self) -> None:
        self.application.report = scan_folders([self.root], self.cancel)
        destination = self.root / "report.json"
        with patch(
            "ui.main_window.filedialog.asksaveasfilename",
            return_value=str(destination),
        ):
            with patch("ui.main_window.threading.Thread") as constructor:
                self.application.export_report()
        self.assertTrue(self.application.exporting)
        self.assertFalse(constructor.call_args.kwargs["daemon"])
        self.assertEqual(constructor.call_args.kwargs["args"][1], destination)
        constructor.return_value.start.assert_called_once()

    def test_cancelled_file_dialog_does_not_start_export(self) -> None:
        self.application.report = scan_folders([self.root], self.cancel)
        with patch(
            "ui.main_window.filedialog.asksaveasfilename", return_value=""
        ):
            with patch("ui.main_window.threading.Thread") as constructor:
                self.application.export_report()
        self.assertFalse(self.application.exporting)
        constructor.assert_not_called()
