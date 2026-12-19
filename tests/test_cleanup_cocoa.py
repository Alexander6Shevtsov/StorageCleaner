import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

if sys.platform != "darwin" or os.environ.get("STORAGECLEANER_RUN_COCOA_E2E") != "1":
    raise unittest.SkipTest("Отдельная приёмка Cocoa с системной корзиной")

from PySide6.QtCore import QEventLoop, QMimeData, QPointF, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPlainTextEdit, QPushButton, QStyle, QStyleOptionViewItem

from core import macos_files
from core.cleanup_safety import STAGING_PREFIX
from core.hashing import open_directory
from models.cleanup import CleanupMode, CleanupStatus
from models.recovery import CleanupPhase, RecoveryState
from models.scan_result import DirectoryIdentity, ScanScope
from qt_ui.application import create_application
from qt_ui.main_window import MainWindow
from qt_ui.navigation import Section
from qt_ui.recovery_view import RecoveryPage
from services.cleanup_journal import CleanupJournal
from services.cleanup_plan import CleanupSelection
from tests.cocoa_cleanup_fixtures import create_fixture


def fingerprint(path: Path) -> tuple[int, int, int, str]:
    status = path.lstat()
    return status.st_dev, status.st_ino, status.st_size, hashlib.sha256(path.read_bytes()).hexdigest()


class CleanupCocoaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = create_application(["StorageCleaner Cocoa E2E"])
        if cls.application.platformName() != "cocoa":
            raise RuntimeError("Приёмочный тест требует QT_QPA_PLATFORM=cocoa")
        cls.application.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="storagecleaner-cocoa-e2e-", dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.seed(root / "input", Path.home() / ".Trash")
        self.journal = CleanupJournal(root / "journal")
        settings = QSettings(str(root / "appearance.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(self.application, settings, self.journal)
        self.addCleanup(self.restore_test_files)
        self.addCleanup(self.window.close)
        self.window.show()
        QTest.qWait(100)
        self.page = self.window.duplicates

    def seed(self, source: Path, trash: Path) -> None:
        self.source = source
        self.files = create_fixture(source)
        self.before = {path: fingerprint(path) for path in self.files}
        self.trash = trash

    def wait_for(self, condition) -> None:
        if condition():
            return
        loop = QEventLoop()
        poll = QTimer()
        poll.setInterval(30)
        poll.timeout.connect(lambda: loop.quit() if condition() else None)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        poll.start()
        timeout.start(10000)
        loop.exec()
        self.assertTrue(condition(), "Окно Cocoa не перешло в ожидаемое состояние")

    def click(self, widget) -> None:
        self.assertTrue(widget.isEnabled())
        self.assertTrue(widget.isVisible())
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton)

    def navigate(self, page: int) -> None:
        sidebar = self.window.sidebar.items
        rect = sidebar.visualItemRect(sidebar.item(page))
        QTest.mouseClick(sidebar.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())

    def scan(self, expected: int = 11) -> None:
        self.navigate(Section.SCAN)
        selector = self.window.scan.scope_selector
        selector.setCurrentIndex(selector.findData(ScanScope.FOLDERS.value))
        folders = self.window.scan.folders.viewport()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(self.source))])
        actions = Qt.DropAction.CopyAction
        button = Qt.MouseButton.LeftButton
        modifiers = Qt.KeyboardModifier.NoModifier
        QApplication.sendEvent(folders, QDragEnterEvent(QPointF(20, 20), actions, mime, button, modifiers))
        QApplication.sendEvent(folders, QDropEvent(QPointF(20, 20), actions, mime, button, modifiers))
        self.click(self.window.scan.start_button)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(self.window.view_model.snapshot.report.file_count, expected)
        self.assertEqual(self.window.stack.currentIndex(), Section.RESULTS)
        QTest.qWait(80)

    def row(self, ending: str, *, group: bool = False):
        proxy = self.page.table.proxy
        for position in range(proxy.rowCount()):
            parent = proxy.index(position, 0)
            if group and str(parent.data()).endswith(ending):
                return parent
            for index in range(proxy.rowCount(parent)):
                child = proxy.index(index, 0, parent)
                if ending in str(child.data()):
                    return child
        self.fail(f"Строка не найдена: {ending}")

    def check_item(self, index) -> None:
        tree = self.page.table.tree
        tree.scrollTo(index)
        QTest.qWait(50)
        option = QStyleOptionViewItem()
        option.initFrom(tree)
        tree.itemDelegate().initStyleOption(option, index)
        option.rect = tree.visualRect(index)
        rectangle = tree.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, tree)
        self.assertTrue(rectangle.isValid())
        self.assertTrue(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=rectangle.center())
        QTest.qWait(45)

    def capture(self, widget, filename: str) -> None:
        directory = os.environ.get("STORAGECLEANER_COCOA_EVIDENCE")
        if directory:
            self.assertTrue(widget.grab().save(str(Path(directory) / filename)))

    def respond_to_dialog(self, title: str, response, trigger) -> None:
        errors = []
        completed = []
        timer = QTimer()
        timer.setInterval(45)
        deadline = monotonic() + 12

        def respond() -> None:
            dialog = QApplication.activeModalWidget()
            if dialog is None and title == "Подтверждение переноса в корзину":
                embedded = self.window.findChild(QDialog, "cleanupConfirmation")
                if embedded is not None and embedded.isVisible():
                    dialog = embedded
            is_restore_prompt = (
                title == "Подтверждение восстановления" and isinstance(dialog, QMessageBox)
                and dialog.text().startswith("Восстановить ")
            )
            if isinstance(dialog, QDialog) and (dialog.windowTitle() == title or is_restore_prompt):
                timer.stop()
                try:
                    response(dialog)
                    completed.append(True)
                except BaseException as failure:
                    errors.append(failure)
                    dialog.reject()
            elif monotonic() >= deadline:
                timer.stop()
                active = f"{type(dialog).__name__} {dialog.windowTitle()!r}" if dialog is not None else "нет"
                errors.append(AssertionError(f"Диалог не открылся: {title}. Активное окно: {active}"))
                if dialog is not None:
                    dialog.close()

        timer.timeout.connect(respond)
        timer.start()
        self.click(trigger)
        self.wait_for(lambda: completed or errors)
        if errors:
            raise errors[0]

    def in_recovery(self, action) -> None:
        if self.window.stack.currentIndex() == Section.RECOVERY:
            self.window.recovery.refresh_button.click()
        else:
            self.navigate(Section.RECOVERY)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertTrue(self.window.recovery.isVisible())
        action(self.window.recovery)

    def select_all_copies(self) -> None:
        if not self.page.selection_button.isChecked():
            self.click(self.page.selection_button)
        self.click(self.page.all_button)
        self.wait_for(lambda: not self.page.preparing)

    def move_selected(self, expected: int, name: str, *, file_count: int = 11, evidence: bool = True) -> None:
        self.assertEqual(len(self.page.model.selection.selected), expected)

        def confirm(dialog: QDialog) -> None:
            viewer = dialog.findChild(QPlainTextEdit)
            self.assertEqual(viewer.toPlainText().count("В корзину  "), expected)
            button = next(widget for widget in dialog.findChildren(QPushButton) if widget.text() == "Переместить в корзину")
            if evidence:
                self.capture(dialog, f"source-cocoa-{name}-confirmation.png")
            self.click(button)

        self.respond_to_dialog("Подтверждение переноса в корзину", confirm, self.page.move_button)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(self.window.view_model.snapshot.report.file_count, file_count - expected)

    def check_result(self, moved: set[Path], name: str) -> None:
        with self.journal.open() as session:
            records = session.records()
        self.assertEqual({record.target.path for record in records}, moved)
        verified = []
        for record in records:
            self.assertEqual(record.status, CleanupStatus.MOVED)
            self.assertEqual(record.trash_path, self.trash / record.target.path.name)
            original = record.target.path
            self.assertFalse(original.exists())
            self.assertEqual(fingerprint(record.trash_path), self.before[original])
            verified.append({
                "source": str(original), "trash": str(record.trash_path),
                "device": self.before[original][0], "inode": self.before[original][1],
                "size": self.before[original][2], "sha256": self.before[original][3],
            })
        for path in set(self.files) - moved:
            self.assertEqual(fingerprint(path), self.before[path])
        evidence = os.environ.get("STORAGECLEANER_COCOA_EVIDENCE")
        if evidence:
            (Path(evidence) / f"source-cocoa-{name}.json").write_text(json.dumps({
                "moved": verified,
                "unchanged": [{"path": str(path), "sha256": self.before[path][3]} for path in sorted(set(self.files) - moved)],
            }, indent=2))

    def restore_test_files(self) -> None:
        for path, expected in self.before.items():
            destination = self.trash / path.name
            if destination.exists():
                self.assertEqual(fingerprint(destination), expected)
                self.assertFalse(path.exists())
                os.rename(destination, path)
                self.assertEqual(fingerprint(path), expected)

    def check_restored(self, target: set[Path], *, expected_count: int) -> None:
        self.assertEqual(self.window.view_model.snapshot.report.file_count, expected_count)
        with self.journal.open() as session:
            records = {record.target.path: record for record in session.records()}
        for path in target:
            self.assertEqual(fingerprint(path), self.before[path])
            self.assertFalse((self.trash / path.name).exists())
            self.assertEqual(records[path].status, CleanupStatus.RESTORED)

    def restore_single_from_log(self, name: str) -> None:
        target = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        self.scan()
        self.check_item(self.row("-JPG-02.jpg"))
        self.move_selected(1, name)
        self.check_result({target}, name)

        def recover(dialog: RecoveryPage) -> None:
            self.assertEqual(dialog.tree.topLevelItem(0).text(2), "Корзина")
            self.assertIn("Доступно 1", dialog.count.text())
            self.assertFalse(target.exists())
            self.capture(dialog, f"source-cocoa-{name}-ready.png")
            self.click(dialog.restore_button)

        self.in_recovery(recover)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.check_restored({target}, expected_count=11)

        def inspect_history(dialog: RecoveryPage) -> None:
            self.assertIn("Доступно 0", dialog.count.text())
            self.assertIn("Восстановлено 1", dialog.count.text())
            self.assertFalse(dialog.restore_all_button.isEnabled())
            self.capture(dialog, f"source-cocoa-{name}-restored.png")

        self.in_recovery(inspect_history)

    def test_restore_directly_from_internal_trash(self) -> None:
        self.restore_single_from_log("restore-internal-trash")

    def test_storage_tabs_folder_drilldown_filters_and_path_actions(self) -> None:
        target = self.source / "Media" / "Archive" / "Library.mov"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"synthetic")
        os.truncate(target, 16 * 1024**2)
        self.scan(12)
        results = self.window.results
        folders = results.folders
        files = results.large_files
        results.tabs.setCurrentWidget(folders)
        self.wait_for(lambda: folders.analysis is not None)
        folders.table.setFocus()
        folders.table.setCurrentIndex(folders.model.index(0, 0))
        for depth in range(1, 4):
            QTest.keyClick(folders.table, Qt.Key.Key_Return)
            self.wait_for(lambda: len(folders.trail) == depth)
        self.assertEqual(folders.trail[-1].path, str(target.parent))
        self.click(folders.files)
        self.wait_for(lambda: files.page is not None)
        self.assertIs(results.tabs.currentWidget(), files)
        self.assertEqual([record.path for record in files.model.records], [target])
        files.extension.setText("zip")
        self.wait_for(lambda: files.page is not None)
        self.assertEqual(files.model.rowCount(), 0)
        files.extension.setText(".MOV")
        self.wait_for(lambda: files.page is not None)
        files.table.setCurrentIndex(files.model.index(0, 0))
        self.click(files.copy_button)
        self.assertEqual(QApplication.clipboard().text(), str(target))
        self.window.theme.set_mode("dark")
        self.window.resize(950, 700)
        self.click(files.finder_button)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(self.window.notice_label.text(), "Файл показан в Finder.")
        self.assertTrue(target.exists())

    def test_move_and_restore_through_cocoa_with_normalizable_unicode_paths(self) -> None:
        self.seed(self.source.with_name("Поездки — café"), self.trash)
        original = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        renamed = original.with_name(original.name.replace("-JPG-02", "-Поездки-café-JPG-02"))
        original.rename(renamed)
        self.files = tuple(renamed if path == original else path for path in self.files)
        self.before = {path: fingerprint(path) for path in self.files}
        self.restore_single_from_log("unicode-paths")

    def test_first_cycle_preserves_existing_xattrs_and_rechecks_access_metadata(self) -> None:
        target = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        keeper = next(path for path in self.files if path.name.endswith("-JPG-01.jpg"))

        def attributes(path: Path) -> dict[bytes, str]:
            with path.open("rb") as stream:
                return dict(macos_files.attribute_hashes(stream.fileno()))

        before = {path: attributes(path) for path in self.files}
        self.restore_single_from_log("fresh-first-cycle")
        after = {path: attributes(path) for path in self.files}
        for path in self.files:
            self.assertEqual({key: after[path].get(key) for key in before[path]}, before[path])
            added = after[path].keys() - before[path].keys()
            self.assertLessEqual(added, {b"com.apple.macl"} if path == target else set())
            self.assertEqual(fingerprint(path), self.before[path])
        if after[target].get(b"com.apple.macl") != after[keeper].get(b"com.apple.macl"):
            record = next(item for item in self.window.view_model.snapshot.report.inventory if item.path == target)
            for mode in CleanupMode:
                selection = CleanupSelection(self.window.view_model.snapshot.report, mode)
                self.assertFalse(selection.can_select(record))
                self.assertIn("com.apple.macl", selection.blocker_details[target])

    def test_restore_directly_from_external_trash(self) -> None:
        configured = os.environ.get("STORAGECLEANER_COCOA_EXTERNAL_ROOT")
        if not configured:
            self.skipTest("Укажите рабочую папку на внешнем APFS-томе")
        base = Path(configured)
        with open_directory(base) as descriptor:
            mount = macos_files.volume_mount_point(descriptor)
        self.assertEqual(mount.parts[1:2], ("Volumes",))
        external = TemporaryDirectory(prefix="storagecleaner-cocoa-external-", dir=base)
        self.addCleanup(external.cleanup)
        self.seed(Path(external.name) / "input", mount / ".Trashes" / str(os.geteuid()))
        self.addCleanup(self.restore_test_files)
        self.restore_single_from_log("restore-external-trash")

    def return_copy_from_trash(self) -> Path:
        target = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        self.scan()
        self.check_item(self.row("-JPG-02.jpg"))
        self.move_selected(1, "manual-return", evidence=False)
        self.check_result({target}, "manual-return")
        (self.trash / target.name).rename(target)
        self.assertEqual(fingerprint(target), self.before[target])
        return target

    def test_verified_manual_return_invalidates_the_previously_refreshed_plan(self) -> None:
        target = self.return_copy_from_trash()
        self.select_all_copies()
        stale_plan = self.page.model.selection.plan()
        self.assertTrue(stale_plan.items)
        model = self.window.view_model
        previous = model.snapshot

        self.in_recovery(
            lambda page: self.assertEqual(page.items[0].record.status, CleanupStatus.RESTORED),
        )
        self.assertIs(model.snapshot, previous)
        self.assertFalse(model.cleanup_current)
        self.assertTrue(self.window.results.export_button.isEnabled())
        self.assertIsNone(self.page.model.selection)
        model.start_cleanup(stale_plan)
        self.assertFalse(model.busy)

        self.scan()
        self.assertTrue(model.cleanup_current)
        self.assertEqual(model.snapshot.report.file_count, 11)
        self.assertEqual(fingerprint(target), self.before[target])

    def test_manual_return_already_in_the_current_scan_keeps_cleanup_available(self) -> None:
        self.return_copy_from_trash()
        self.scan()
        self.in_recovery(
            lambda page: self.assertEqual(page.items[0].record.status, CleanupStatus.RESTORED),
        )
        self.assertTrue(self.window.view_model.cleanup_current)
        self.assertIsNotNone(self.page.model.selection)

    def test_restore_selected_then_all_directly_from_trash(self) -> None:
        self.scan()
        self.select_all_copies()
        self.move_selected(6, "restore-batch")
        moved = {path for path in self.files if path.suffix in (".jpg", ".zip") and "-01." not in path.name}
        self.check_result(moved, "restore-batch")
        restored_first = set()

        def confirm(dialog: QMessageBox) -> None:
            self.click(dialog.button(QMessageBox.StandardButton.Ok))

        def restore_two(dialog: RecoveryPage) -> None:
            tree = dialog.tree
            left = Qt.MouseButton.LeftButton
            QTest.mouseClick(tree.viewport(), left, pos=tree.visualItemRect(tree.topLevelItem(0)).center())
            QTest.mouseClick(
                tree.viewport(), left, Qt.KeyboardModifier.ShiftModifier,
                pos=tree.visualItemRect(tree.topLevelItem(1)).center(),
            )
            self.assertEqual(len(dialog.selected_ready()), 2)
            restored_first.update(item.record.target.path for item in dialog.selected_ready())
            self.assertIn("Выбрано 2", dialog.count.text())
            self.respond_to_dialog("Подтверждение восстановления", confirm, dialog.restore_button)

        self.in_recovery(restore_two)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.check_restored(restored_first, expected_count=7)
        self.assertTrue(all((self.trash / path.name).exists() for path in moved - restored_first))

        def restore_remaining(dialog: RecoveryPage) -> None:
            self.assertIn("Доступно 4", dialog.count.text())
            self.assertIn("Восстановлено 2", dialog.count.text())
            self.respond_to_dialog("Подтверждение восстановления", confirm, dialog.restore_all_button)

        self.in_recovery(restore_remaining)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.check_restored(moved, expected_count=11)
        self.assertEqual(len(self.window.view_model.snapshot.report.exact_duplicates), 2)

    def test_occupied_original_path_disables_direct_trash_restore(self) -> None:
        self.scan()
        self.check_item(self.row("-JPG-02.jpg"))
        self.move_selected(1, "restore-occupied")
        target = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        target.write_bytes(b"synthetic occupant")

        def inspect(dialog: RecoveryPage) -> None:
            self.assertEqual(dialog.tree.topLevelItem(0).text(1), "Исходный путь занят")
            self.assertIn("Освободите исходный путь вручную", dialog.detail.toPlainText())
            self.assertFalse(dialog.restore_button.isEnabled())
            self.assertFalse(dialog.restore_all_button.isEnabled())

        try:
            self.in_recovery(inspect)
            self.assertEqual(target.read_bytes(), b"synthetic occupant")
            self.assertEqual(fingerprint(self.trash / target.name), self.before[target])
        finally:
            target.unlink()

    def test_restore_all_ignores_reused_receipt_with_occupied_latest_path(self) -> None:
        old = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        peer = next(path for path in self.files if path.name.endswith("-JPG-03.jpg"))
        independent = next(path for path in self.files if path.name.endswith("-ZIP-02.zip"))
        receipt = self.trash / old.name
        self.scan()
        for path in (old, peer, independent):
            self.check_item(self.row(path.name))
        self.move_selected(3, "reused-first-transfer", evidence=False)
        self.check_result({old, peer, independent}, "reused-first-transfer")

        self.source = self.source.with_name("second")
        self.source.mkdir()
        current = self.source / old.name
        retained = self.source / peer.name
        receipt.rename(current)
        (self.trash / peer.name).rename(retained)
        os.utime(retained, (100, 100))
        self.assertEqual(fingerprint(current), self.before[old])
        self.scan(10)
        self.check_item(self.row(current.name))
        self.move_selected(1, "reused-second-transfer", file_count=10, evidence=False)
        self.assertEqual(fingerprint(receipt), self.before[old])
        with self.journal.open() as session:
            history = {record.target.path: record for record in session.records()}
        self.assertEqual(history[old].trash_path, history[current].trash_path)
        self.assertEqual(history[old].target.fingerprint.identity, history[current].target.fingerprint.identity)
        current.write_bytes(b"synthetic occupied destination")

        def bulk(dialog: RecoveryPage) -> None:
            states = {item.record.target.path: item.state for item in dialog.items}
            self.assertEqual(states[old], RecoveryState.SHADOWED)
            self.assertEqual(states[current], RecoveryState.OCCUPIED)
            self.assertEqual(tuple(item.record.target.path for item in dialog.ready), (independent,))
            self.respond_to_dialog(
                "Подтверждение восстановления",
                lambda prompt: self.click(prompt.button(QMessageBox.StandardButton.Ok)),
                dialog.restore_all_button,
            )

        self.in_recovery(bulk)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(fingerprint(independent), self.before[independent])
        self.assertEqual(fingerprint(receipt), self.before[old])
        self.assertFalse(old.exists())
        self.assertEqual(current.read_bytes(), b"synthetic occupied destination")
        current.unlink()

        def restore_current(dialog: RecoveryPage) -> None:
            self.assertEqual(tuple(item.record.target.path for item in dialog.ready), (current,))
            position = next(i for i, item in enumerate(dialog.items) if item.record.target.path == current)
            row = dialog.tree.topLevelItem(position)
            QTest.mouseClick(
                dialog.tree.viewport(), Qt.MouseButton.LeftButton, pos=dialog.tree.visualItemRect(row).center(),
            )
            self.click(dialog.restore_button)

        self.in_recovery(restore_current)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(fingerprint(current), self.before[old])
        self.assertEqual(fingerprint(retained), self.before[peer])
        self.assertFalse(receipt.exists())
        self.assertFalse(old.exists())

    def test_open_journal_updates_availability_after_occupied_path_is_freed(self) -> None:
        self.scan()
        self.check_item(self.row("-JPG-02.jpg"))
        self.move_selected(1, "restore-live", evidence=False)
        target = next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))
        target.write_bytes(b"synthetic occupant for refresh")

        def verify_refresh(dialog: RecoveryPage) -> None:
            self.assertFalse(dialog.restore_all_button.isEnabled())
            self.assertIn("Доступных файлов нет", dialog.availability.text())
            target.unlink()
            self.wait_for(dialog.restore_all_button.isEnabled)
            self.assertIn("Доступно 1", dialog.count.text())
            self.respond_to_dialog(
                "Подтверждение восстановления",
                lambda prompt: self.click(prompt.button(QMessageBox.StandardButton.Ok)),
                dialog.restore_all_button,
            )

        try:
            self.in_recovery(verify_refresh)
            self.wait_for(lambda: not self.window.view_model.busy)
            self.check_restored({target}, expected_count=11)
        finally:
            if target.is_file() and target.read_bytes() == b"synthetic occupant for refresh":
                target.unlink()

    def repeat_finder_cycles(self, volume: str) -> None:
        value = os.environ.get(f"STORAGECLEANER_FINDER_{volume.upper()}_FIXTURE")
        if not value:
            self.skipTest("Укажите отдельный набор искусственных копий Finder с манифестом")
        source = Path(value).resolve(strict=True)
        manifest_path = source.with_name(source.name + ".manifest.json")
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(len(manifest), 12)
        self.source = source
        self.files = tuple(source / name for name in manifest)
        self.assertEqual({path for path in source.glob("group-*/*") if path.suffix in (".jpg", ".zip")}, set(self.files))
        self.assertTrue(all(
            path.is_file() and not path.is_symlink() and path.resolve() == path
            and path.name.startswith("storagecleaner-cycles-") and source in path.parents
            for path in self.files
        ))
        self.before = {
            source / name: (item["device"], item["inode"], item["size"], item["sha"])
            for name, item in manifest.items()
        }
        self.trash = Path.home() / ".Trash"
        if volume == "external":
            with open_directory(source) as descriptor:
                mount = macos_files.volume_mount_point(descriptor)
            self.trash = mount / ".Trashes" / str(os.geteuid())
        history = []
        evidence = os.environ.get("STORAGECLEANER_COCOA_EVIDENCE")
        for mode, expected in ((CleanupMode.STRICT, 4), (CleanupMode.CONTENT, 6)):
            for _ in range(5):
                self.scan(12)
                if self.page.cleanup_mode() != mode:
                    if not self.page.selection_button.isChecked():
                        self.click(self.page.selection_button)
                    self.page.mode_combo.setFocus()
                    QTest.keyClick(self.page.mode_combo, Qt.Key.Key_End)
                self.assertEqual(self.page.cleanup_mode(), mode)
                self.select_all_copies()
                selection = self.page.model.selection
                chosen = set(selection.selected)
                self.assertEqual(len(chosen), expected)
                self.assertEqual(selection.logical_bytes, sum(self.before[path][2] for path in chosen))
                reasons = {
                    str(path.relative_to(source)): selection.blocker_details.get(path, reason)
                    for path, reason in selection.blockers.items()
                }
                number = len(history) + 1
                self.move_selected(expected, f"finder-{volume}-{number}", file_count=12, evidence=False)
                with self.journal.open() as session:
                    records = session.records()
                latest = tuple(record for record in records if record.batch == records[0].batch)
                self.assertEqual({record.target.path for record in latest}, chosen)
                self.assertEqual({record.status for record in latest}, {CleanupStatus.MOVED})
                receipts = {}
                for record in latest:
                    original = record.target.path
                    receipt = record.trash_path
                    self.assertFalse(original.exists())
                    self.assertEqual(receipt, self.trash / original.name)
                    self.assertEqual(fingerprint(receipt), self.before[original])
                    receipts[str(original.relative_to(source))] = str(receipt)

                def restore_all(dialog: RecoveryPage) -> None:
                    self.assertEqual({item.record.target.path for item in dialog.ready}, chosen)
                    self.assertTrue(dialog.restore_all_button.isEnabled())
                    if number in (1, 6):
                        self.capture(dialog, f"finder-cycle-{volume}-{mode.name.lower()}-ready.png")
                    self.respond_to_dialog(
                        "Подтверждение восстановления",
                        lambda prompt: self.click(prompt.button(QMessageBox.StandardButton.Ok)),
                        dialog.restore_all_button,
                    )

                self.in_recovery(restore_all)
                self.wait_for(lambda: not self.window.view_model.busy)
                self.assertEqual(self.window.view_model.snapshot.report.file_count, 12)
                self.check_restored(chosen, expected_count=12)
                for name, before in manifest.items():
                    path = source / name
                    self.assertEqual(fingerprint(path), self.before[path])
                    with path.open("rb") as stream:
                        actual = {os.fsdecode(name): value for name, value in macos_files.attribute_hashes(stream.fileno())}
                    self.assertEqual(actual, before["xattrs"])
                history.append({
                    "cycle": number, "mode": mode.name, "selected": expected, "moved": len(latest),
                    "restored": len(chosen), "skipped": [], "excluded": reasons, "trash_receipts": receipts,
                })
                if evidence:
                    output = Path(evidence) / f"finder-cycles-cocoa-{volume}-python-{sys.version_info.minor}.json"
                    output.write_text(json.dumps(history, indent=2, ensure_ascii=False))

    def test_finder_cycles_on_internal_apfs(self) -> None:
        self.repeat_finder_cycles("internal")

    def test_finder_cycles_on_external_apfs(self) -> None:
        self.repeat_finder_cycles("external")

    def test_manual_checkbox_and_native_trash(self) -> None:
        self.scan()
        index = self.row("-JPG-02.jpg")
        for theme in ("light", "dark"):
            self.window.theme.set_mode(theme)
            self.check_item(index)
            self.assertEqual(index.data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
            self.capture(self.window, f"source-cocoa-checkbox-{theme}.png")
            self.check_item(index)
            self.assertEqual(index.data(Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)
        self.check_item(index)
        self.move_selected(1, "manual")
        self.check_result({next(path for path in self.files if path.name.endswith("-JPG-02.jpg"))}, "manual")

    def test_group_button_and_native_trash(self) -> None:
        self.scan()
        tree = self.page.table.tree
        parent = self.row("-JPG-01.jpg", group=True)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualRect(parent).center())
        self.click(self.page.selection_button)
        self.click(self.page.group_button)
        self.move_selected(4, "group")
        self.check_result({path for path in self.files if path.suffix == ".jpg" and "-JPG-01." not in path.name}, "group")

    def test_all_groups_and_native_trash(self) -> None:
        self.scan()
        self.select_all_copies()
        self.capture(self.window, "source-cocoa-mass-selected.png")
        self.move_selected(6, "mass")
        self.assertEqual(self.window.view_model.snapshot.report.exact_duplicates, ())
        to_move = {path for path in self.files if path.suffix in (".jpg", ".zip") and "-01." not in path.name}
        self.check_result(to_move, "mass")

        def inspect_log(dialog: RecoveryPage) -> None:
            self.assertEqual(dialog.tree.topLevelItemCount(), 6)
            self.assertTrue(all(dialog.tree.topLevelItem(i).text(1) == str(RecoveryState.READY) for i in range(6)))
            self.capture(dialog, "source-cocoa-mass-journal.png")

        self.in_recovery(inspect_log)

    def test_recover_staged_file_from_journal_via_gui(self) -> None:
        self.scan()
        report = self.window.view_model.snapshot.report
        selection = CleanupSelection(report)
        target = next(record for record in report.inventory if record.path.name.endswith("-JPG-02.jpg"))
        self.assertTrue(selection.set_selected(target, True))
        with self.journal.open() as session:
            operation, = session.begin(selection.plan())
            operation.mark(CleanupPhase.PREPARING)
            stage = self.source / (STAGING_PREFIX + operation.id)
            stage.mkdir(mode=0o700)
            operation.mark(CleanupPhase.STAGING, identity=DirectoryIdentity.from_stat(stage.stat()))
            target.path.rename(stage / target.path.name)

        def recover(dialog: RecoveryPage) -> None:
            self.assertFalse(target.path.exists())
            self.capture(dialog, "source-cocoa-recovery.png")
            self.click(dialog.restore_button)

        self.in_recovery(recover)
        self.wait_for(lambda: not self.window.view_model.busy)
        self.assertEqual(fingerprint(target.path), self.before[target.path])
        with self.journal.open() as session:
            self.assertEqual(session.records()[0].status, CleanupStatus.RESTORED)

    def test_incompatible_oldest_copies_keep_reasons_and_other_checkboxes(self) -> None:
        for path in self.files:
            if path.name.endswith(("-JPG-01.jpg", "-ZIP-01.zip")):
                subprocess.run(
                    ["/usr/bin/xattr", "-w", "org.storagecleaner.test", "different", str(path)],
                    check=True,
                )
        self.scan()
        excluded = self.row("-JPG-01.jpg")
        status = excluded.siblingAtColumn(6)
        self.assertFalse(self.page.table.tree.isColumnHidden(6))
        self.assertEqual(status.data(), "Отличаются расширенные атрибуты")
        self.assertFalse(excluded.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertIn("Сохраняется", self.row("-JPG-02.jpg").data())
        self.select_all_copies()
        self.assertEqual(len(self.page.model.selection.selected), 4)
        self.capture(self.window, "source-cocoa-exclusions.png")
