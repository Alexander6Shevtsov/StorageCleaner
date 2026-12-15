import hashlib
import json
import os
import sys
import traceback
import unittest
import zipfile
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import TracebackType
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import (
        QCoreApplication,
        QDeadlineTimer,
        QEvent,
        QEventLoop,
        QMessageLogContext,
        QMimeData,
        QPoint,
        QPointF,
        QSettings,
        QSize,
        QThread,
        QTimer,
        QUrl,
        Qt,
        QtMsgType,
        qInstallMessageHandler,
        qVersion,
    )
    from PySide6.QtGui import QDropEvent, QFontDatabase, QFontMetricsF
    from PySide6.QtTest import QAbstractItemModelTester, QSignalSpy, QTest
    from PySide6.QtWidgets import (
        QComboBox, QDialog, QDialogButtonBox, QLabel, QLineEdit, QMenu, QPlainTextEdit,
        QStyleOptionViewItem,
    )
except ModuleNotFoundError as failure:
    if failure.name == "PySide6":
        raise unittest.SkipTest("Qt-тесты требуют requirements-qt.txt") from failure
    raise

from app_version import __version__
from core import macos_files, scanner
from core.cleanup_safety import STAGING_PREFIX
from core.errors import ScanCancelled
from core.scan_scope import Volume, VolumeKind
from core.scanner import ProgressCallback, scan_folders
from models.cleanup import CleanupStatus
from models.recovery import CleanupPhase, RecoveryState
from models.scan_result import DirectoryIdentity, ScanIssue, ScanMode, ScanProgress, ScanResult, ScanScope
from qt_ui.application import create_application
from qt_ui.main_window import MainWindow
from qt_ui.archive_view import ArchiveDialog, ArchiveRows
from qt_ui.presentation import (
    PREVIEW_LIMIT, PreparedReport, RowGroup, TableRow, local_number, prepare_report,
    savings_share,
)
from qt_ui.recovery_view import RecoveryDialog
from qt_ui.table_models import SORT_ROLE, ResultFilterModel
from qt_ui.tasks import ProgressSink, TaskProgress, TaskThread
from qt_ui.theme import DARK, LIGHT, fixed_font
from qt_ui.widgets import MatchDelegate, fit_chart_font
from services.cleanup_journal import CleanupJournal
from services.cleanup_plan import CleanupSelection
from tests.support import FilesystemTestCase, synthetic_mount
from tools.generate_test_data import DatasetManifest, Profile, generate_dataset


