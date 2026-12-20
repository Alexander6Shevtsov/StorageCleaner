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
        QObject,
        QPersistentModelIndex,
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
    )
    from PySide6.QtGui import QAccessible, QDropEvent, QFontDatabase
    from PySide6.QtTest import QAbstractItemModelTester, QSignalSpy, QTest
    from PySide6.QtWidgets import (
        QComboBox, QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QSpinBox,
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
from core.storage_analysis import FILE_PAGE_SIZE, FilePage, FilePages, select_file_pages
from models.cleanup import CleanupStatus
from models.recovery import CleanupPhase, JournalRecord, RecoveryItem, RecoveryState
from models.scan_result import DirectoryIdentity, FileFingerprint, FileRecord, ScanIssue, ScanMode, ScanProgress, ScanResult, ScanScope
from qt_ui.application import create_application
from qt_ui.main_window import MainWindow
from qt_ui.navigation import Section
from qt_ui.pages import ArchivesPage
from qt_ui.archive_view import ArchiveDialog, ArchiveRows
from qt_ui.presentation import (
    PreparedReport, RowGroup, TableRow, prepare_report,
)
from qt_ui.table_models import SORT_ROLE, PagedResultFilterModel, ResultFilterModel, ResultTreeModel
from qt_ui.tasks import ProgressSink, TaskProgress, TaskThread
from qt_ui.theme import DARK, LIGHT, fixed_font
from qt_ui.widgets import ResultTable
from services.cleanup_journal import CleanupJournal
from services.cleanup_plan import CleanupSelection, validate_plan
from tests.support import FilesystemTestCase, synthetic_mount
from tools.dense_duplicate_benchmark import synthetic_report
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

    def wait_duplicate_operation(self) -> None:
        page = self.window.duplicates
        deadline = QDeadlineTimer(5000)
        while page.operation.worker is not None and not deadline.hasExpired():
            QTest.qWait(5)
        self.assertIsNone(page.operation.worker, "Duplicate operation did not finish")
        self.assertFalse(page.preparing)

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
        self.add_roots((destination / "data",))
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

    def test_application_starts_with_honest_empty_states(self) -> None:
        self.assertTrue(self.window.isVisible())
        self.assertIsNone(self.model.snapshot)
        self.assertEqual(self.window.stack.count(), 4)
        self.assertEqual(self.window.stack.currentIndex(), Section.SCAN)
        self.assertEqual(self.model.scope, ScanScope.MAC)
        self.assertFalse(self.model.busy)
        self.assertTrue(self.window.scan.start_button.isEnabled())
        self.assertTrue(self.window.scan.progress_panel.isHidden())
        self.assertTrue(self.window.scan.mode_selector.parentWidget().isHidden())
        self.assertFalse(self.window.archive_action.isEnabled())
        self.window.navigate(Section.RESULTS)
        self.assertTrue(self.window.results.scan_button.isVisible())
        self.assertFalse(self.window.results.export_button.isEnabled())

    def test_navigation_and_keyboard_selection(self) -> None:
        for position, title in enumerate((
            "Сканирование", "Результаты", "Восстановление", "Настройки",
        )):
            self.window.navigation_actions[position].trigger()
            self.assertEqual(self.window.stack.currentIndex(), position)
            self.assertEqual(self.window.heading.text(), title)
        self.window.navigate(Section.SCAN)
        QTest.keyClick(self.window.sidebar.items, Qt.Key.Key_Down)
        self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)

        self.window.new_scan()
        scan = self.window.scan
        QTest.keyClick(scan.scope_selector, Qt.Key.Key_Tab)
        self.assertTrue(scan.advanced_button.hasFocus())
        QTest.keyClick(scan.advanced_button, Qt.Key.Key_Space)
        self.assertTrue(scan.advanced_button.isChecked())
        QTest.keyClick(scan.advanced_button, Qt.Key.Key_Tab)
        self.assertTrue(scan.mode_selector.hasFocus())
        QTest.keyClick(scan.mode_selector, Qt.Key.Key_Tab)
        self.assertTrue(scan.zip_checkbox.hasFocus())
        accessible = QAccessible.queryAccessibleInterface(scan.scope_selector)
        self.assertEqual(accessible.text(QAccessible.Text.Name), "Весь Mac")
        self.assertEqual(accessible.text(QAccessible.Text.Description), "Область сканирования")

    def test_light_dark_and_system_theme(self) -> None:
        picker = self.window.settings.theme_picker
        picker.setCurrentIndex(1)
        self.assertEqual(self.window.theme.colors, LIGHT)
        picker.setCurrentIndex(2)
        self.assertEqual(self.window.theme.colors, DARK)
        picker.setCurrentIndex(0)
        self.window.theme.system_changed(Qt.ColorScheme.Dark)
        self.assertEqual(self.window.theme.colors, DARK)
        self.window.theme.system_changed(Qt.ColorScheme.Light)
        self.assertEqual(self.window.theme.colors, LIGHT)
        with self.assertRaises(ValueError):
            self.window.theme.set_mode("invalid")

    def test_compact_results_metrics_do_not_overlap(self) -> None:
        self.scan_dataset()
        self.window.settings.theme_picker.setCurrentIndex(2)
        self.window.navigate(Section.RESULTS)
        self.window.resize(self.window.minimumSize())
        self.application.processEvents()
        metrics = self.window.results.metrics
        for position, first in enumerate(metrics):
            for second in metrics[position + 1:]:
                self.assertFalse(first.geometry().intersects(second.geometry()))

    def select_folders(self) -> None:
        scopes = self.window.scan.scope_selector
        scopes.setCurrentIndex(scopes.findData(ScanScope.FOLDERS.value))

    def add_roots(self, paths: tuple[Path, ...]) -> None:
        self.select_folders()
        self.model.add_roots(paths)

    def archives_page(self, snapshot: PreparedReport) -> ArchivesPage:
        page = ArchivesPage(self.window.theme)
        page.set_snapshot(snapshot)
        self.addCleanup(page.deleteLater)
        return page

    def test_multiple_roots_and_removal_only_change_the_list(self) -> None:
        source = self.write_file("first/file.bin", b"keep")
        second = self.root / "second"
        second.mkdir()
        self.add_roots((source.parent, second, source.parent))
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
        self.select_folders()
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
            snapshot.stats.duplicate_bytes, manifest["expected"]["possible_local_bytes"],
        )
        self.assertEqual(snapshot.stats.duplicate_groups, 4)
        self.assertEqual(len(snapshot.report.zip_content_matches), 2)
        self.assertEqual(snapshot.stats.issues, 2)
        self.assertEqual(
            self.window.results.metrics[0].text(), str(snapshot.stats.files),
        )
        self.assertTrue(self.window.results.export_button.isEnabled())
        self.assertIn("Папка «data»", self.window.results.summary.text())
        self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)

    def test_empty_directory_is_a_real_zero_result(self) -> None:
        self.add_roots((self.root,))
        self.model.start_scan()
        self.wait_idle()
        self.assertEqual(self.window.results.metrics[0].text(), "0")
        self.assertTrue(self.window.results.export_button.isEnabled())

    def test_busy_controls_and_indeterminate_progress(self) -> None:
        self.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.assertTrue(self.model.busy)
            self.assertEqual(self.window.scan.progress.maximum(), 0)
            self.assertFalse(self.window.scan.add_button.isEnabled())
            self.assertFalse(self.window.scan.start_button.isEnabled())
            self.window.cancel_scan()
            self.wait_idle()
        self.assertIsNone(self.model.snapshot)
        self.assertFalse(self.window.results.export_button.isEnabled())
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
        self.assertFalse(self.window.results.export_button.isEnabled())

    def test_previous_completed_result_survives_cancel(self) -> None:
        snapshot, _ = self.scan_dataset()
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.model.cancel_scan()
            self.wait_idle()
        self.assertIs(self.model.snapshot, snapshot)
        self.assertIn("предыдущий", self.window.notice_label.text())
        self.assertTrue(self.window.results.export_button.isEnabled())

    def test_worker_failure_is_visible_and_leaves_no_partial_report(self) -> None:
        self.add_roots((self.root,))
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
        self.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            self.assertFalse(self.window.close())
            self.assertTrue(self.model.closing)
            self.wait_idle()
        self.assertFalse(self.window.isVisible())

    def test_closed_window_rejects_late_scan_requests(self) -> None:
        self.add_roots((self.root,))
        self.assertTrue(self.window.close())
        with patch("qt_ui.view_model.scan_folders") as scanner:
            self.model.start_scan()
        scanner.assert_not_called()
        self.assertTrue(self.model.closing)
        self.assertFalse(self.model.busy)

    def test_application_quit_uses_the_same_safe_close_path(self) -> None:
        self.add_roots((self.root,))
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
        self.assertEqual(exported["possible_local_bytes"], snapshot.stats.duplicate_bytes)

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
        self.assertFalse(model.index(-1, 0).isValid())
        self.assertFalse(model.index(0, -1).isValid())
        self.assertFalse(model.index(0, model.columnCount()).isValid())
        self.assertFalse(model.index(model.rowCount(group_index), 0, group_index).isValid())
        self.assertFalse(model.index(0, 0, child_index).isValid())
        self.assertFalse(model.index(0, 0, model.index(0, 1)).isValid())
        self.assertEqual(model.parent(model.index(0, 6, group_index)), group_index)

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

    def test_qt_models_keep_valid_indexes_during_partial_sort_and_filter(self) -> None:
        class BatchedTreeModel(ResultTreeModel):
            deferred_child_threshold = 3
            child_fetch_size = 3

        source = BatchedTreeModel()
        proxy = ResultFilterModel()
        proxy.setSourceModel(source)
        messages = []

        def record_message(level: QtMsgType, context: QMessageLogContext, message: str) -> None:
            if context.category == "qt.modeltest":
                messages.append(message)

        previous = qInstallMessageHandler(record_message)
        try:
            testers = [QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Warning, model)
                       for model in (source, proxy)]
            for tester in testers:
                tester.setUseFetchMore(False)
            children = tuple(TableRow(f"{number:02}", "folder", (number * 5) % 17) for number in range(19))
            source.set_groups((RowGroup(TableRow("Zulu", "", 1), children, "zulu folder"),
                               RowGroup(TableRow("alpha", "", 2), search_text="alpha")))
            proxy.sort(0, Qt.SortOrder.AscendingOrder)
            parent = QPersistentModelIndex(proxy.index(1, 0))
            proxy.fetchMore(parent)
            pinned = QPersistentModelIndex(proxy.index(0, 0, parent))
            held = source.row_data(proxy.mapToSource(pinned))
            proxy.sort(0, Qt.SortOrder.DescendingOrder)
            self.assertEqual(parent.row(), 0)
            self.assertEqual(pinned.parent(), parent)
            self.assertEqual(source.row_data(proxy.mapToSource(pinned)), held)
            self.assertEqual(proxy.rowCount(parent), 3)
            proxy.sort(2, Qt.SortOrder.AscendingOrder)
            proxy.set_query("zulu")
            self.assertEqual(proxy.rowCount(), 1)
            while proxy.canFetchMore(parent):
                previous_count = proxy.rowCount(parent)
                proxy.fetchMore(parent)
                self.assertGreater(proxy.rowCount(parent), previous_count)
            self.assertEqual(proxy.rowCount(parent), len(children))
            self.assertEqual(source.row_data(proxy.mapToSource(pinned)), held)
            proxy.set_query("")
            self.assertEqual(proxy.rowCount(), 2)
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(messages, [])

    def test_duplicate_paging_keeps_qt_indexes_consistent(self) -> None:
        source = ResultTreeModel()
        source.deferred_child_threshold = 4
        proxy = PagedResultFilterModel(source)
        proxy.groups_per_page = 4
        proxy.files_per_page = 3
        messages = []

        def record_message(level: QtMsgType, context: QMessageLogContext, message: str) -> None:
            if context.category == "qt.modeltest":
                messages.append(message)

        previous = qInstallMessageHandler(record_message)
        try:
            testers = [QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Warning, model)
                       for model in (source, proxy)]
            for tester in testers:
                tester.setUseFetchMore(False)
            children = tuple(TableRow(f"{number:02}", "folder", number) for number in range(19))
            groups = tuple(RowGroup(TableRow(f"{number:02}", "", number), children, f"group {number:02}")
                           for number in range(13))
            source.set_groups(groups)
            proxy.sort(0, Qt.SortOrder.AscendingOrder)
            parent = QPersistentModelIndex(proxy.index(0, 0))
            proxy.anchor = QPersistentModelIndex(proxy.mapToSource(parent))
            proxy.fetchMore(parent)
            child = QPersistentModelIndex(proxy.index(1, 0, parent))
            proxy.sort(0, Qt.SortOrder.DescendingOrder)
            self.assertEqual(proxy.page, 3)
            self.assertEqual(source.row_data(proxy.mapToSource(child)), children[1])
            self.assertEqual(child.parent(), parent)
            proxy.show_files(parent, 15)
            self.assertEqual(source.row_data(proxy.mapToSource(child)), children[1])
            self.assertEqual(source.row_data(proxy.mapToSource(proxy.index(0, 0, parent))), children[3])
            proxy.show_files(parent, 3)
            self.assertFalse(child.isValid())
            self.assertEqual(source.row_data(proxy.mapToSource(proxy.index(0, 0, parent))), children[15])
            proxy.set_query("group 04")
            self.assertEqual(proxy.match_count, 1)
            self.assertFalse(parent.isValid())
            proxy.set_query("")
            proxy.go_to_page(1)
            self.assertEqual(proxy.mapToSource(proxy.index(0, 0)).row(), 4)
        finally:
            qInstallMessageHandler(previous)
        self.assertEqual(messages, [])

    def scan_cleanup_files(self) -> tuple[Path, Path, Path]:
        paths = tuple(self.write_file(f"source/{name}", b"identical") for name in ("a", "b", "c"))
        for index, path in enumerate(paths, 100):
            os.utime(path, (index, index))
        self.add_roots((self.root / "source",))
        self.model.start_scan()
        self.wait_idle()
        self.window.navigate(Section.RESULTS)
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
        self.assertIn("заново просканировать", self.window.results.followup.text())
        with patch("qt_ui.view_model.run_cleanup") as cleanup:
            self.model.start_cleanup(plan)
            self.assertFalse(self.model.busy)
            cleanup.assert_not_called()
        self.assertTrue(all(path.read_bytes() == b"identical" for path in paths))
        self.add_roots((paths[0].parent,))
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
        self.assertTrue(self.window.results.export_button.isEnabled())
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
    def test_automatic_reports_require_an_explicit_new_folder_scan_for_cleanup(self) -> None:
        folder = self.write_file("input/one.bin", b"identical").parent
        self.write_file("input/two.bin", b"identical")
        results = self.window.results
        scopes = self.window.scan.scope_selector
        self.assertEqual(self.model.scope, ScanScope.MAC)
        for scope, kind in ((ScanScope.MAC, VolumeKind.INTERNAL), (ScanScope.EXTERNAL, VolumeKind.EXTERNAL)):
            self.window.new_scan()
            scopes.setCurrentIndex(scopes.findData(scope.value))
            volumes = (Volume(synthetic_mount(folder), kind),)
            with (
                patch("core.scan_scope.discover_volumes", return_value=volumes),
                patch("core.scan_scope.automatic_volumes", return_value=volumes),
            ):
                self.window.scan.start_button.click()
                self.wait_idle()
            snapshot = self.model.snapshot
            self.assertIsNotNone(snapshot, self.window.notice_label.text())
            self.assertEqual(snapshot.report.scope, scope)
            self.assertEqual(snapshot.stats.duplicate_groups, 1)
            self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)
            self.assertTrue(results.folder_button.isVisible())
            self.assertIsNone(self.window.duplicates.model.selection)
            self.assertTrue(self.window.duplicates.move_button.isHidden())
            with patch("qt_ui.main_window.QFileDialog.getExistingDirectory", return_value=""):
                results.folder_button.click()
            self.assertIs(self.model.snapshot, snapshot)
            self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)
            self.assertEqual(self.model.scope, scope)
        with patch("qt_ui.main_window.QFileDialog.getExistingDirectory", return_value=str(folder)):
            results.folder_button.click()
            self.wait_idle()
        self.assertEqual(self.model.roots, (folder,))
        self.assertEqual(self.model.snapshot.report.scope, ScanScope.FOLDERS)
        self.assertTrue(self.model.cleanup_current)
        self.assertIsNotNone(self.window.duplicates.model.selection)
        self.assertFalse(results.folder_button.isVisible())
        self.assertTrue(all(path.read_bytes() == b"identical" for path in folder.iterdir()))

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cancelled_rescan_disarms_even_an_unchanged_folder_plan(self) -> None:
        self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        plan = page.model.selection.plan()
        snapshot = self.model.snapshot
        self.window.new_scan()
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.window.scan.start_button.click()
            self.assertFalse(self.model.cleanup_current)
            self.window.scan.cancel_button.click()
            self.wait_idle()
        self.assertIs(self.model.snapshot, snapshot)
        self.assertTrue(self.window.results.export_button.isEnabled())
        self.assertIsNone(page.model.selection)
        with patch("qt_ui.view_model.run_cleanup") as cleanup:
            self.model.start_cleanup(plan)
        cleanup.assert_not_called()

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
            self.assertTrue(self.window.results.export_button.isEnabled())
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
        self.assertIn("Выбрано 1", page.count.text())
        page.keep_button.click()
        self.assertIn("Сохраняется", source.data(children[target]))
        self.assertFalse(page.move_button.isEnabled())
        page.group_button.click()
        self.assertEqual(set(source.selection.selected), {keeper, other})
        page.clear_button.click()
        self.assertIn("Выбрано 0", page.count.text())
        self.assertFalse(page.move_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_accessible_current_file_checkbox_follows_model(self) -> None:
        keeper, target, _ = self.scan_cleanup_files()
        page = self.window.duplicates
        table = page.table
        source = page.model
        group = source.index(0, 0)
        rows = [source.index(row, 0, group) for row in range(source.rowCount(group))]
        indices = {source.row_record(index).path: index for index in rows}
        table.tree.setCurrentIndex(table.proxy.mapFromSource(indices[target]))
        table.tree.setFocus()
        checkbox = page.file_checkbox
        accessible = QAccessible.queryAccessibleInterface(checkbox)
        self.assertEqual(accessible.role(), QAccessible.Role.CheckBox)
        self.assertEqual(accessible.text(QAccessible.Text.Name), f"Выбрать для очистки: {target.name}")
        self.assertEqual(accessible.text(QAccessible.Text.Description), str(target))
        self.assertTrue(accessible.state().checkable)
        self.assertFalse(accessible.state().checked)
        checkbox.setFocus()
        QTest.keyClick(checkbox, Qt.Key.Key_Space)
        self.assertTrue(accessible.state().checked)
        self.assertEqual(set(source.selection.selected), {target})
        page.clear_button.click()
        self.assertFalse(accessible.state().checked)
        table.tree.setCurrentIndex(table.proxy.mapFromSource(indices[keeper]))
        self.assertTrue(accessible.state().disabled)
        self.assertFalse(accessible.state().checked)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cancel_cleanup_returns_focus_to_move_button(self) -> None:
        self.scan_cleanup_files()
        page = self.window.duplicates
        page.all_button.click()
        self.window.activateWindow()
        page.move_button.setFocus()
        self.application.processEvents()
        self.assertTrue(page.move_button.hasFocus())
        def dismiss() -> None:
            dialog = self.window.findChild(QDialog, "cleanupConfirmation")
            try:
                self.assertIsNotNone(dialog)
                self.assertEqual(dialog.focusWidget().text(), "Отмена")
            finally:
                if dialog is not None:
                    QTest.keyClick(dialog, Qt.Key.Key_Escape)
        QTimer.singleShot(0, dismiss)
        with patch("qt_ui.view_model.move_to_system_trash") as trash:
            QTest.keyClick(page.move_button, Qt.Key.Key_Space)
            QTest.qWait(20)
            self.assertTrue(page.move_button.hasFocus())
            self.assertFalse(self.model.busy)
            trash.assert_not_called()

    def test_visible_error_announces_once_without_changing_focus(self) -> None:
        focus = self.application.focusWidget()
        with (
            patch("qt_ui.widgets.QAccessible.isActive", return_value=True),
            patch("qt_ui.widgets.QAccessible.updateAccessibility") as announcement,
        ):
            self.window.show_notice("Исходный путь занят", True)
            self.window.show_notice("Исходный путь занят", True)
        events = [entry.args[0] for entry in announcement.call_args_list
                  if entry.args[0].type() == QAccessible.Event.Announcement]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].message(), "Исходный путь занят")
        self.assertIs(self.application.focusWidget(), focus)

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
        self.assertTrue(self.window.results.export_button.isEnabled())
        self.assertIn("заново просканировать", self.window.results.followup.text())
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
            window.navigate(Section.RECOVERY)
            original_window, original_model = self.window, self.model
            self.window, self.model = window, window.view_model
            try:
                self.wait_idle()
                self.assertIn("незавершённые операции: 1", window.notice_label.text())
                self.assertEqual(window.recovery.items[0].state, RecoveryState.READY)
                self.assertFalse(target.exists())

                self.assertIn(str(target), window.recovery.detail.toPlainText())
                self.assertTrue(window.recovery.restore_button.isEnabled())
                window.recovery.restore_button.click()
                self.wait_idle()
                self.assertEqual(target.read_bytes(), keeper.read_bytes())
                self.assertEqual(window.recovery.items[0].record.status, CleanupStatus.RESTORED)
            finally:
                self.window, self.model = original_window, original_model
        finally:
            window.close()
            window.deleteLater()
            self.application.processEvents()

    @unittest.skipUnless(sys.platform == "darwin", "Восстановление работает в macOS")
    def test_restore_failure_leaves_previous_report_read_only(self) -> None:
        self.scan_cleanup_files()
        snapshot = self.model.snapshot
        self.model.journal = CleanupJournal(self.root / "restore-failure")
        with patch("qt_ui.view_model.inspect_operations", side_effect=OSError("Журнал недоступен")):
            self.model.start_recovery(("synthetic-operation",))
            self.wait_idle()
        self.assertIs(self.model.snapshot, snapshot)
        self.assertFalse(self.model.cleanup_current)
        self.assertIsNone(self.window.duplicates.model.selection)
        self.assertTrue(self.window.results.export_button.isEnabled())

    def test_recovery_confirmation_dialog_is_released_after_accept_and_cancel(self) -> None:
        page = self.window.recovery
        target = self.root / "example.bin"
        record = FileRecord(
            target, target.name, "a" * 64, FileFingerprint(1, 2, 8, 0, 0, 1),
        )
        operation = JournalRecord(
            "a" * 32, "b" * 32, record, None, "2026-12-16", CleanupPhase.STAGED,
            None, None, "", None,
        )
        item = RecoveryItem(operation, self.root / "stage", RecoveryState.READY)
        requests = QSignalSpy(page.restore_requested)
        for response, expected in (
            (QMessageBox.StandardButton.Cancel, 0),
            (QMessageBox.StandardButton.Ok, 1),
            (QMessageBox.StandardButton.Cancel, 1),
        ):
            with self.subTest(response=response):
                with patch.object(QMessageBox, "exec", return_value=response):
                    page.request_restore((item,), confirm=True)
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertEqual(page.findChildren(QMessageBox), [])
                self.assertFalse(page.confirming)
                self.assertEqual(requests.count(), expected)
        self.assertEqual(requests.at(0)[0], (operation.id,))

    def test_legacy_recovery_dialogs_are_released_for_all_responses(self) -> None:
        page = self.window.recovery
        path = self.root / (STAGING_PREFIX + "a" * 32) / "example.bin"
        for response, expected in (
            (QMessageBox.StandardButton.Cancel, None),
            (QMessageBox.StandardButton.Ok, path),
        ):
            with self.subTest(response=response):
                with (
                    patch.object(QFileDialog, "exec", return_value=QDialog.DialogCode.Accepted),
                    patch.object(QFileDialog, "selectedFiles", return_value=[str(path)]),
                    patch("qt_ui.recovery_view.legacy_destination", return_value=("a" * 32, self.root / path.name)),
                    patch.object(QMessageBox, "exec", return_value=response),
                ):
                    self.assertEqual(page.choose_legacy(), expected)
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertEqual(page.findChildren(QMessageBox), [])
                self.assertEqual(page.findChildren(QFileDialog), [])

        with (
            patch.object(QFileDialog, "exec", return_value=QDialog.DialogCode.Accepted),
            patch.object(QFileDialog, "selectedFiles", return_value=[str(path)]),
            patch("qt_ui.recovery_view.legacy_destination", side_effect=OSError("Invalid path")),
            patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok),
        ):
            self.assertIsNone(page.choose_legacy())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(page.findChildren(QMessageBox), [])
        self.assertEqual(page.findChildren(QFileDialog), [])

        with patch.object(QFileDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            self.assertIsNone(page.choose_legacy())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(page.findChildren(QFileDialog), [])

    def test_journal_retry_clears_its_error_and_preserves_unrelated_notices(self) -> None:
        self.close_window()
        journal = CleanupJournal(self.root / "retry-journal")
        self.window = MainWindow(self.application, journal=journal)
        self.model = self.window.view_model
        self.window.show()
        with patch("qt_ui.view_model.inspect_operations", side_effect=OSError("Временная ошибка журнала")):
            self.window.navigate(Section.RECOVERY)
            self.wait_idle()
        self.assertIn("Временная ошибка журнала", self.window.notice_label.text())
        self.assertIn("Временная ошибка журнала", self.window.recovery.availability.text())

        self.window.recovery.refresh_button.click()
        self.wait_idle()
        self.assertTrue(self.window.recovery.loaded)
        self.assertEqual(self.window.recovery.refresh_error, "")
        self.assertEqual(self.window.notice_label.text(), "")
        self.assertTrue(self.window.notice_label.isHidden())
        self.window.show_copy_notice("Путь скопирован.")
        self.assertEqual(self.window.notice_label.text(), "Путь скопирован.")

        note = "Не удалось сохранить отчёт."
        self.window.show_notice(note, True)
        with patch("qt_ui.view_model.inspect_operations", side_effect=OSError("Временная ошибка журнала")):
            self.window.recovery.refresh_button.click()
            self.wait_idle()
        self.assertEqual(self.window.notice_label.text(), note)
        self.assertIn("Временная ошибка журнала", self.window.recovery.availability.text())

        self.window.recovery.refresh_button.click()
        self.wait_idle()
        self.assertEqual(self.window.notice_label.text(), note)
        self.assertEqual(self.window.recovery.refresh_error, "")

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_bulk_selection_includes_hidden_groups_and_preserves_each_keeper(self) -> None:
        for folder in ("alpha", "beta"):
            for name in ("copy-1", "copy-2", "copy-3"):
                self.write_file(f"input/{folder}/{name}.bin", folder.encode())
        self.add_roots((self.root / "input",))
        self.model.start_scan()
        self.wait_idle()
        page = self.window.duplicates
        table = page.table
        table.search.setText("alpha")
        table.apply_search()
        self.assertEqual(table.proxy.rowCount(), 1)
        page.selection_button.click()
        page.all_button.click()
        plan = page.model.selection.plan()
        self.assertEqual(len(plan.items), 4)
        self.assertEqual({item.keeper.path.parent.name for item in plan.items}, {"alpha", "beta"})
        self.assertEqual(len({item.keeper.path for item in plan.items}), 2)
        self.assertFalse({item.keeper.path for item in plan.items} & {item.target.path for item in plan.items})
        page.clear_button.click()
        self.assertEqual(page.model.selection.plan().items, ())
        self.assertFalse(page.move_button.isEnabled())

    def test_search_supports_cyrillic_paths_and_literal_characters(self) -> None:
        self.write_file("Папка/первый.bin", b"same")
        self.write_file("other/second.bin", b"same")
        self.add_roots((self.root,))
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
        self.assertEqual(proxy.rowCount(), 1)
        parent = proxy.index(0, 0)
        self.assertEqual(proxy.rowCount(parent), 0)
        self.assertTrue(proxy.hasChildren(parent))
        self.assertTrue(proxy.canFetchMore(parent))
        proxy.fetchMore(parent)
        self.assertEqual(proxy.rowCount(parent), table.model.child_fetch_size)
        self.assertTrue(proxy.canFetchMore(parent))
        proxy.fetchMore(parent)
        self.assertEqual(proxy.rowCount(parent), 2000)
        self.assertFalse(proxy.canFetchMore(parent))

    def test_sorted_groups_keep_order_after_group_reset_and_filter(self) -> None:
        source = ResultTreeModel()
        proxy = ResultFilterModel()
        proxy.setSourceModel(source)
        proxy.setDynamicSortFilter(False)
        first = TableRow("Zulu", "", 20)
        second = TableRow("alpha", "", 3)
        source.set_groups((RowGroup(first, search_text="zulu"), RowGroup(second, search_text="alpha")))
        proxy.sort(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(proxy.data(proxy.index(0, 0), SORT_ROLE), "alpha")
        proxy.set_query("ZULU")
        self.assertEqual(proxy.rowCount(), 1)
        self.assertEqual(proxy.data(proxy.index(0, 0), SORT_ROLE), "Zulu")
        proxy.set_query("")
        self.assertEqual(proxy.rowCount(), 2)
        self.assertEqual(proxy.data(proxy.index(0, 0), SORT_ROLE), "alpha")
        proxy.sort(2, Qt.SortOrder.AscendingOrder)
        self.assertEqual(proxy.data(proxy.index(0, 2), SORT_ROLE), 3)
        source.set_groups((RowGroup(TableRow("Beta", "", 30)), RowGroup(TableRow("Gamma", "", 1))))
        self.assertEqual(proxy.data(proxy.index(0, 2), SORT_ROLE), 1)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_bulk_check_changes_do_not_resort_and_keeper_reason_does(self) -> None:
        keeper, target, other = self.scan_cleanup_files()
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        proxy.sort(6, Qt.SortOrder.AscendingOrder)
        parent = proxy.index(0, 0)
        self.assertEqual(source.row_record(proxy.mapToSource(
            proxy.index(proxy.rowCount(parent) - 1, 0, parent)
        )).path, keeper)
        layout_changes = QSignalSpy(proxy.layoutChanged)
        page.select_all()
        self.assertEqual(len(source.selection.selected), 2)
        self.assertEqual(layout_changes.count(), 0)
        page.clear_selection()
        self.assertEqual(layout_changes.count(), 0)
        group = source.index(0, 0)
        replacement = next(
            source.row_record(source.index(position, 0, group))
            for position in range(source.rowCount(group))
            if source.row_record(source.index(position, 0, group)).path == target
        )
        source.selection.set_keeper(replacement)
        source.refresh_groups(((replacement.size, replacement.sha256),))
        parent = proxy.index(0, 0)
        self.assertEqual(source.row_record(proxy.mapToSource(
            proxy.index(proxy.rowCount(parent) - 1, 0, parent)
        )).path, target)
        page.select_all()
        self.assertEqual(set(source.selection.selected), {keeper, other})

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_invalidate_cleanup_keeps_report_without_per_group_notifications(self) -> None:
        keeper, target, other = self.scan_cleanup_files()
        page = self.window.duplicates
        source = page.model
        snapshot = self.model.snapshot
        groups = source.groups
        parent = source.index(0, 0)
        child = next(
            source.index(position, 0, parent)
            for position in range(source.rowCount(parent))
            if source.row_record(source.index(position, 0, parent)).path == target
        )
        page.select_all()
        self.assertEqual(source.data(child, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        changes = QSignalSpy(source.dataChanged)
        page.invalidate()
        self.assertEqual(changes.count(), 0)
        self.assertIs(source.groups, groups)
        self.assertIsNone(source.selection)
        self.assertIsNone(source.data(child, Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(source.flags(child) & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertFalse(page.move_button.isEnabled())
        self.assertFalse(page.all_button.isEnabled())
        self.assertFalse(source.positions)
        page.set_snapshot(snapshot)
        self.assertTrue(source.positions)
        page.select_all()
        self.assertEqual(set(source.selection.selected), {target, other})

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_large_duplicate_group_defers_children_but_preserves_full_selection_and_sort(self) -> None:
        report = synthetic_report(2048, "onegroup")
        snapshot = prepare_report(report, Event())
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(snapshot)
        self.wait_duplicate_operation()
        group = source.index(0, 0)
        self.assertEqual(source.rowCount(group), 0)
        self.assertTrue(source.canFetchMore(group))
        self.assertTrue(source.hasChildren(group))
        self.assertFalse(source.index(0, 0, group).isValid())
        self.assertEqual(len(source.groups[0].children), 2048)
        proxy.set_query("00002047.bin")
        self.assertEqual(proxy.rowCount(), 1)
        parent = proxy.index(0, 0)
        self.assertTrue(proxy.hasChildren(parent))
        self.assertTrue(proxy.canFetchMore(parent))
        page.select_all()
        self.wait_duplicate_operation()
        self.assertEqual(len(source.selection.selected), 2047)
        self.assertEqual(len(source.selection.plan().items), 2047)
        proxy.sort(0, Qt.SortOrder.DescendingOrder)
        parent = proxy.index(0, 0)
        proxy.fetchMore(parent)
        self.assertFalse(proxy.canFetchMore(parent))
        self.assertTrue(source.canFetchMore(group))
        visible = proxy.files_per_page
        self.assertEqual(source.rowCount(group), visible)
        self.assertEqual(proxy.rowCount(parent), visible)
        first = proxy.mapToSource(proxy.index(0, 0, parent))
        self.assertEqual(source.row_record(first), report.inventory[-1])
        self.assertEqual(source.data(first, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        page.clear_selection()
        self.assertEqual(source.data(first, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)

        proxy.show_files(parent, len(report.inventory) - visible)
        self.assertEqual(source.rowCount(group), visible)
        last = proxy.mapToSource(proxy.index(visible - 1, 0, parent))
        self.assertEqual(source.row_record(last), report.inventory[0])
        self.assertFalse(source.flags(last) & Qt.ItemFlag.ItemIsUserCheckable)
        proxy.set_query("")
        self.assertEqual(proxy.rowCount(proxy.index(0, 0)), visible)
        page.invalidate()
        self.assertFalse(page.move_button.isEnabled())
        self.assertFalse(source.flags(last) & Qt.ItemFlag.ItemIsUserCheckable)
        source.set_groups(())
        self.assertFalse(source.hasChildren())
        page.set_snapshot(snapshot)
        self.wait_duplicate_operation()
        self.assertTrue(source.canFetchMore(source.index(0, 0)))

    def test_repeated_lazy_sort_preserves_multiple_indexes_and_all_rows(self) -> None:
        source = ResultTreeModel()
        source.deferred_child_threshold = 16
        source.child_fetch_size = 16
        children = tuple(TableRow(f"file-{number:04d}", f"/{number}", number)
                         for number in range(129))
        source.set_groups((RowGroup(TableRow("Group", "/", 1), children),))
        parent = source.index(0, 0)
        source.fetchMore(parent)
        anchors = [QPersistentModelIndex(source.index(number, 0, parent))
                   for number in (1, 7, 14)]
        names = [source.row_data(index).name for index in anchors]
        for direction in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder,
                          Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
            source.sort(0, direction)
            parent = source.index(0, 0)
            self.assertEqual([source.row_data(index).name for index in anchors], names)
            source.fetchMore(parent)
            visible = [source.row_data(source.index(number, 0, parent)).name
                       for number in range(source.rowCount(parent))]
            self.assertEqual(len(visible), len(set(visible)))
            self.assertEqual(visible, sorted(visible, reverse=direction == Qt.SortOrder.DescendingOrder))
        source.fetch_remaining(parent)
        visible = [source.row_data(source.index(number, 0, parent)).name
                   for number in range(source.rowCount(parent))]
        self.assertEqual(visible, [child.name for child in children])
        self.assertEqual([source.row_data(index).name for index in anchors], names)
        self.assertFalse(source.canFetchMore(parent))

    def test_child_sort_key_failure_preserves_persistent_file_identity(self) -> None:
        source = ResultTreeModel()
        children = (TableRow("Zulu", "/zulu", 1), TableRow("Alpha", "/alpha", 2))
        source.set_groups((RowGroup(TableRow("Group", "/", 1), children),))
        parent = source.index(0, 0)
        persistent = QPersistentModelIndex(source.index(0, 0, parent))
        previous_spec = source.sort_spec
        original = source.normalized_sort_value
        before = QSignalSpy(source.layoutAboutToBeChanged)
        after = QSignalSpy(source.layoutChanged)

        def failing_key(record, column):
            if record.name == "Alpha":
                raise ValueError("child sort key")
            return original(record, column)

        with patch.object(source, "normalized_sort_value", side_effect=failing_key):
            with self.assertRaisesRegex(ValueError, "child sort key"):
                source.sort(0, Qt.SortOrder.AscendingOrder)

        self.assertEqual(before.count(), after.count())
        self.assertEqual(source.sort_spec, previous_spec)
        self.assertTrue(persistent.isValid())
        self.assertEqual(source.row_data(persistent).name, "Zulu")
        source.sort(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(source.row_data(persistent).name, "Zulu")
        self.assertEqual(persistent.row(), 1)

    def test_sort_key_failure_preserves_layout_and_persistent_indexes(self) -> None:
        source = ResultTreeModel()
        source.set_groups((
            RowGroup(TableRow("Zulu", "/zulu", 1), ()),
            RowGroup(TableRow("Alpha", "/alpha", 2), ()),
        ))
        persistent = QPersistentModelIndex(source.index(0, 0))
        previous_spec = source.sort_spec
        previous_order = list(source._group_order)
        before = QSignalSpy(source.layoutAboutToBeChanged)
        after = QSignalSpy(source.layoutChanged)

        with patch.object(source, "normalized_sort_value", side_effect=ValueError("sort key")):
            with self.assertRaisesRegex(ValueError, "sort key"):
                source.sort(0, Qt.SortOrder.AscendingOrder)

        self.assertEqual(before.count(), 0)
        self.assertEqual(after.count(), 0)
        self.assertEqual(source.sort_spec, previous_spec)
        self.assertEqual(source._group_order, previous_order)
        self.assertFalse(source._sorting)
        self.assertEqual(source.row_data(persistent).name, "Zulu")

        source.sort(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(source.row_data(source.index(0, 0)).name, "Alpha")
        self.assertEqual(source.row_data(persistent).name, "Zulu")
        self.assertEqual(persistent.row(), 1)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_persistent_remap_failure_leaves_selected_file_and_plan_unchanged(self) -> None:
        report = synthetic_report(6, "pairs")
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(prepare_report(report, Event()))
        parent = proxy.index(0, 0)
        child = proxy.index(1, 0, parent)
        selected = QPersistentModelIndex(child)
        source_index = QPersistentModelIndex(proxy.mapToSource(child))
        page.table.tree.setCurrentIndex(child)
        self.assertTrue(proxy.setData(child, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        plan = source.selection.plan()
        original_spec = source.sort_spec
        native_remap = source.changePersistentIndexList
        original_record = source.row_record(source_index)
        self.assertEqual(original_record, plan.items[0].target)
        direction = Qt.SortOrder.DescendingOrder

        for remapped in (False, True):
            with self.subTest(remapped=remapped):
                before = QSignalSpy(source.layoutAboutToBeChanged)
                after = QSignalSpy(source.layoutChanged)

                def failing_remap(old_indexes, new_indexes):
                    if remapped:
                        native_remap(old_indexes, new_indexes)
                    raise RuntimeError("persistent remap")

                with patch.object(source, "changePersistentIndexList", side_effect=failing_remap):
                    with self.assertRaisesRegex(RuntimeError, "persistent remap"):
                        source.sort(0, direction)

                self.assertEqual((before.count(), after.count()), (1, 1))
                self.assertEqual(source.sort_spec, original_spec)
                self.assertTrue(source_index.isValid() and selected.isValid())
                self.assertEqual(proxy.mapToSource(selected), source_index)
                self.assertEqual(source.row_record(source_index), original_record)
                self.assertEqual(page.table.tree.currentIndex(), selected)
                self.assertEqual(proxy.data(selected, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
                self.assertEqual(source.selection.plan(), plan)

        proxy.sort(0, direction)
        self.assertEqual(selected.parent().row(), 2)
        self.assertEqual(source.row_record(proxy.mapToSource(selected)), original_record)
        self.assertEqual(source.selection.plan(), plan)
        validate_plan(report, source.selection.plan())

    def test_deferred_page_preparation_failure_leaves_row_signals_balanced(self) -> None:
        class FailingRanks(list):
            def copy(self):
                raise MemoryError("rank preparation")

        source = ResultTreeModel()
        source.deferred_child_threshold = 2
        source.child_fetch_size = 2
        children = tuple(TableRow(f"file-{position}", "/synthetic", position) for position in range(6))
        source.set_groups((RowGroup(TableRow("group", "/synthetic", 1), children),))
        parent = source.index(0, 0)
        source.fetchMore(parent)
        pinned = QPersistentModelIndex(source.index(0, 0, parent))
        page = source._deferred_groups[0]
        inserted = QSignalSpy(source.rowsInserted)
        inserting = QSignalSpy(source.rowsAboutToBeInserted)
        removed = QSignalSpy(source.rowsRemoved)
        removing = QSignalSpy(source.rowsAboutToBeRemoved)
        availability = QSignalSpy(source.child_availability_changed)

        page.ranks = FailingRanks(page.ranks)
        with self.assertRaisesRegex(MemoryError, "rank preparation"):
            source.fetchMore(parent)
        with self.assertRaisesRegex(MemoryError, "rank preparation"):
            source._replace_page(parent, page, [2, 3], set())
        self.assertEqual((inserting.count(), inserted.count(), removing.count(), removed.count()), (0, 0, 0, 0))
        self.assertEqual(availability.count(), 1)
        self.assertEqual(source.rowCount(parent), 2)
        self.assertEqual(source.row_data(pinned), children[0])

        page.ranks = list(page.ranks)
        source.fetchMore(parent)
        self.assertEqual((inserting.count(), inserted.count()), (1, 1))
        self.assertEqual(source.rowCount(parent), 4)
        self.assertEqual(source.row_data(pinned), children[0])

    def test_sort_replacement_can_resume_after_a_completed_removal(self) -> None:
        source = ResultTreeModel()
        source.deferred_child_threshold = 2
        source.child_fetch_size = 2
        children = tuple(TableRow(f"file-{position}", "/synthetic", position) for position in range(6))
        source.set_groups((RowGroup(TableRow("group", "/synthetic", 1), children),))
        parent = source.index(0, 0)
        source.fetchMore(parent)
        pinned = QPersistentModelIndex(source.index(0, 0, parent))
        before = QSignalSpy(source.layoutAboutToBeChanged)
        after = QSignalSpy(source.layoutChanged)
        removing = QSignalSpy(source.rowsAboutToBeRemoved)
        removed = QSignalSpy(source.rowsRemoved)
        inserting = QSignalSpy(source.rowsAboutToBeInserted)
        availability = QSignalSpy(source.child_availability_changed)

        with patch.object(source, "_insert_ranks", side_effect=MemoryError("rank insertion")):
            with self.assertRaisesRegex(MemoryError, "rank insertion"):
                source.sort(0, Qt.SortOrder.DescendingOrder)

        self.assertEqual((before.count(), after.count(), removing.count(), removed.count()), (1, 1, 1, 1))
        self.assertEqual((inserting.count(), availability.count()), (0, 1))
        self.assertEqual(source.rowCount(parent), 1)
        self.assertEqual(source.row_data(pinned), children[0])
        self.assertTrue(source.canFetchMore(parent))
        source.fetchMore(parent)
        self.assertEqual([source.row_data(source.index(row, 0, parent)) for row in range(3)],
                         [children[5], children[4], children[0]])
        self.assertEqual(source.row_data(pinned), children[0])

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_large_group_sort_keeps_global_order_and_preserves_selection(self) -> None:
        report = synthetic_report(4096, "onegroup")
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(prepare_report(report, Event()))
        self.wait_duplicate_operation()
        ascending = Qt.SortOrder.AscendingOrder
        descending = Qt.SortOrder.DescendingOrder

        def records():
            parent = proxy.index(0, 0)
            return [source.row_record(proxy.mapToSource(proxy.index(row, 0, parent)))
                    for row in range(proxy.rowCount(parent))]

        parent = proxy.index(0, 0)
        proxy.fetchMore(parent)
        selected = QPersistentModelIndex(proxy.index(100, 0, parent))
        source_selected = QPersistentModelIndex(proxy.mapToSource(selected))
        source_location = QPersistentModelIndex(proxy.mapToSource(proxy.index(100, 1, parent)))
        record = report.inventory[100]
        view = page.table.tree
        view.setCurrentIndex(source_index := proxy.mapFromSource(source_selected))
        self.assertTrue(view.selectionModel().isSelected(source_index))
        self.assertTrue(proxy.setData(source_index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        plan = source.selection.plan()
        self.assertEqual(len(plan.items), 1)
        self.assertEqual(plan.items[0].target, record)
        self.assertEqual(plan.items[0].keeper, report.inventory[0])

        proxy.sort(0, descending)
        parent = proxy.index(0, 0)
        ordered = list(reversed(report.inventory))
        visible = proxy.files_per_page
        self.assertTrue(source.canFetchMore(proxy.mapToSource(parent)))
        self.assertEqual(records(), [*ordered[:visible], record])
        self.assertEqual(view.currentIndex(), selected)
        self.assertTrue(view.selectionModel().isSelected(selected))
        self.assertEqual(proxy.mapToSource(selected), source_selected)
        self.assertEqual(source.row_record(source_selected), record)
        self.assertEqual(source.row_data(source_location).record, record)
        self.assertEqual(proxy.data(selected, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)

        proxy.sort(1, ascending)
        by_location = [row.record for row in sorted(source.groups[0].children, key=lambda row: row.location.casefold())]
        self.assertEqual(records(), by_location[:visible])
        self.assertEqual(proxy.mapToSource(selected), source_selected)
        self.assertEqual(source.row_data(source_location).record, record)
        self.assertEqual(source_location.column(), 1)
        self.assertEqual(view.currentIndex(), selected)
        self.assertEqual(proxy.data(selected, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)

        proxy.set_query("not present")
        self.assertEqual(proxy.rowCount(), 0)
        self.assertFalse(selected.isValid())
        self.assertEqual(source.row_record(source_selected), record)
        proxy.set_query("00004095.bin")
        self.assertEqual(records(), by_location[:visible])
        self.assertEqual(proxy.mapToSource(proxy.mapFromSource(source_selected)), source_selected)
        self.assertEqual(source.selection.plan(), plan)
        validate_plan(report, source.selection.plan())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_large_group_reason_change_keeps_partial_loading_and_keeper_policy(self) -> None:
        report = synthetic_report(2048, "onegroup")
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(prepare_report(report, Event()))
        self.wait_duplicate_operation()
        proxy.sort(6, Qt.SortOrder.AscendingOrder)
        parent = proxy.index(0, 0)
        proxy.fetchMore(parent)
        pinned = QPersistentModelIndex(proxy.index(0, 0, parent))
        replacement = source.row_record(proxy.mapToSource(pinned))
        self.assertNotEqual(replacement, report.inventory[0])
        page.select_all()
        self.wait_duplicate_operation()
        source.selection.set_keeper(replacement)
        source.refresh_groups(((replacement.size, replacement.sha256),))
        parent = proxy.index(0, 0)
        self.assertTrue(source.canFetchMore(proxy.mapToSource(parent)))
        self.assertEqual(proxy.rowCount(parent), proxy.files_per_page + 1)
        self.assertEqual(pinned.row(), proxy.files_per_page)
        self.assertEqual(source.row_record(proxy.mapToSource(pinned)), replacement)
        self.assertFalse(proxy.flags(pinned) & Qt.ItemFlag.ItemIsUserCheckable)
        proxy.show_files(parent, len(report.inventory) - proxy.files_per_page)
        self.assertEqual(pinned.row(), proxy.files_per_page - 1)
        self.assertEqual(source.row_record(proxy.mapToSource(pinned)), replacement)
        page.select_all()
        self.wait_duplicate_operation()
        self.assertEqual(len(source.selection.selected), 2047)
        self.assertNotIn(replacement.path, source.selection.selected)
        self.assertIn(report.inventory[0].path, source.selection.selected)
        validate_plan(report, source.selection.plan())

    def test_result_table_filter_is_shown_only_as_a_child(self) -> None:
        shown_as_window = []

        class FilterVisibility(QObject):
            def eventFilter(self, watched, event):
                if (event.type() == QEvent.Type.Show and isinstance(watched, QComboBox)
                        and watched.accessibleName() == "Фильтр групп дубликатов"):
                    shown_as_window.append(watched.isWindow())
                return False

        observer = FilterVisibility()
        self.application.installEventFilter(observer)
        try:
            table = ResultTable(self.window.theme, filters=True, archives=True)
            self.addCleanup(table.deleteLater)
            self.addCleanup(table.close)
            table.show()
            self.assertTrue(table.filter.isVisibleTo(table))
            self.assertTrue(table.archive_button.isVisibleTo(table))
            self.assertEqual(shown_as_window, [False])
        finally:
            self.application.removeEventFilter(observer)

    def test_indexed_group_names_preserve_casefolded_stable_sort_order(self) -> None:
        report = synthetic_report(6, "pairs")
        names = {0: "ß.bin", 2: "SS.bin", 4: "a.bin"}
        records = tuple(replace(record, name=names[position]) if position in names else record
                        for position, record in enumerate(report.inventory))
        report = replace(report, inventory=records)
        with patch("qt_ui.presentation.INDEXED_DUPLICATE_LIMIT", 0):
            snapshot = prepare_report(report, Event())
        model = ResultTreeModel()
        model.set_groups(snapshot.duplicates)
        for order, expected in (
            (Qt.SortOrder.AscendingOrder, ("a.bin", "ß.bin", "SS.bin")),
            (Qt.SortOrder.DescendingOrder, ("ß.bin", "SS.bin", "a.bin")),
        ):
            with self.subTest(order=order):
                model.sort(0, order)
                self.assertEqual(tuple(model.group_at(row).summary.name for row in range(3)), expected)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_sorting_groups_preserves_persistent_parent_and_child_and_cleanup_updates(self) -> None:
        report = synthetic_report(512, "pairs")
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(prepare_report(report, Event()))
        proxy.sort(0, Qt.SortOrder.AscendingOrder)
        parent = QPersistentModelIndex(proxy.index(0, 0))
        child = QPersistentModelIndex(proxy.index(1, 0, parent))
        record = source.row_record(proxy.mapToSource(child))
        page.table.tree.expand(parent)
        page.table.tree.setCurrentIndex(child)
        self.assertTrue(proxy.setData(child, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        proxy.sort(0, Qt.SortOrder.DescendingOrder)
        self.assertEqual(proxy.page, 255 // proxy.groups_per_page)
        self.assertEqual(proxy.mapToSource(parent).row(), 255)
        self.assertLess(parent.row(), proxy.groups_per_page)
        self.assertEqual(child.parent(), parent)
        self.assertEqual(source.row_record(proxy.mapToSource(child)), record)
        self.assertTrue(page.table.tree.isExpanded(parent))
        self.assertEqual(page.table.tree.currentIndex(), child)
        self.assertEqual(proxy.data(child, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)

        changes = QSignalSpy(source.dataChanged)
        page.clear_selection()
        refreshed = [event for index in range(changes.count()) if (event := changes.at(index))[0].isValid()]
        group_parent = proxy.mapToSource(parent)
        self.assertTrue(any(event[0].parent() == group_parent for event in refreshed))
        self.assertEqual(proxy.data(child, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)
        page.select_all()
        validate_plan(report, source.selection.plan())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_load_more_button_reaches_nonfinal_large_group_without_changing_selection(self) -> None:
        report = synthetic_report(4096, "onegroup")
        original = report.exact_duplicates[0]
        members = report.inventory[:-2]
        other_digest = "1" * 64
        others = tuple(replace(record, sha256=other_digest) for record in report.inventory[-2:])
        groups = (
            replace(original, files=tuple(record.file for record in members),
                    distinct_file_identities=len(members), possible_local_bytes=(len(members) - 1) * 64),
            replace(original, sha256=other_digest, files=tuple(record.file for record in others),
                    distinct_file_identities=2, possible_local_bytes=64),
        )
        report = replace(report, inventory=(*members, *others), exact_duplicates=groups)
        self.window.results.set_snapshot(prepare_report(report, Event()), cleanup_enabled=True)
        self.wait_duplicate_operation()
        self.window.navigate(Section.RESULTS)
        page = self.window.duplicates
        table = page.table
        self.window.results.tabs.setCurrentWidget(page)
        self.application.processEvents()
        proxy = table.proxy
        parent = proxy.index(0, 0)
        self.assertEqual(proxy.rowCount(), 2)
        self.assertTrue(proxy.canFetchMore(parent))
        table.tree.setCurrentIndex(parent)
        self.assertTrue(table.load_more_button.isVisible())
        table.load_more_button.click()
        self.application.processEvents()
        loaded = proxy.rowCount(parent)
        self.assertGreater(loaded, 0)
        self.assertLess(loaded, len(members))
        self.assertTrue(table.tree.isExpanded(parent))
        page.select_all()
        self.wait_duplicate_operation()
        selected = dict(page.model.selection.selected)
        self.assertEqual(len(selected), 4094)
        seen = []
        while True:
            count = proxy.rowCount(parent)
            self.assertLessEqual(count, proxy.files_per_page)
            seen.extend(page.model.row_record(proxy.mapToSource(proxy.index(row, 0, parent)))
                        for row in range(count))
            if not table.load_more_button.isVisible():
                break
            self.assertTrue(table.load_more_button.isEnabled())
            table.load_more_button.click()
            self.application.processEvents()
        self.assertEqual(seen, list(members))
        table.file_page.setValue(1)
        self.assertEqual(page.model.row_record(proxy.mapToSource(proxy.index(0, 0, parent))), members[0])
        table.file_page.setValue(table.file_page.maximum())
        self.assertEqual(page.model.selection.selected, selected)
        last = proxy.mapToSource(proxy.index(proxy.rowCount(parent) - 1, 0, parent))
        self.assertEqual(page.model.row_record(last), members[-1])
        self.assertEqual(page.model.data(last, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        page.clear_selection()
        self.assertFalse(page.move_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_duplicate_group_pages_cover_sorted_and_filtered_report(self) -> None:
        report = synthetic_report(1000, "pairs")
        page = self.window.duplicates
        source, proxy = page.model, page.table.proxy
        page.set_snapshot(prepare_report(report, Event()))
        page.select_all()
        plan = source.selection.plan()
        self.assertEqual(len(plan.items), 500)

        for column, order in ((0, Qt.SortOrder.DescendingOrder), (1, Qt.SortOrder.AscendingOrder)):
            proxy.sort(column, order)
            self.assertEqual([proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount())],
                             list(range(proxy.page_start, proxy.page_start + proxy.rowCount())))
            observed = set()
            for number in range(proxy.page_count):
                page.table.group_page.setValue(number + 1)
                rows = [proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount())]
                self.assertEqual(rows, list(range(proxy.page_start, proxy.page_start + len(rows))))
                self.assertLessEqual(len(rows), proxy.groups_per_page)
                observed.update(rows)
            self.assertEqual(observed, set(range(500)))

        page.table.group_page.setValue(1)
        hidden = report.inventory[-1]
        proxy.set_query(hidden.path.name)
        self.assertEqual(proxy.match_count, 1)
        parent = proxy.index(0, 0)
        child = proxy.index(1, 0, parent)
        self.assertEqual(source.row_record(proxy.mapToSource(child)), hidden)
        self.assertTrue(proxy.setData(child, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole))
        proxy.set_query("")
        self.assertEqual(proxy.match_count, 500)
        updated = source.selection.plan()
        self.assertEqual({item.target.path for item in updated.items},
                         {item.target.path for item in plan.items} - {hidden.path})
        validate_plan(report, updated)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_snapshot_publishes_rows_with_matching_selection_and_discards_replaced_work(self) -> None:
        page = self.window.duplicates
        page.background_threshold = 4
        outdated = synthetic_report(20, "pairs")
        replacement = synthetic_report(12, "onegroup")
        started, release = Event(), Event()
        create = CleanupSelection.__init__

        def delayed_create(selection, report, mode, *, cancel=None, index=None):
            if report is outdated:
                started.set()
                release.wait(5)
            create(selection, report, mode, cancel=cancel, index=index)

        notifications = []

        def observe():
            selection = page.model.selection
            notifications.append((len(page.model.groups), len(selection.groups) if selection is not None else 0))

        page.model.modelReset.connect(observe)
        with patch.object(CleanupSelection, "__init__", delayed_create):
            page.set_snapshot(prepare_report(outdated, Event()))
            self.wait_started(started)
            try:
                self.assertFalse(page.model.groups)
                self.assertIsNone(page.model.selection)
                page.set_snapshot(prepare_report(replacement, Event()))
                self.assertFalse(page.model.groups)
            finally:
                release.set()
            self.wait_duplicate_operation()

        self.assertIs(page.report, replacement)
        self.assertEqual(notifications, [(1, 1)])
        self.assertEqual(len(page.model.selection.groups), 1)
        self.assertEqual(page.table.proxy.match_count, 1)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cancelled_snapshot_retains_read_only_results_and_can_retry(self) -> None:
        page = self.window.duplicates
        page.background_threshold = 4
        report = synthetic_report(20, "pairs")
        started, release = Event(), Event()
        create = CleanupSelection.__init__

        def delayed_create(selection, current, mode, *, cancel=None, index=None):
            started.set()
            release.wait(5)
            create(selection, current, mode, cancel=cancel, index=index)

        with patch.object(CleanupSelection, "__init__", delayed_create):
            page.set_snapshot(prepare_report(report, Event()))
            self.wait_started(started)
            try:
                page.cancel_operation()
                self.assertEqual(len(page.model.groups), 10)
                self.assertIsNone(page.model.selection)
                self.assertFalse(page.move_button.isEnabled())
                self.assertTrue(page.mode_combo.isEnabled())
            finally:
                release.set()
            self.wait_duplicate_operation()

        page.mode_combo.setCurrentIndex(1)
        self.wait_duplicate_operation()
        self.assertEqual(len(page.model.selection.groups), 10)
        self.assertEqual(page.model.selection.mode, page.cleanup_mode())
        self.assertIs(page.report, report)

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cancelled_bulk_selection_cannot_update_replacement_report(self) -> None:
        page = self.window.duplicates
        page.background_threshold = 4
        report = synthetic_report(20, "pairs")
        page.set_snapshot(prepare_report(report, Event()))
        self.wait_duplicate_operation()
        selection = page.model.selection
        page.table.proxy.set_query("not found")
        started, release = Event(), Event()
        select_extras = CleanupSelection.select_extras

        def delayed_select(candidate, *, cancel):
            started.set()
            release.wait(5)
            select_extras(candidate, cancel=cancel)

        with patch.object(CleanupSelection, "select_extras", delayed_select):
            page.select_all()
            self.wait_started(started)
            try:
                self.assertFalse(page.move_button.isEnabled())
                self.assertFalse(selection.selected)
                page.cancel_operation()
                replacement = synthetic_report(2, "pairs")
                page.set_snapshot(prepare_report(replacement, Event()))
            finally:
                release.set()
            self.wait_duplicate_operation()

        self.assertIs(page.report, replacement)
        self.assertFalse(selection.selected)
        self.assertFalse(page.model.selection.selected)
        self.assertEqual(len(page.model.selection.groups), 1)
        self.assertFalse(page.move_button.isEnabled())

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_confirmation_pages_include_last_item_without_changing_plan(self) -> None:
        page = self.window.duplicates
        report = synthetic_report(260, "onegroup")
        page.set_snapshot(prepare_report(report, Event()))
        page.select_all()
        plan = page.model.selection.plan()
        displayed = []
        requested = []
        page.cleanup_requested.connect(requested.append)

        def reject(dialog):
            picker = dialog.findChild(QSpinBox)
            content = dialog.findChild(QPlainTextEdit)
            displayed.append(content.toPlainText())
            picker.setValue(picker.maximum())
            displayed.append(content.toPlainText())
            return QDialog.DialogCode.Rejected

        with patch.object(QDialog, "exec", reject):
            page.preview()

        self.assertIn(str(plan.items[0].target.path), displayed[0])
        self.assertIn(str(plan.items[-1].target.path), displayed[-1])
        self.assertEqual(page.model.selection.plan(), plan)
        self.assertEqual(requested, [])

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_cleanup_confirmation_blocks_parent_and_escape_rejects(self) -> None:
        page = self.window.duplicates
        report = synthetic_report(20, "pairs")
        self.window.results.set_snapshot(prepare_report(report, Event()), cleanup_enabled=True)
        self.window.navigate(Section.RESULTS)
        page.select_all()
        requested = []
        observed = []
        page.cleanup_requested.connect(requested.append)
        parent_enabled = self.window.centralWidget().isEnabled()
        action_enabled = self.window.new_action.isEnabled()

        def respond():
            dialog = self.window.findChild(QDialog, "cleanupConfirmation")
            if dialog is None:
                return
            observed.extend((dialog.isVisible(), self.window.centralWidget().isEnabled(),
                             self.window.new_action.isEnabled()))
            QTimer.singleShot(1000, dialog, dialog.reject)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            observed.append(dialog.isVisible())

        QTimer.singleShot(0, respond)
        page.preview()

        self.assertEqual(observed, [True, False, False, False])
        self.assertEqual(self.window.centralWidget().isEnabled(), parent_enabled)
        self.assertEqual(self.window.new_action.isEnabled(), action_enabled)
        self.assertEqual(requested, [])

    @unittest.skipUnless(sys.platform == "darwin", "Очистка работает в macOS")
    def test_report_index_shares_scanned_records_across_view_cleanup_and_mode(self) -> None:
        first = self.write_file("indexed/retained.dat", b"identical payload")
        second = self.write_file("indexed/replacement.dat", b"identical payload")
        third = self.write_file("indexed/target.dat", b"identical payload")
        os.utime(first, (100, 100))
        os.utime(second, (200, 200))
        os.utime(third, (300, 300))
        report = scan_folders([first.parent], Event())
        plain = prepare_report(report, Event())
        with patch("qt_ui.presentation.INDEXED_DUPLICATE_LIMIT", 0):
            snapshot = prepare_report(report, Event())
        index = snapshot.duplicate_index
        self.assertIsNotNone(index)
        self.assertTrue(index.members(0).readonly)
        self.assertEqual(snapshot.duplicates[0].search_text, plain.duplicates[0].search_text)
        self.assertEqual(tuple(snapshot.duplicates[0].children), plain.duplicates[0].children)
        page = self.window.duplicates
        page.background_threshold = 1
        self.window.results.set_snapshot(snapshot, cleanup_enabled=True)
        self.wait_duplicate_operation()
        selection = page.model.selection
        self.assertIs(selection.index, index)
        candidate = next(record for record in report.inventory if record.path == second)
        target = next(record for record in report.inventory if record.path == third)
        page.table.proxy.set_query(second.name)
        self.assertEqual(page.table.proxy.match_count, 1)
        selection.set_keeper(candidate)
        self.assertFalse(selection.can_select(candidate))
        self.assertFalse(selection.can_select(replace(target)))
        page.select_all()
        self.wait_duplicate_operation()
        plan = selection.plan()
        self.assertEqual({item.target.path for item in plan.items}, {first, third})
        self.assertTrue(all(item.keeper is candidate for item in plan.items))
        validate_plan(report, plan)
        page.mode_combo.setCurrentIndex(1)
        self.wait_duplicate_operation()
        self.assertIs(page.model.selection.index, index)
        self.assertIs(page.model.selection.keeper_for(target), plan.items[0].target)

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
        opened = []

        def inspect(dialog: QDialog) -> None:
            opened.append(dialog.windowTitle())
            page = dialog.findChild(ArchivesPage)
            self.assertIsNotNone(page)
            for position, expected in enumerate((1, 2, 1, 1)):
                page.tabs.setCurrentIndex(position)
                self.assertEqual(page.table.model.rowCount(), expected)

        with patch("qt_ui.main_window.QDialog.exec", new=inspect):
            self.window.archive_action.trigger()
        self.assertEqual(opened, ["Сравнение ZIP-архивов"])
        ambiguous = snapshot.zip_sections[2][0]
        self.assertIn("ауауццуампа.jpg", ambiguous.summary.note)
        self.assertIn("CP437:", ambiguous.summary.note)
        self.assertIsNone(snapshot.zip_sections[1][0].summary.savings)

    def test_paths_and_details_render_literal_text(self) -> None:
        self.write_file("file<q>.txt", b"same")
        self.write_file("copy.txt", b"same")
        self.add_roots((self.root,))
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
        table = self.window.duplicates.table
        row = next(row for row in model.groups[0].children if "<q>" in row.name)
        table.render_details(row)
        self.assertIn("file<q>.txt", table.details.toPlainText())
        self.assertIn("inode", table.details.toPlainText())
        self.assertTrue(all("SHA-256" not in str(value) for value in tooltips))

    def test_scan_mode_and_zip_controls_are_independent(self) -> None:
        self.write_file("document.txt", b"document")
        self.write_file("broken.zip", b"invalid ZIP")
        self.add_roots((self.root,))

        self.window.scan.start_button.click()
        self.wait_idle()
        fast = self.model.snapshot.report
        self.assertEqual(fast.mode, ScanMode.FAST)
        self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)
        self.assertFalse(fast.zip_analyzed)
        self.assertTrue(all(record.sha256 is None for record in fast.inventory))
        self.assertEqual(fast.issues, ())

        self.window.new_scan()
        self.window.scan.advanced_button.click()
        self.assertTrue(self.window.scan.mode_selector.isVisible())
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

        self.window.new_scan()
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

    def test_markdown_export_contains_full_inventory(self) -> None:
        snapshot, _ = self.scan_dataset()
        destination = self.root / "full.md"
        self.model.start_export(destination)
        self.wait_idle()
        report = destination.read_text()
        self.assertIn("## Проверенные файлы", report)
        self.assertIn(snapshot.report.inventory[-1].file, report)

    def test_sources_remain_unchanged_after_scan_and_exports(self) -> None:
        source = self.write_file("input/file.bin", b"preserve")
        before = source.stat()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        self.add_roots((source.parent,))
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
        first.sync()
        second = QSettings(str(destination), QSettings.Format.IniFormat)
        restored = type(manager)(self.application, self.window, second)
        self.assertEqual(restored.mode, "dark")
        self.assertEqual(set(second.allKeys()), {"appearance/theme"})

    def test_switching_themes_during_a_scan_keeps_the_worker(self) -> None:
        self.add_roots((self.root,))
        with patch("qt_ui.view_model.scan_folders", side_effect=self.slow_scan):
            self.model.start_scan()
            worker = self.model.worker
            self.window.navigate(Section.SETTINGS)
            self.window.settings.theme_picker.setCurrentIndex(2)
            self.assertTrue(self.window.notice_label.isHidden())
            self.assertEqual(self.window.theme.colors, DARK)
            self.assertIs(self.model.worker, worker)
            self.model.cancel_scan()
            self.wait_idle()

    def test_zip_header_and_rows_stay_separate_when_resized(self) -> None:
        snapshot, _ = self.scan_dataset()
        page = self.archives_page(snapshot)
        tree = page.table.tree
        page.show()
        for width, height in ((850, 620), (1200, 900)):
            page.resize(width, height)
            for position in range(4):
                page.tabs.setCurrentIndex(position)
                self.application.processEvents()
                first = tree.visualRect(page.table.proxy.index(0, 0))
                self.assertTrue(first.isValid())
                self.assertGreater(
                    tree.viewport().y() + first.top(), tree.header().geometry().bottom(),
                )
                self.assertEqual(tree.horizontalScrollBar().maximum(), 0)
        page.close()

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

    def test_checksums_use_installed_fixed_font_in_details_and_archive(self) -> None:
        snapshot, _ = self.scan_dataset()
        row = snapshot.zip_sections[2][0].summary
        record = row.record
        if record is None or record.archive is None:
            self.fail("Missing archive manifest")
        family = fixed_font().family()
        self.assertIn(family, QFontDatabase.families())
        self.assertTrue(QFontDatabase.isFixedPitch(family))
        table = self.archives_page(snapshot).table
        table.render_details(row)
        cursor = table.details.document().find(row.digest)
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
        self.window.navigate(Section.RESULTS)
        table = self.window.results.issues
        self.window.results.tabs.setCurrentWidget(table)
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

    def test_storage_tab_discards_cancelled_results_and_joins_worker_on_close(self) -> None:
        self.write_file("sample.bin")
        report = scan_folders((self.root,), self.cancel, mode=ScanMode.FAST)
        self.window.show_report(prepare_report(report, self.cancel))
        self.window.navigate(Section.RESULTS)
        results = self.window.results
        files = results.large_files
        started, cancelled = Event(), Event()

        def select(inventory, query, cancel, cursor):
            started.set()
            if cancel.wait(3):
                cancelled.set()
            return FilePages((FilePage(inventory, len(inventory), None),))

        with patch("qt_ui.storage_pages.select_file_pages", side_effect=select):
            results.tabs.setCurrentWidget(files)
            self.wait_started(started)
            results.tabs.setCurrentWidget(results.issues)
            self.wait_started(cancelled)
            self.assertIsNone(files.page)
            started.clear()
            cancelled.clear()
            results.tabs.setCurrentWidget(files)
            self.wait_started(started)
            self.window.close()
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(results.storage_worker.worker)
        self.assertEqual(files.model.rowCount(), 0)

    def test_storage_sort_arrows_stay_in_the_logical_size_column(self) -> None:
        self.write_file("sample.bin")
        report = replace(scan_folders((self.root,), self.cancel), root_bindings=())
        self.window.show_report(prepare_report(report, self.cancel))
        self.window.navigate(Section.RESULTS)
        results = self.window.results
        for page in (results.large_files, results.folders):
            results.tabs.setCurrentWidget(page)
            header = page.table.horizontalHeader()
            for column in (0, 1, 2):
                left = header.sectionViewportPosition(column)
                point = QPoint(left + header.sectionSize(column) // 2, header.height() // 2)
                QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(header.sortIndicatorSection(), 1)
                expected = Qt.SortOrder.AscendingOrder if column else Qt.SortOrder.DescendingOrder
                self.assertEqual(header.sortIndicatorOrder(), expected)

    def test_large_files_reuses_pages_until_filter_or_report_changes(self) -> None:
        self.write_file("sample.bin")
        report = scan_folders((self.root,), self.cancel, mode=ScanMode.FAST)
        template, = report.inventory
        records = tuple(
            replace(template, path=self.root / f"{index:03d}.bin", file=f"{index:03d}.bin")
            for index in range(FILE_PAGE_SIZE + 1)
        )
        self.window.show_report(prepare_report(replace(report, inventory=records), self.cancel))
        self.window.navigate(Section.RESULTS)
        results = self.window.results
        files = results.large_files

        def wait_for_page() -> FilePage:
            for _ in range(150):
                if files.page is not None:
                    return files.page
                QTest.qWait(20)
            self.fail(files.status.text())

        with patch("qt_ui.storage_pages.select_file_pages", wraps=select_file_pages) as select:
            results.tabs.setCurrentWidget(files)
            self.assertEqual(wait_for_page().records, tuple(reversed(records[1:])))
            files.next.click()
            self.assertEqual(wait_for_page().records, records[:1])
            files.previous.click()
            self.assertEqual(wait_for_page().matches, len(records))
            self.assertEqual(select.call_count, 1)

            files.name.setText("000")
            self.assertEqual(wait_for_page().records, records[:1])
            self.assertEqual(select.call_count, 2)

            self.window.show_report(prepare_report(report, self.cancel))
            self.assertEqual(wait_for_page().matches, 0)
            self.assertEqual(select.call_count, 3)
            self.window.close()

        self.assertIsNone(files.report)
        self.assertFalse(files.cached_pages)
        self.assertIsNone(results.snapshot)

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

    def test_small_duplicate_groups_are_open_and_can_be_collapsed_with_keyboard(self) -> None:
        self.scan_dataset()
        table = self.window.duplicates.table
        first = table.proxy.index(0, 0)
        self.assertTrue(table.tree.isExpanded(first))
        table.tree.setCurrentIndex(first)
        QTest.keyClick(table.tree, Qt.Key.Key_Left)
        self.assertFalse(table.tree.isExpanded(first))

    def test_long_folder_and_file_paths_preserve_full_data_without_overflow(self) -> None:
        self.window.resize(980, 680)
        folder = self.root / ("длинная-папка-" * 8)
        source = self.write_file(f"{folder.name}/{'long-file-' * 18}.bin", b"pair")
        self.write_file(f"{folder.name}/copy.bin", b"pair")
        self.add_roots((folder,))
        self.window.navigate(Section.SCAN)
        item = self.window.scan.folder_model.index(0, 0)
        self.assertEqual(item.data(Qt.ItemDataRole.UserRole), str(folder))
        self.assertEqual(self.window.scan.folders.horizontalScrollBar().maximum(), 0)
        self.model.start_scan()
        self.wait_idle()
        self.window.navigate(Section.RESULTS)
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

    def test_result_details_clear_on_filter_search_and_reset(self) -> None:
        snapshot, _ = self.scan_dataset()
        page = self.archives_page(snapshot)
        page.tabs.setCurrentIndex(2)
        for table in (
            self.window.duplicates.table, page.table, self.window.results.issues,
        ):
            table.tree.setCurrentIndex(table.proxy.index(0, 0))
            self.assertTrue(table.details.toPlainText())
            table.search.setText("no match in the synthetic manifest")
            table.apply_search()
            self.assertEqual(table.details.toPlainText(), "")
            self.assertIsNone(table.selected_row())
            self.assertFalse(table.archive_button.isEnabled())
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

    def test_full_hash_is_searchable_and_shown_in_disclosed_details(self) -> None:
        snapshot, _ = self.scan_dataset()
        table = self.window.duplicates.table
        digest = snapshot.duplicates[0].summary.digest
        table.search.setText(digest)
        table.apply_search()
        model_index = table.proxy.index(0, 3)
        self.assertEqual(model_index.data(), digest[:12])
        self.assertTrue(table.tree.isColumnHidden(3))
        self.assertTrue(table.details.isHidden())
        table.tree.setCurrentIndex(table.proxy.index(0, 0))
        table.details_button.click()
        self.assertTrue(table.details.isVisible())
        self.assertIn(digest, table.details.toPlainText())
        table.tree.clearSelection()
        self.assertEqual(table.details.toPlainText(), "")

    def test_operation_notices_only_expire_for_transient_success(self) -> None:
        self.window.navigate(Section.RESULTS)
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

    def test_cancel_near_completion_preserves_results_and_export_of_first_dataset(self) -> None:
        first = self.write_file("first/only.bin", b"first")
        second = self.root / "second"
        for position in range(5):
            self.write_file(f"second/file-{position}.bin", b"second")
        self.add_roots((first.parent,))
        self.model.start_scan()
        self.wait_idle()
        previous = self.model.snapshot
        self.assertIsNotNone(previous)
        self.assertEqual(self.window.results.metrics[0].text(), "1")
        self.model.remove_roots((0,))
        self.add_roots((second,))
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
        self.assertIs(self.window.results.snapshot, previous)
        self.assertEqual(self.window.results.metrics[0].text(), "1")
        self.assertIn("предыдущий завершённый результат", self.window.notice_label.text())
        destination = self.root / "after-cancel.json"
        self.model.start_export(destination)
        self.wait_idle()
        exported = json.loads(destination.read_text())
        self.assertEqual(exported["file_count"], 1)
        self.assertEqual(exported["total_bytes"], len(b"first"))