class QtInterfaceTests(FilesystemTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.application = create_application(["StorageCleaner tests"])
        cls.application.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        super().setUp()
        self.qt_failures: list[str] = []
        self.original_hook = sys.excepthook

        def capture_exception(
            kind: type[BaseException], error: BaseException,
            stack: TracebackType | None,
        ) -> None:
            self.qt_failures.append("".join(traceback.format_exception(
                kind, error, stack,
            )))

        sys.excepthook = capture_exception
        self.addCleanup(self.restore_hook)
        self.window = MainWindow(self.application)
        self.window.theme.motion_enabled = False
        self.model = self.window.view_model
        self.assertEqual(self.model.scan_mode, ScanMode.FAST)
        self.assertFalse(self.model.analyze_zip)
        self.addCleanup(self.close_window)
        self.window.show()
        self.application.processEvents()

    def restore_hook(self) -> None:
        sys.excepthook = self.original_hook
        self.assertEqual(self.qt_failures, [])

    def close_window(self) -> None:
        self.window.close()
        self.wait_idle()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def wait_idle(self) -> None:
        loop = QEventLoop()
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        self.model.busy_changed.connect(loop.quit)
        try:
            timeout.start(5000)
            if self.model.busy:
                loop.exec()
        finally:
            timeout.stop()
            self.model.busy_changed.disconnect(loop.quit)
        self.assertFalse(self.model.busy, "Qt worker did not finish")
        self.application.processEvents()

    def wait_started(self, started: Event) -> None:
        deadline = QDeadlineTimer(3000)
        loop = QEventLoop()
        timer = QTimer()

        def observe() -> None:
            if started.is_set() or deadline.hasExpired():
                loop.quit()

        timer.timeout.connect(observe)
        timer.start(5)
        if not started.is_set():
            loop.exec()
        timer.stop()
        self.assertTrue(started.is_set())

    def test_settings_displays_full_license_documents(self) -> None:
        dialog_destroyed = []

        def verify_dialog(dialog) -> None:
            dialog.destroyed.connect(lambda: dialog_destroyed.append(True))
            chooser = dialog.findChild(QComboBox)
            viewer = dialog.findChild(QPlainTextEdit)
            self.assertTrue(viewer.isReadOnly())
            self.assertEqual(chooser.currentText(), "THIRD_PARTY_NOTICES.md")
            self.assertIn("Shiboken", viewer.toPlainText())

            for name, heading in (
                ("LICENSE", "MIT License"),
                ("LGPL-3.0.txt", "GNU LESSER GENERAL PUBLIC LICENSE"),
                ("GPL-3.0.txt", "GNU GENERAL PUBLIC LICENSE"),
            ):
                index = chooser.findText(name)
                self.assertGreaterEqual(index, 0)
                chooser.setCurrentIndex(index)
                self.assertIn(heading, viewer.toPlainText())
                self.assertGreater(len(viewer.toPlainText()), 1000)

        with patch("qt_ui.pages.QDialog.exec", new=verify_dialog):
            self.window.settings.show_licenses()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(dialog_destroyed, [True])

    def scan_dataset(self) -> tuple[PreparedReport, DatasetManifest]:
        self.window.scan.mode_selector.setCurrentIndex(
            self.window.scan.mode_selector.findData(ScanMode.FULL.value)
        )
        self.window.scan.zip_checkbox.setChecked(True)
        destination = self.root / "dataset"
        manifest = generate_dataset(destination, Profile("qt-unit", 128, 0, 100_000))
        self.model.add_roots((destination / "data",))
        self.model.start_scan()
        self.wait_idle()
        snapshot = self.model.snapshot
        self.assertIsNotNone(snapshot, self.window.notice_label.text())
        if snapshot is None:
            self.fail("No completed Qt report")
        return snapshot, manifest

    def slow_scan(
        self, roots: Iterable[Path], cancel: Event,
        notify: ProgressCallback | None = None,
        *, mode: ScanMode, analyze_zip: bool, scope: ScanScope, detailed_progress: bool,
    ) -> ScanResult:
        self.assertEqual(tuple(roots), self.model.roots)
        self.assertEqual(scope, ScanScope.FOLDERS)
        self.assertTrue(detailed_progress)
        if notify is not None:
            notify(ScanProgress(1, 1, "Folder/controlled.bin"))
        if not cancel.wait(2):
            raise RuntimeError("Controlled scan was not cancelled")
        raise ScanCancelled()

    def test_app_icon_is_loaded_and_applied_to_window(self) -> None:
        application_icon = self.application.windowIcon()
        self.assertIn(QSize(1024, 1024), application_icon.availableSizes())
        self.assertEqual(self.window.windowIcon().cacheKey(), application_icon.cacheKey())

    def test_missing_app_icon_keeps_application_usable(self) -> None:
        with patch("qt_ui.application.app_icon_path", return_value=None):
            self.assertIs(create_application(), self.application)

    def test_app_version_in_metadata_title_and_settings(self) -> None:
        self.assertEqual(self.application.applicationVersion(), __version__)
        self.assertEqual(self.window.windowTitle(), f"StorageCleaner {__version__}")
        self.window.navigation_actions[-1].trigger()
        settings_text = "\n".join(
            label.text()
            for label in self.window.settings.findChildren(QLabel)
            if label.isVisible()
        )
        self.assertIn(f"Версия приложения: {__version__}\n", settings_text)
        self.assertIn(f"Интерфейс Qt Widgets · Qt {qVersion()}\n", settings_text)

    def test_application_starts_with_honest_empty_states(self) -> None:
        self.assertTrue(self.window.isVisible())
        self.assertIsNone(self.model.snapshot)
        self.assertEqual(self.window.stack.count(), 6)
        self.assertEqual(self.window.overview.cards[0].value.text(), "—")
        self.assertEqual(self.window.overview.chart.categories, ())
        self.assertFalse(self.window.reports.json_button.isEnabled())
        self.assertFalse(self.window.scan.start_button.isEnabled())

    def test_navigation_and_keyboard_selection(self) -> None:
        for position, title in enumerate((
            "Обзор", "Сканирование", "Дубликаты", "ZIP-архивы", "Отчёты", "Настройки",
        )):
            self.window.navigation_actions[position].trigger()
            self.assertEqual(self.window.stack.currentIndex(), position)
            self.assertEqual(self.window.heading.text(), title)
        self.window.navigate(0)
        QTest.keyClick(self.window.sidebar.items, Qt.Key.Key_Down)
        self.assertEqual(self.window.stack.currentIndex(), 1)

    def test_light_dark_and_system_theme(self) -> None:
        picker = self.window.settings.theme_picker
        picker.select_theme(1)
        self.assertEqual(self.window.theme.colors, LIGHT)
        picker.select_theme(2)
        self.assertEqual(self.window.theme.colors, DARK)
        picker.select_theme(0)
        self.window.theme.system_changed(Qt.ColorScheme.Dark)
        self.assertEqual(self.window.theme.colors, DARK)
        self.window.theme.system_changed(Qt.ColorScheme.Light)
        self.assertEqual(self.window.theme.colors, LIGHT)
        with self.assertRaises(ValueError):
            self.window.theme.set_mode("invalid")

    def test_motion_can_be_disabled(self) -> None:
        self.window.settings.motion.setChecked(False)
        self.window.navigate(4)
        self.assertFalse(self.window.theme.motion_enabled)
        self.assertEqual(self.window.stack.fade.opacity(), 1.0)

    def test_compact_overview_cards_do_not_overlap(self) -> None:
        self.scan_dataset()
        self.window.settings.theme_picker.select_theme(2)
        self.window.resize(980, 680)
        self.application.processEvents()
        cards = self.window.overview.cards
        for position, first in enumerate(cards):
            for second in cards[position + 1:]:
                self.assertFalse(
                    first.geometry().intersects(second.geometry()),
                    f"Overlapping cards: {first.title} / {second.title}",
                )

    def test_multiple_roots_and_removal_only_change_the_list(self) -> None:
        source = self.write_file("first/file.bin", b"keep")
        second = self.root / "second"
        second.mkdir()
        self.model.add_roots((source.parent, second, source.parent))
        self.assertEqual(len(self.model.roots), 2)
        self.window.scan.folders.setCurrentIndex(
            self.window.scan.folder_model.index(0, 0)
        )
        self.window.scan.remove_button.click()
        self.assertEqual(self.model.roots, (second,))
        self.assertEqual(source.read_bytes(), b"keep")
        payload = QMimeData()
        payload.setUrls([QUrl.fromLocalFile(str(source.parent))])
        for action, accepted in (
            (Qt.DropAction.MoveAction, False), (Qt.DropAction.CopyAction, True),
        ):
            event = QDropEvent(
                QPointF(10, 10), action, payload,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
            )
            self.window.scan.folders.dropEvent(event)
            self.assertEqual(event.isAccepted(), accepted)
        self.assertEqual(self.model.roots, (second, source.parent))
        self.assertEqual(source.read_bytes(), b"keep")

    def test_folder_dialog_and_cancel(self) -> None:
        with patch(
            "qt_ui.main_window.QFileDialog.getExistingDirectory", return_value="",
        ):
            self.window.choose_folder()
        self.assertEqual(self.model.roots, ())
        with patch(
            "qt_ui.main_window.QFileDialog.getExistingDirectory",
            return_value=str(self.root),
        ):
            self.window.choose_folder()
        self.assertEqual(self.model.roots, (self.root,))

    def test_scan_updates_statistics_from_actual_manifest(self) -> None:
        snapshot, manifest = self.scan_dataset()
        self.assertEqual(snapshot.stats.files, manifest["expected"]["file_count"])
        self.assertEqual(
            snapshot.stats.logical_bytes, manifest["expected"]["total_bytes"],
        )
        self.assertEqual(
            snapshot.stats.savings, manifest["expected"]["possible_local_bytes"],
        )
        self.assertEqual(snapshot.stats.duplicate_groups, 4)
        self.assertEqual(snapshot.stats.zip_groups, 2)
        self.assertEqual(snapshot.stats.issues, 2)
        self.assertEqual(
            sum(count for _, count in snapshot.stats.categories), snapshot.stats.files,
        )
        self.assertEqual(
            self.window.overview.cards[0].value.text(), str(snapshot.stats.files),
        )
        self.assertTrue(self.window.reports.json_button.isEnabled())
        self.assertIn("Завершено", self.window.overview.last_scan.text())

    def test_empty_directory_is_a_real_zero_result(self) -> None:
        self.model.add_roots((self.root,))
        self.model.start_scan()
        self.wait_idle()
        self.assertEqual(self.window.overview.cards[0].value.text(), "0")
        self.assertTrue(self.window.reports.json_button.isEnabled())

    def test_busy_controls_and_indeterminate_progress(self) -> None:
        self.model.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.assertTrue(self.model.busy)
            self.assertEqual(self.window.scan.progress.maximum(), 0)
            self.assertFalse(self.window.scan.add_button.isEnabled())
            self.assertFalse(self.window.scan.start_button.isEnabled())
            self.window.cancel_scan()
            self.wait_idle()
        self.assertIsNone(self.model.snapshot)
        self.assertFalse(self.window.reports.json_button.isEnabled())
        self.assertIn("отменено", self.window.notice_label.text())

    def test_late_cancel_discards_successful_worker_value(self) -> None:
        self.write_file("file.bin", b"data")
        prepared = prepare_report(scan_folders([self.root], self.cancel), self.cancel)
        started = Event()
        release = Event()
        self.addCleanup(release.set)

        def operation(cancel: Event, publish: ProgressSink) -> PreparedReport:
            self.assertFalse(cancel.is_set())
            publish(TaskProgress("Controlled preparation"))
            started.set()
            release.wait(2)
            return prepared

        self.model.begin_task(operation, "scan")
        self.wait_started(started)
        self.model.cancel_scan()
        release.set()
        self.wait_idle()
        self.assertIsNone(self.model.snapshot)
        self.assertFalse(self.window.reports.json_button.isEnabled())

    def test_previous_completed_result_survives_cancel(self) -> None:
        snapshot, _ = self.scan_dataset()
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.model.cancel_scan()
            self.wait_idle()
        self.assertIs(self.model.snapshot, snapshot)
        self.assertIn("предыдущий", self.window.notice_label.text())
        self.assertTrue(self.window.reports.json_button.isEnabled())

    def test_worker_failure_is_visible_and_leaves_no_partial_report(self) -> None:
        self.model.add_roots((self.root,))
        with patch(
            "qt_ui.view_model.scan_folders", side_effect=PermissionError("denied"),
        ):
            self.model.start_scan()
            self.wait_idle()
        self.assertIn("PermissionError", self.window.notice_label.text())
        self.assertIn("Полный доступ к диску", self.window.notice_label.text())
        self.assertTrue(self.window.notice_label.property("error"))
        self.assertIsNone(self.model.snapshot)

    def test_progress_mailbox_retains_only_the_latest_update(self) -> None:
        worker = TaskThread(self.unused_operation, self.window)
        for position in range(10_000):
            worker.publish(TaskProgress("scan", position, 10_000))
        self.assertEqual(worker.take_progress(), TaskProgress("scan", 9999, 10_000))
        self.assertIsNone(worker.take_progress())
        worker.deleteLater()

    def unused_operation(self, cancel: Event, publish: ProgressSink) -> Path:
        self.assertFalse(cancel.is_set())
        publish(TaskProgress("unused"))
        return self.root

    def test_result_delivery_runs_on_the_gui_thread(self) -> None:
        deliveries: list[bool] = []

        def receive() -> None:
            deliveries.append(QThread.currentThread() == self.application.thread())

        self.model.report_ready.connect(receive)
        self.scan_dataset()
        self.assertEqual(deliveries, [True])

    def test_close_cancels_scan_and_defers_window_destruction(self) -> None:
        self.model.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.assertFalse(self.window.close())
            self.assertTrue(self.model.closing)
            self.wait_idle()
        self.assertFalse(self.window.isVisible())

    def test_closed_window_rejects_late_scan_requests(self) -> None:
        self.model.add_roots((self.root,))
        self.assertTrue(self.window.close())
        with patch("qt_ui.view_model.scan_folders") as scanner:
            self.model.start_scan()
        scanner.assert_not_called()
        self.assertTrue(self.model.closing)
        self.assertFalse(self.model.busy)

    def test_application_quit_uses_the_same_safe_close_path(self) -> None:
        self.model.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            QCoreApplication.sendEvent(self.application, QEvent(QEvent.Type.Quit))
            self.assertTrue(self.model.closing)
            self.wait_idle()
        self.assertFalse(self.window.isVisible())

    def test_close_during_export_waits_for_the_existing_operation(self) -> None:
        snapshot, _ = self.scan_dataset()
        started = Event()
        release = Event()
        self.addCleanup(release.set)
        destination = self.root / "closing.json"

        def exporting(report: ScanResult, path: Path) -> None:
            self.assertIs(report, snapshot.report)
            self.assertEqual(path, destination)
            started.set()
            release.wait(2)
            with path.open("x") as stream:
                stream.write("completed")

        with patch("qt_ui.view_model.export_report", side_effect=exporting):
            self.model.start_export(destination)
            self.wait_started(started)
            self.assertFalse(self.window.close())
            worker = self.model.worker
            self.assertIsNotNone(worker)
            if worker is not None:
                self.assertFalse(worker.cancel.is_set())
            release.set()
            self.wait_idle()
        self.assertEqual(destination.read_text(), "completed")
        self.assertFalse(self.window.isVisible())

    def test_json_export_via_save_dialog_preserves_the_schema(self) -> None:
        snapshot, _ = self.scan_dataset()
        destination = self.root / "result.json"
        with patch(
            "qt_ui.main_window.QFileDialog.getSaveFileName",
            return_value=(str(destination), "JSON (*.json)"),
        ):
            self.window.export_json()
            self.wait_idle()
        exported = json.loads(destination.read_text())
        self.assertEqual(exported["version"], "2.0")
        self.assertEqual(exported["file_count"], snapshot.stats.files)
        self.assertEqual(exported["possible_local_bytes"], snapshot.stats.savings)

    def test_markdown_export_adds_only_a_missing_extension(self) -> None:
        self.scan_dataset()
        destination = self.root / "result"
        with patch(
            "qt_ui.main_window.QFileDialog.getSaveFileName",
            return_value=(str(destination), "Markdown (*.md)"),
        ):
            self.window.export_markdown()
            self.wait_idle()
        self.assertTrue(
            destination.with_suffix(".md").read_text().startswith("# StorageCleaner")
        )

    def test_existing_reports_are_not_overwritten(self) -> None:
        self.scan_dataset()
        for suffix in ("json", "md"):
            destination = self.write_file(f"existing.{suffix}", b"keep")
            before = destination.stat()
            self.model.start_export(destination)
            self.wait_idle()
            self.assertEqual(destination.read_bytes(), b"keep")
            self.assertEqual(destination.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertIn("уже существует", self.window.notice_label.text())

    def test_cancelled_save_dialog_does_not_start_an_export(self) -> None:
        self.scan_dataset()
        with patch(
            "qt_ui.main_window.QFileDialog.getSaveFileName", return_value=("", ""),
        ):
            with patch("qt_ui.view_model.export_report") as exporter:
                self.window.export_json()
        exporter.assert_not_called()
        self.assertFalse(self.model.busy)

    def test_wrong_extension_is_rejected_without_writing(self) -> None:
        self.scan_dataset()
        destination = self.root / "wrong.txt"
        with patch(
            "qt_ui.main_window.QFileDialog.getSaveFileName",
            return_value=(str(destination), ""),
        ):
            self.window.export_json()
        self.assertFalse(destination.exists())
        self.assertFalse(self.model.busy)
        self.assertIn("расширением .json", self.window.notice_label.text())

    def test_export_failure_is_reported_without_losing_the_scan(self) -> None:
        snapshot, _ = self.scan_dataset()
        with patch("qt_ui.view_model.export_report", side_effect=OSError("disk error")):
            self.model.start_export(self.root / "failure.json")
            self.wait_idle()
        self.assertIs(self.model.snapshot, snapshot)
        self.assertIn("disk error", self.window.notice_label.text())

    def test_tree_model_has_valid_parents_and_read_only_rows(self) -> None:
        self.scan_dataset()
        model = self.window.duplicates.table.model
        self.assertIs(model.parent(), self.window.duplicates.table)
        self.assertEqual(model.rowCount(), 4)
        group_index = model.index(0, 0)
        child_index = model.index(0, 0, group_index)
        self.assertEqual(model.parent(child_index), group_index)
        self.assertEqual(model.rowCount(child_index), 0)
        self.assertFalse(model.parent(group_index).isValid())
        self.assertFalse(model.flags(child_index) & Qt.ItemFlag.ItemIsEditable)
        self.assertFalse(model.index(500, 0).isValid())

    def test_qt_model_tester_accepts_the_tree(self) -> None:
        self.scan_dataset()
        messages: list[tuple[QtMsgType, str, str]] = []

        def record_message(
            level: QtMsgType, context: QMessageLogContext, message: str,
        ) -> None:
            messages.append((level, context.category, message))

        previous = qInstallMessageHandler(record_message)
        try:
            tester = QAbstractItemModelTester(
                self.window.duplicates.table.model,
                QAbstractItemModelTester.FailureReportingMode.Warning,
                self.window,
            )
            self.assertIsNotNone(tester)
            self.application.processEvents()
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(messages, [])

    def scan_cleanup_files(self) -> tuple[Path, Path, Path]:
        paths = tuple(self.write_file(f"source/{name}", b"identical") for name in ("a", "b", "c"))
        for index, path in enumerate(paths, 100):
            os.utime(path, (index, index))
        self.model.add_roots((self.root / "source",))
        self.model.start_scan()
        self.wait_idle()
        self.window.navigate(2)
        return paths

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_changing_scan_folders_disarms_cleanup_but_keeps_previous_report(self) -> None:
        paths = self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        self.assertTrue(page.move_button.isEnabled())
        plan = page.model.selection.plan()
        previous = self.model.snapshot
        self.model.remove_roots((0,))
        self.assertIs(self.model.snapshot, previous)
        self.assertFalse(page.move_button.isEnabled())
        self.assertFalse(page.all_button.isEnabled())
        self.assertIn("Запустите новое сканирование", page.summary.text())
        with patch("qt_ui.view_model.run_cleanup") as cleanup:
            self.model.start_cleanup(plan)
            self.assertFalse(self.model.busy)
            cleanup.assert_not_called()
        self.assertTrue(all(path.read_bytes() == b"identical" for path in paths))
        self.model.add_roots((paths[0].parent,))
        self.model.start_scan()
        self.wait_idle()
        self.assertTrue(page.all_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_scope_change_keeps_old_report_and_disarms_cleanup_when_scan_fails(self) -> None:
        self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        plan = page.model.selection.plan()
        self.window.scan.mode_selector.setCurrentIndex(
            self.window.scan.mode_selector.findData(ScanMode.FULL.value)
        )
        self.window.scan.zip_checkbox.setChecked(True)
        self.model.start_scan()
        self.wait_idle()
        previous = self.model.snapshot
        self.assertTrue(self.model.cleanup_current)
        scopes = self.window.scan.scope_selector
        scopes.setCurrentIndex(scopes.findData(ScanScope.MAC.value))
        self.assertEqual(self.model.scope, ScanScope.MAC)
        self.assertEqual(self.model.scan_mode, ScanMode.FAST)
        self.assertFalse(self.model.analyze_zip)
        self.assertTrue(self.window.scan.start_button.isEnabled())
        self.assertFalse(page.move_button.isEnabled())
        with (
            patch("qt_ui.view_model.scan_folders", side_effect=OSError("disk unavailable")) as scan,
            patch("qt_ui.view_model.run_cleanup") as cleanup,
        ):
            self.model.start_scan()
            self.wait_idle()
            self.model.start_cleanup(plan)
            cleanup.assert_not_called()
        self.assertEqual(scan.call_args.args[0], ())
        self.assertEqual(scan.call_args.kwargs["scope"], ScanScope.MAC)
        self.assertTrue(scan.call_args.kwargs["detailed_progress"])
        self.assertIs(self.model.snapshot, previous)
        self.assertFalse(self.model.cleanup_current)
        self.assertTrue(self.window.reports.json_button.isEnabled())
        scopes.setCurrentIndex(scopes.findData(ScanScope.FOLDERS.value))
        self.model.start_scan()
        self.wait_idle()
        self.assertTrue(self.model.cleanup_current)
        with patch("qt_ui.view_model.run_cleanup") as cleanup:
            self.model.start_cleanup(plan)
            self.assertFalse(self.model.busy)
            cleanup.assert_not_called()
        self.assertIn("текущем отчёте", self.window.notice_label.text())

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_external_failure_keeps_previous_report_and_retry_accepts_reconnected_volume(self) -> None:
        self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        plan = page.model.selection.plan()
        previous = self.model.snapshot
        volume = self.write_file("external/only.bin", b"fixture").parent
        offline = self.root / "offline"
        mounted = (Volume(synthetic_mount(volume), VolumeKind.EXTERNAL),)
        scopes = self.window.scan.scope_selector
        scopes.setCurrentIndex(scopes.findData(ScanScope.EXTERNAL.value))
        validate = scanner._validate_inventory
        scandir = os.scandir

        def unplug(*args):
            volume.rename(offline)
            return validate(*args)

        def deny(descriptor):
            if macos_files.directory_path(descriptor) == volume:
                raise PermissionError("Тестовый отказ обхода корня")
            return scandir(descriptor)

        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            with patch("core.scanner._validate_inventory", side_effect=unplug):
                self.model.start_scan()
                self.wait_idle()
            self.assertIs(self.model.snapshot, previous)
            self.assertIn("исходная точка", self.window.notice_label.text())
            self.assertTrue(self.window.reports.json_button.isEnabled())
            self.assertFalse(page.move_button.isEnabled())
            with patch("qt_ui.view_model.run_cleanup") as cleanup:
                self.model.start_cleanup(plan)
                cleanup.assert_not_called()

            offline.rename(volume)
            with patch("core.scanner.os.scandir", side_effect=deny):
                self.model.start_scan()
                self.wait_idle()
            self.assertIs(self.model.snapshot, previous)
            self.assertIn("Тестовый отказ обхода корня", self.window.notice_label.text())
            self.assertIn("Полный доступ к диску", self.window.notice_label.text())

            self.model.start_scan()
            self.wait_idle()
            self.assertIsNot(self.model.snapshot, previous)
            self.assertEqual(self.model.snapshot.report.file_count, 1)
            self.assertEqual(self.model.snapshot.report.scope, ScanScope.EXTERNAL)
            self.assertFalse(self.model.cleanup_current)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_checkbox_keeper_and_group_selection_in_qt(self) -> None:
        keeper, target, other = self.scan_cleanup_files()
        page = self.window.duplicates
        table = page.table
        source = page.model
        group = source.index(0, 0)
        children = {
            source.row_record(source.index(row, 0, group)).path: source.index(row, 0, group)
            for row in range(source.rowCount(group))
        }
        table.tree.expand(table.proxy.mapFromSource(group))
        self.assertIn("Сохраняется", source.data(children[keeper]))
        self.assertFalse(source.flags(children[keeper]) & Qt.ItemFlag.ItemIsUserCheckable)
        table.tree.setCurrentIndex(table.proxy.mapFromSource(children[target]))
        table.tree.setFocus()
        QTest.keyClick(table.tree, Qt.Key.Key_Space)
        self.assertEqual(source.data(children[target], Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        self.assertIn("Выбрано  1", page.count.text())
        page.keep_button.click()
        self.assertIn("Сохраняется", source.data(children[target]))
        self.assertFalse(page.move_button.isEnabled())
        page.group_button.click()
        self.assertEqual(set(source.selection.selected), {keeper, other})
        page.clear_button.click()
        self.assertIn("Выбрано  0", page.count.text())
        self.assertFalse(page.move_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_preview_cancel_then_confirmation_refreshes_and_logs_result(self) -> None:
        keeper, target, other = self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        approved = []

        def verify_dialog(dialog: QDialog) -> int:
            button_box = dialog.findChild(QDialogButtonBox)
            viewer = dialog.findChild(QPlainTextEdit)
            self.assertTrue(any(button.text() == "Отмена" and button.isDefault() for button in button_box.buttons()))
            preview = viewer.toPlainText()
            for path in (keeper, target, other):
                self.assertIn(str(path), preview)
            return dialog.DialogCode.Accepted if approved else dialog.DialogCode.Rejected

        def move(path: Path) -> Path:
            destination = self.root / ("fake-trash-" + path.name)
            path.rename(destination)
            return destination

        with (
            patch("qt_ui.duplicates_page.QDialog.exec", new=verify_dialog),
            patch("qt_ui.view_model.move_to_system_trash", side_effect=move) as trash,
        ):
            page.move_button.click()
            trash.assert_not_called()
            self.assertFalse(self.model.busy)
            self.assertTrue(target.exists())
            approved.append(True)
            page.move_button.click()
            self.assertTrue(self.model.busy)
            self.assertFalse(self.window.scan.start_button.isEnabled())
            self.assertFalse(page.move_button.isEnabled())
            self.wait_idle()
            self.assertEqual(trash.call_count, 2)

        self.assertTrue(keeper.exists())
        self.assertFalse(target.exists())
        self.assertFalse(other.exists())
        self.assertEqual(page.table.model.rowCount(), 0)
        self.assertEqual(self.model.snapshot.stats.files, 1)
        self.assertTrue(page.log_button.isEnabled())
        self.assertEqual([entry.status for entry in page.logs[0].entries], [CleanupStatus.MOVED] * 2)

        def verify_log(dialog: QDialog) -> int:
            text = dialog.findChild(QPlainTextEdit).toPlainText()
            self.assertIn("Перемещено  2", text)
            self.assertIn("Логический объём", text)
            self.assertIn(str(target), text)
            return dialog.DialogCode.Rejected

        with patch("qt_ui.duplicates_page.QDialog.exec", new=verify_log):
            page.log_button.click()

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_cancel_from_page_keeps_log_and_rescans(self) -> None:
        _, target, other = self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        started = Event()
        resume = Event()

        def move(path: Path) -> Path:
            started.set()
            if not resume.wait(3):
                raise TimeoutError("Test did not release move")
            destination = self.root / "fake-trash"
            path.rename(destination)
            return destination

        with (
            patch("qt_ui.duplicates_page.confirm_cleanup", return_value=True),
            patch("qt_ui.view_model.move_to_system_trash", side_effect=move) as trash,
        ):
            page.move_button.click()
            try:
                self.assertTrue(started.wait(3))
                self.assertTrue(page.progress_area.isVisible())
                page.cancel_button.click()
                self.assertFalse(page.cancel_button.isEnabled())
                self.model.start_scan()
                self.assertEqual(self.model.task_kind, "cleanup")
            finally:
                resume.set()
                self.wait_idle()
            self.assertEqual(trash.call_count, 1)
        self.assertFalse(target.exists())
        self.assertTrue(other.exists())
        self.assertTrue(page.logs[-1].cancelled)
        self.assertEqual(
            [entry.status for entry in page.logs[-1].entries],
            [CleanupStatus.MOVED, CleanupStatus.SKIPPED],
        )
        self.assertEqual(self.model.snapshot.stats.files, 2)
        self.assertFalse(page.progress_area.isVisible())
        self.assertFalse(page.move_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_refresh_failure_keeps_journal_and_disables_stale_plan(self) -> None:
        self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        previous = self.model.snapshot

        with (
            patch("qt_ui.duplicates_page.confirm_cleanup", return_value=True),
            patch("qt_ui.view_model.move_to_system_trash", side_effect=PermissionError("blocked")),
            patch("qt_ui.view_model.scan_folders", side_effect=OSError("refresh failed")),
        ):
            page.move_button.click()
            self.wait_idle()
        self.assertIs(self.model.snapshot, previous)
        self.assertTrue(page.log_button.isEnabled())
        self.assertFalse(page.move_button.isEnabled())
        self.assertFalse(page.all_button.isEnabled())
        self.assertTrue(self.window.reports.json_button.isEnabled())
        self.assertIn("устарели", page.summary.text())
        self.assertEqual([entry.status for entry in page.logs[0].entries], [CleanupStatus.FAILED] * 2)

    @unittest.skipUnless(sys.platform == "darwin", "Восстановление работает в macOS")
    def test_journal_on_next_window_discloses_staged_file_and_restores_by_explicit_action(self) -> None:
        keeper, target, _ = self.scan_cleanup_files()
        selection = CleanupSelection(self.model.snapshot.report)
        record = next(record for record in self.model.snapshot.report.inventory if record.path == target)
        self.assertTrue(selection.set_selected(record, True))
        journal = CleanupJournal(self.root / "journal")
        with journal.open() as session:
            operation, = session.begin(selection.plan())
            operation.mark(CleanupPhase.PREPARING)
            stage = target.parent / (STAGING_PREFIX + operation.id)
            stage.mkdir(mode=0o700)
            operation.mark(CleanupPhase.STAGING, identity=DirectoryIdentity.from_stat(stage.stat()))
            target.rename(stage / target.name)

        settings = QSettings(str(self.root / "recovery.ini"), QSettings.Format.IniFormat)
        window = MainWindow(self.application, settings, journal)
        window.show()
        try:
            window.navigate(2)
            original_window, original_model = self.window, self.model
            self.window, self.model = window, window.view_model
            try:
                self.model.start_recovery(quiet=True)
                self.wait_idle()
                self.assertIn("незавершённые операции: 1", window.notice_label.text())
                self.assertEqual(window.recovery[0].state, RecoveryState.READY)
                self.assertFalse(target.exists())

                def choose_restore(dialog: RecoveryDialog) -> int:
                    self.assertIn(str(target), dialog.detail.toPlainText())
                    self.assertTrue(dialog.restore_button.isEnabled())
                    dialog.restore_button.click()
                    return QDialog.DialogCode.Accepted

                with patch.object(RecoveryDialog, "exec", choose_restore):
                    window.duplicates.log_button.click()
                    self.wait_idle()
                    self.application.processEvents()
                    self.wait_idle()
                self.assertEqual(target.read_bytes(), keeper.read_bytes())
                self.assertEqual(window.recovery[0].record.status, CleanupStatus.RESTORED)
            finally:
                self.window, self.model = original_window, original_model
        finally:
            window.close()
            window.deleteLater()
            self.application.processEvents()

    def test_search_supports_cyrillic_paths_and_literal_characters(self) -> None:
        self.write_file("Папка/первый.bin", b"same")
        self.write_file("other/second.bin", b"same")
        self.model.add_roots((self.root,))
        self.model.start_scan()
        self.wait_idle()
        table = self.window.duplicates.table
        table.search.setText("ПАПКА")
        table.apply_search()
        self.assertEqual(table.proxy.rowCount(), 1)
        table.search.setText("[.*")
        table.apply_search()
        self.assertEqual(table.proxy.rowCount(), 0)
        table.search.setText(hashlib.sha256(b"same").hexdigest()[:20])
        table.apply_search()
        self.assertEqual(table.proxy.rowCount(), 1)

    def test_duplicate_filters_are_based_on_real_group_values(self) -> None:
        self.scan_dataset()
        proxy = self.window.duplicates.table.proxy
        for criterion, expected in (
            ("all", 4), ("multiple", 1), ("empty", 1), ("savings", 3),
        ):
            proxy.set_criterion(criterion)
            self.assertEqual(proxy.rowCount(), expected)

    def test_group_search_evaluates_rejected_group_once(self) -> None:
        table = self.window.duplicates.table
        member = TableRow("entry", "folder", 1)
        table.set_groups((RowGroup(member, (member,) * 2000, "entry folder"),))
        proxy = ResultFilterModel(table)
        proxy.set_query("absent")
        proxy.setSourceModel(table.model)
        with patch.object(proxy, "filterAcceptsRow", wraps=proxy.filterAcceptsRow) as accepts:
            self.assertEqual(proxy.rowCount(), 0)
            self.assertEqual(accepts.call_count, 1)
        proxy.set_query("entry")
        self.assertEqual(proxy.rowCount(proxy.index(0, 0)), 2000)

    def test_sizes_sort_numerically(self) -> None:
        self.scan_dataset()
        proxy = self.window.duplicates.table.proxy
        proxy.sort(2, Qt.SortOrder.AscendingOrder)
        values = [proxy.data(proxy.index(position, 2), SORT_ROLE)
                  for position in range(proxy.rowCount())]
        self.assertEqual(values, [0, 738, 1152, 1600])

    def test_zip_categories_preserve_ambiguity_and_different_packaging(self) -> None:
        snapshot, _ = self.scan_dataset()
        self.assertEqual(tuple(map(len, snapshot.zip_sections)), (1, 2, 1, 1))
        for position, expected in enumerate((1, 2, 1, 1)):
            self.window.archives.tabs.setCurrentIndex(position)
            self.assertEqual(self.window.archives.table.model.rowCount(), expected)
        ambiguous = snapshot.zip_sections[2][0]
        self.assertIn("ауауццуампа.jpg", ambiguous.summary.note)
        self.assertIn("CP437:", ambiguous.summary.note)
        self.assertIsNone(snapshot.zip_sections[1][0].summary.savings)

    def test_paths_and_report_preview_are_plain_text(self) -> None:
        self.write_file("file<q>.txt", b"same")
        self.write_file("copy.txt", b"same")
        self.model.add_roots((self.root,))
        self.model.start_scan()
        self.wait_idle()
        model = self.window.duplicates.table.model
        parent = model.index(0, 0)
        tooltips = [
            model.data(model.index(position, 0, parent), Qt.ItemDataRole.ToolTipRole)
            for position in range(model.rowCount(parent))
        ]
        self.assertTrue(any("&lt;q&gt;" in str(value) for value in tooltips))
        self.assertEqual(self.window.notice_label.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn("&lt;q&gt;", self.window.reports.preview.toPlainText())

    def test_scan_mode_and_zip_controls_are_independent(self) -> None:
        self.write_file("document.txt", b"document")
        self.write_file("broken.zip", b"invalid ZIP")
        self.model.add_roots((self.root,))

        self.window.scan.start_button.click()
        self.wait_idle()
        fast = self.model.snapshot.report
        self.assertEqual(fast.mode, ScanMode.FAST)
        self.assertFalse(fast.zip_analyzed)
        self.assertTrue(all(record.sha256 is None for record in fast.inventory))
        self.assertEqual(fast.issues, ())

        self.window.scan.mode_selector.setCurrentIndex(
            self.window.scan.mode_selector.findData(ScanMode.FULL.value)
        )
        self.window.scan.start_button.click()
        self.wait_idle()
        full = self.model.snapshot.report
        self.assertEqual(full.mode, ScanMode.FULL)
        self.assertFalse(full.zip_analyzed)
        self.assertTrue(all(record.sha256 for record in full.inventory))
        self.assertEqual(full.issues, ())

        self.window.scan.zip_checkbox.setChecked(True)
        self.window.scan.start_button.click()
        self.wait_idle()
        deep = self.model.snapshot.report
        self.assertTrue(deep.zip_analyzed)
        self.assertEqual([record.sha256 for record in deep.inventory], [
            record.sha256 for record in full.inventory
        ])
        self.assertEqual(len(deep.issues), 1)
        self.assertTrue(deep.issues[0].error.startswith("ZIP:"))

    def test_automatic_report_caps_rows_and_prioritizes_permission_issues(self) -> None:
        for index in range(5):
            self.write_file(f"copy-{index}.bin", b"equal")
        original = scan_folders((self.root,), self.cancel)
        report = replace(original, scope=ScanScope.MAC, issues=(
            *(ScanIssue(f"skip-{index}", "Ссылка", "skip") for index in range(5)),
            ScanIssue("protected", "Отказано в доступе", "access"),
        ))
        with patch("qt_ui.presentation.TABLE_ROW_LIMIT", 4):
            prepared = prepare_report(report, self.cancel)
        group, = prepared.duplicates
        self.assertEqual(group.summary.copies, 5)
        self.assertEqual(len(group.children), 3)
        self.assertEqual(len(prepared.issues), 4)
        self.assertEqual(prepared.issues[0].summary.name, "protected")
        self.assertEqual(prepared.stats.issues, 6)
        self.assertTrue(prepared.tables_truncated)
        self.assertIn("protected", prepared.preview)

    def test_preview_is_bounded_but_export_is_complete(self) -> None:
        with patch("qt_ui.presentation.PREVIEW_LIMIT", 100):
            snapshot, _ = self.scan_dataset()
        self.assertTrue(snapshot.preview_truncated)
        self.assertEqual(len(snapshot.preview), 100)
        self.assertLessEqual(len(snapshot.preview), PREVIEW_LIMIT)
        destination = self.root / "full.md"
        self.model.start_export(destination)
        self.wait_idle()
        self.assertGreater(len(destination.read_text()), 100)
        self.assertIn("## Проверенные файлы", destination.read_text())

    def test_sources_remain_unchanged_after_scan_and_exports(self) -> None:
        source = self.write_file("input/file.bin", b"preserve")
        before = source.stat()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        self.model.add_roots((source.parent,))
        self.model.start_scan()
        self.wait_idle()
        for suffix in ("json", "md"):
            self.model.start_export(self.root / f"result.{suffix}")
            self.wait_idle()
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.assertEqual(source.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(source.stat().st_ctime_ns, before.st_ctime_ns)
        self.assertEqual(list(source.parent.iterdir()), [source])

    def test_only_appearance_preferences_survive_reopening(self) -> None:
        destination = self.root / "appearance.ini"
        first = QSettings(str(destination), QSettings.Format.IniFormat)
        manager = type(self.window.theme)(self.application, self.window, first)
        manager.set_mode("dark")
        manager.set_motion(False)
        first.sync()
        second = QSettings(str(destination), QSettings.Format.IniFormat)
        restored = type(manager)(self.application, self.window, second)
        self.assertEqual(restored.mode, "dark")
        self.assertFalse(restored.motion_enabled)
        self.assertEqual(set(second.allKeys()), {"appearance/theme", "appearance/motion"})

    def test_chart_volume_and_zero_savings_share(self) -> None:
        self.model.add_roots((self.root,))
        self.model.start_scan()
        self.wait_idle()
        self.assertIn("нулевом", self.window.overview.savings_share.text())
        self.window.overview.chart_mode.setCurrentIndex(1)
        self.assertTrue(self.window.overview.chart.by_volume)
        self.assertEqual(sum(value for _, value in self.window.overview.chart.categories), 0)
        self.assertEqual(local_number(1234.125, 3), "1\u202f234,125")

    def test_switching_themes_during_a_scan_keeps_the_worker(self) -> None:
        self.model.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            worker = self.model.worker
            self.window.navigate(5)
            self.window.settings.theme_picker.select_theme(2)
            self.assertTrue(self.window.notice_label.isHidden())
            self.assertEqual(self.window.theme.colors, DARK)
            self.assertIs(self.model.worker, worker)
            self.model.cancel_scan()
            self.wait_idle()

    def test_zip_header_and_rows_stay_separate_during_navigation(self) -> None:
        self.scan_dataset()
        self.window.theme.motion_enabled = True
        tables = self.window.archives
        tree = tables.table.tree
        for width, height in ((980, 680), (1600, 1000)):
            self.window.resize(width, height)
            for position in range(4):
                self.window.navigate(2)
                tables.tabs.setCurrentIndex(position)
                self.window.navigate(3)
                tree.setFocus()
                self.application.processEvents()
                first = tree.visualRect(tables.table.proxy.index(0, 0))
                self.assertTrue(first.isValid())
                self.assertGreater(
                    tree.viewport().y() + first.top(), tree.header().geometry().bottom(),
                )
                self.assertEqual(tree.horizontalScrollBar().maximum(), 0)
        self.assertIsNone(self.window.stack.graphicsEffect())

    def test_archive_entries_keep_raw_bytes_and_distinct_name_candidates(self) -> None:
        snapshot, _ = self.scan_dataset()
        record = snapshot.zip_sections[2][0].summary.record
        if record is None or record.archive is None:
            self.fail("Missing archive manifest")
        names = ArchiveRows(record.archive, True, self.window)
        self.assertEqual(names.data(names.index(0, 1)), "ауауццуампа.jpg")
        self.assertNotEqual(names.data(names.index(0, 0)), names.data(names.index(0, 1)))
        self.assertEqual(
            names.data(names.index(0, 2)), "ауауццуампа.jpg".encode().hex(),
        )
        entries = ArchiveRows(record.archive, False, self.window)
        self.assertEqual(entries.rowCount(), len(record.archive.entries))

    def test_zip_summary_uses_correct_russian_count_forms(self) -> None:
        self.write_zip("first.zip", [("member", b"content")])
        self.write_zip("second.zip", [("member", b"content")], compression=zipfile.ZIP_DEFLATED)
        prepared = prepare_report(scan_folders([self.root], self.cancel), self.cancel)
        (group,) = prepared.zip_sections[1]
        self.assertEqual(group.summary.location, "2 архива · 1 запись")

    def test_checksums_use_installed_fixed_font_in_both_previews_and_archive(self) -> None:
        snapshot, _ = self.scan_dataset()
        row = snapshot.zip_sections[2][0].summary
        record = row.record
        if record is None or record.archive is None:
            self.fail("Missing archive manifest")
        family = fixed_font().family()
        self.assertIn(family, QFontDatabase.families())
        self.assertTrue(QFontDatabase.isFixedPitch(family))
        table = self.window.archives.table
        table.render_details(row)
        formatted = self.window.reports.formatted
        toggle, preview = formatted.sections[4]
        toggle.setChecked(True)
        for browser, digest in (
            (table.details, row.digest),
            (preview, snapshot.report.inventory[0].sha256),
        ):
            cursor = browser.document().find(digest)
            self.assertFalse(cursor.isNull())
            self.assertEqual(cursor.charFormat().fontFamilies(), [family])
        dialog = ArchiveDialog(record, record.archive, self.window)
        fields = dialog.findChildren(QLineEdit)
        self.assertEqual(len(fields), 3)
        self.assertTrue(all(field.font().family() == family for field in fields))
        for model in dialog.findChildren(ArchiveRows):
            column = model.columnCount() - 1
            self.assertEqual(model.index(0, column).data(Qt.ItemDataRole.FontRole).family(), family)
        dialog.close()

    def test_closed_archive_dialogs_release_their_models(self) -> None:
        snapshot, _ = self.scan_dataset()
        record = snapshot.zip_sections[2][0].summary.record
        closed = 0

        def close_dialog() -> None:
            nonlocal closed
            dialog = self.application.activeModalWidget()
            if isinstance(dialog, ArchiveDialog):
                dialog.close()
                closed += 1

        for _ in range(3):
            QTimer.singleShot(0, close_dialog)
            self.window.inspect_archive(record)
        self.assertEqual(closed, 3)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(self.window.findChildren(ArchiveDialog), [])

    def test_issue_table_menu_reveals_selected_file_and_releases_menu(self) -> None:
        self.scan_dataset()
        self.window.navigate(4)
        self.window.reports.tabs.setCurrentIndex(1)
        table = self.window.reports.issues
        index = table.proxy.index(0, 0)
        table.tree.setCurrentIndex(index)
        row = table.selected_row()
        if row is None or row.record is None:
            self.fail("Missing file in issue table")
        point = table.tree.visualRect(index).center()
        menu = QMenu(table.tree)
        with (
            patch("qt_ui.widgets.QMenu", return_value=menu) as create_menu,
            patch.object(menu, "exec", side_effect=lambda *_: menu.actions()[0]),
            patch("qt_ui.view_model.CleanerViewModel.reveal_file", autospec=True) as reveal,
        ):
            table.show_menu(point)
            table.show_menu(QPoint(-1, -1))
            reveal.assert_called_once_with(self.model, row.record)
            create_menu.assert_called_once_with(table.tree)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(table.tree.findChildren(QMenu), [])
        table.copied.emit("Путь скопирован.")
        self.assertEqual(self.window.notice_label.text(), "Путь скопирован.")

    def test_finder_receives_a_literal_path_and_rejects_moved_files(self) -> None:
        source = self.write_file("a;$(literal).bin", b"data")
        record = scan_folders([self.root], self.cancel).inventory[0]
        with patch("qt_ui.view_model.sys.platform", "darwin"):
            with patch("qt_ui.view_model.subprocess.run") as reveal:
                self.model.reveal_file(record)
                self.wait_idle()
                self.assertEqual(
                    reveal.call_args.args[0], ["/usr/bin/open", "-R", str(source)],
                )
                reveal.reset_mock()
                source.rename(self.root / "moved.bin")
                self.model.reveal_file(record)
                self.wait_idle()
                reveal.assert_not_called()
        self.assertIn("перемещён", self.window.notice_label.text())

    def test_expand_and_collapse_buttons_operate_on_groups(self) -> None:
        self.scan_dataset()
        table = self.window.duplicates.table
        table.expand_groups()
        self.assertTrue(table.tree.isExpanded(table.proxy.index(0, 0)))
        table.tree.collapseAll()
        self.assertFalse(table.tree.isExpanded(table.proxy.index(0, 0)))

    def test_long_folder_and_file_paths_preserve_full_data_without_overflow(self) -> None:
        self.window.resize(980, 680)
        folder = self.root / ("длинная-папка-" * 8)
        source = self.write_file(f"{folder.name}/{'long-file-' * 18}.bin", b"pair")
        self.write_file(f"{folder.name}/copy.bin", b"pair")
        self.model.add_roots((folder,))
        self.window.navigate(1)
        item = self.window.scan.folder_model.index(0, 0)
        self.assertEqual(item.data(Qt.ItemDataRole.UserRole), str(folder))
        self.assertEqual(self.window.scan.folders.horizontalScrollBar().maximum(), 0)
        self.model.start_scan()
        self.wait_idle()
        self.window.navigate(2)
        table = self.window.duplicates.table
        table.search.setText(source.name)
        table.apply_search()
        self.assertEqual(table.proxy.rowCount(), 1)
        group = table.proxy.index(0, 0)
        for position in range(table.proxy.rowCount(group)):
            candidate = table.proxy.index(position, 0, group)
            table.tree.setCurrentIndex(candidate)
            record = table.selected_row()
            if record and record.record and record.record.path == source:
                self.assertIn(str(source), table.details.toPlainText())
                break
        else:
            self.fail("Full path was not available from a duplicate row")

    def test_chart_text_fits_its_interior_and_tiny_savings_are_visible(self) -> None:
        chart = self.window.overview.chart
        text = "1\u202f234\u202f567,89 TiB"
        font = fit_chart_font(chart.font(), text, 76, 35, 34)
        metrics = QFontMetricsF(font)
        self.assertLess(font.pixelSize(), 34)
        self.assertLessEqual(metrics.horizontalAdvance(text), 76)
        self.assertLessEqual(metrics.height(), 35)
        self.assertEqual(savings_share(1, 100_000), "менее 0,01 %")
        self.assertEqual(savings_share(1, 10_000), "0,01 %")
        self.assertEqual(savings_share(0, 100_000), "0,00 %")
        self.assertEqual(savings_share(0, 0), "—")

    def test_result_details_clear_on_filter_search_and_reset(self) -> None:
        self.scan_dataset()
        self.window.archives.tabs.setCurrentIndex(2)
        for table in (
            self.window.duplicates.table, self.window.archives.table,
            self.window.reports.issues,
        ):
            table.tree.setCurrentIndex(table.proxy.index(0, 0))
            self.assertTrue(table.details.toPlainText())
            table.search.setText("no match in the synthetic manifest")
            table.apply_search()
            self.assertEqual(table.details.toPlainText(), "")
            self.assertIsNone(table.selected_row())
            self.assertFalse(table.archive_button.isEnabled())
            if table.expand_button is not None and table.collapse_button is not None:
                self.assertFalse(table.expand_button.isEnabled())
                self.assertFalse(table.collapse_button.isEnabled())
            table.search.clear()
            table.apply_search()
            table.tree.setCurrentIndex(table.proxy.index(0, 0))
            self.assertTrue(table.details.toPlainText())
            table.set_groups(())
            self.assertEqual(table.details.toPlainText(), "")

    def test_filter_does_not_replace_a_removed_selection_with_a_different_row(self) -> None:
        self.scan_dataset()
        table = self.window.duplicates.table
        for position in range(table.proxy.rowCount()):
            index = table.proxy.index(position, 0)
            table.tree.setCurrentIndex(index)
            selected = table.selected_row()
            if selected is not None and selected.copies == 2:
                break
        else:
            self.fail("Missing two-copy group")
        table.filter.setCurrentIndex(2)
        self.assertEqual(table.proxy.rowCount(), 1)
        self.assertIsNone(table.selected_row())
        self.assertEqual(table.details.toPlainText(), "")

    def test_full_hash_highlight_and_selection_clearing(self) -> None:
        snapshot, _ = self.scan_dataset()
        table = self.window.duplicates.table
        digest = snapshot.duplicates[0].summary.digest
        table.search.setText(digest)
        table.apply_search()
        model_index = table.proxy.index(0, 3)
        self.assertEqual(model_index.data(), digest[:12])
        delegate = table.tree.itemDelegate()
        self.assertIsInstance(delegate, MatchDelegate)
        if isinstance(delegate, MatchDelegate):
            option = QStyleOptionViewItem()
            delegate.initStyleOption(option, model_index)
            self.assertTrue(option.font.underline())
        table.tree.setCurrentIndex(model_index)
        self.assertIn(digest, table.details.toPlainText())
        table.tree.clearSelection()
        self.assertEqual(table.details.toPlainText(), "")

    def test_operation_notices_only_expire_for_transient_success(self) -> None:
        self.window.navigate(4)
        timer = self.window.notice_timeout
        notice = self.window.notice_label
        success_message = "Отчёт сохранён: result.json"
        error_message = "Файл уже существует."
        timer.setInterval(10)
        expired = QSignalSpy(timer.timeout)

        self.window.show_notice(success_message, False)
        self.assertFalse(notice.isHidden())
        self.assertTrue(timer.isActive())
        self.assertTrue(
            expired.count() > 0 or expired.wait(3000),
            "The notification timer did not emit timeout",
        )
        self.assertTrue(notice.isHidden())

        self.window.show_notice(success_message, False)
        self.assertTrue(timer.isActive())
        self.window.show_notice(error_message, True)
        self.application.processEvents()
        self.assertFalse(timer.isActive())
        self.assertEqual(expired.count(), 1)
        self.assertFalse(notice.isHidden())
        self.assertEqual(notice.text(), error_message)

    def test_completed_scan_indicator_is_set_only_on_success(self) -> None:
        self.scan_dataset()
        self.assertTrue(self.window.scan.progress.property("complete"))
        self.assertEqual(self.window.scan.progress.value(), 1)
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.assertFalse(self.window.scan.progress.property("complete"))
            self.model.cancel_scan()
            self.wait_idle()
        self.assertFalse(self.window.scan.progress.property("complete"))
        self.assertEqual(self.window.scan.progress.value(), 0)

    def test_cancel_near_completion_preserves_dashboard_and_export_of_first_dataset(self) -> None:
        first = self.write_file("first/only.bin", b"first")
        second = self.root / "second"
        for position in range(5):
            self.write_file(f"second/file-{position}.bin", b"second")
        self.model.add_roots((first.parent,))
        self.model.start_scan()
        self.wait_idle()
        previous = self.model.snapshot
        self.assertIsNotNone(previous)
        self.assertEqual(self.window.overview.cards[0].value.text(), "1")
        self.model.remove_roots((0,))
        self.model.add_roots((second,))
        prepared = Event()
        release = Event()
        observed_counts: list[int] = []

        def finish_late(report: ScanResult, cancel: Event) -> PreparedReport:
            result = prepare_report(report, cancel)
            observed_counts.append(report.file_count)
            prepared.set()
            release.wait(3)
            return result

        with patch("qt_ui.view_model.prepare_report", side_effect=finish_late):
            try:
                self.model.start_scan()
                self.wait_started(prepared)
                self.assertEqual(observed_counts, [5])
                self.window.cancel_scan()
            finally:
                release.set()
            self.wait_idle()
        self.assertIs(self.model.snapshot, previous)
        self.assertIs(self.window.overview.snapshot, previous)
        self.assertIs(self.window.reports.formatted.snapshot, previous)
        self.assertEqual(self.window.overview.cards[0].value.text(), "1")
        self.assertIn("предыдущий завершённый результат", self.window.notice_label.text())
        destination = self.root / "after-cancel.json"
        self.model.start_export(destination)
        self.wait_idle()
        exported = json.loads(destination.read_text())
        self.assertEqual(exported["file_count"], 1)
        self.assertEqual(exported["total_bytes"], len(b"first"))
