from html import escape
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QTimer, Slot
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLayout,
    QMainWindow,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app_version import __version__
from models.cleanup import CleanupPlan
from models.recovery import RecoveryItem
from models.scan_result import FileRecord, ScanMode, ScanScope, ScanStage
from qt_ui.archive_view import ArchiveDialog
from qt_ui.icons import icon
from qt_ui.navigation import SECTIONS, Section, Sidebar
from qt_ui.pages import ArchivesPage, ScanPage, SettingsPage
from qt_ui.presentation import PreparedReport, compact_size, local_number
from qt_ui.recovery_view import RecoveryPage
from qt_ui.results_page import ResultsPage
from qt_ui.tasks import TaskProgress
from qt_ui.theme import ThemeManager
from qt_ui.view_model import CleanerViewModel
from qt_ui.widgets import announce_error, text_label
from services.cleanup_journal import CleanupJournal


class MainWindow(QMainWindow):
    def __init__(
        self, application: QApplication, settings: QSettings | None = None,
        journal: CleanupJournal | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"StorageCleaner {__version__}")
        self.setWindowIcon(application.windowIcon())
        self.resize(1040, 730)
        self.setMinimumSize(850, 620)
        self.theme = ThemeManager(application, self, settings)
        self.view_model = CleanerViewModel(self, journal)
        self.recovery_refresh_pending = False
        self.journal_notice_active = False
        self.active_kind = ""
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = Sidebar(self.theme)
        layout.addWidget(self.sidebar)
        body = QVBoxLayout()
        body.setContentsMargins(24, 21, 24, 16)
        body.setSpacing(12)
        self.heading = text_label(SECTIONS[Section.SCAN][0], "title")
        body.addWidget(self.heading)
        self.notice_label = text_label("", wrap=True)
        self.notice_label.setObjectName("notice")
        self.notice_label.setAccessibleName("Состояние операции")
        self.notice_label.hide()
        self.notice_timeout = QTimer(self)
        self.notice_timeout.setSingleShot(True)
        self.notice_timeout.setInterval(4500)
        self.notice_timeout.timeout.connect(self.clear_notice)
        body.addWidget(self.notice_label)
        self.stack = QStackedWidget()
        self.scan = ScanPage()
        self.results = ResultsPage(self.theme, journal is not None)
        self.duplicates = self.results.duplicates
        self.recovery = RecoveryPage(journal is not None)
        self.settings = SettingsPage(self.theme)
        for page in (self.scan, self.results, self.recovery, self.settings):
            if page in (self.scan, self.settings):
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                page.layout().setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
                scroll.setWidget(page)
                self.stack.addWidget(scroll)
            else:
                self.stack.addWidget(page)
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setInterval(2500)
        self.recovery_timer.timeout.connect(self.refresh_recovery)
        body.addWidget(self.stack, 1)
        layout.addLayout(body, 1)
        self.new_action = QAction("Новое сканирование", self)
        self.json_action = QAction("JSON…", self)
        self.markdown_action = QAction("Markdown…", self)
        self.archive_action = QAction("Сравнение ZIP-архивов…", self)
        self.navigation_actions: list[QAction] = []
        self.create_menus()
        self.sidebar.navigate.connect(self.navigate)
        self.scan.results_button.clicked.connect(self.open_results)
        self.results.scan_requested.connect(self.new_scan)
        self.results.select_folder.connect(self.scan_selected_folder)
        for table in (self.duplicates.table, self.results.issues, self.results.large_files):
            table.reveal.connect(self.reveal_file)
            table.copied.connect(self.show_copy_notice)
        self.scan.add_button.clicked.connect(self.choose_folder)
        self.scan.remove_selected.connect(self.remove_selected)
        self.scan.folders.folders_dropped.connect(self.add_dropped)
        self.scan.folders.selectionModel().selectionChanged.connect(
            self.update_controls
        )
        self.scan.start_button.clicked.connect(self.view_model.start_scan)
        self.scan.scope_selector.currentIndexChanged.connect(self.update_scan_scope)
        self.scan.mode_selector.currentIndexChanged.connect(self.update_scan_options)
        self.scan.zip_checkbox.toggled.connect(self.update_scan_options)
        self.scan.cancel_button.clicked.connect(self.cancel_scan)
        self.duplicates.cleanup_requested.connect(self.start_cleanup)
        self.duplicates.cancel_requested.connect(self.cancel_cleanup)
        self.recovery.restore_requested.connect(self.view_model.start_recovery)
        self.recovery.refresh_requested.connect(self.refresh_recovery)
        self.view_model.roots_changed.connect(self.update_roots)
        self.view_model.busy_changed.connect(self.set_busy)
        self.view_model.report_ready.connect(self.show_report)
        self.view_model.report_invalid.connect(self.results.invalidate)
        self.view_model.cleanup_ready.connect(self.duplicates.add_log)
        self.view_model.recovery_ready.connect(self.show_recovery)
        self.view_model.recovery_unavailable.connect(self.recovery_unavailable)
        self.view_model.progress_changed.connect(self.show_progress)
        self.view_model.elapsed_changed.connect(self.show_elapsed)
        self.view_model.notice.connect(self.show_notice)
        self.view_model.journal_notice.connect(self.show_journal_notice)
        self.view_model.close_ready.connect(self.close)
        self.theme.changed.connect(self.refresh_icons)
        self.refresh_icons()
        self.sidebar.items.setCurrentRow(0)
        self.update_controls()

    def create_menus(self) -> None:
        file_menu = self.menuBar().addMenu("Файл")
        self.new_action.setShortcut(QKeySequence("Ctrl+N"))
        self.new_action.triggered.connect(self.new_scan)
        file_menu.addAction(self.new_action)
        self.json_action.triggered.connect(self.export_json)
        self.results.export_menu.addAction(self.json_action)
        self.markdown_action.triggered.connect(self.export_markdown)
        self.results.export_menu.addAction(self.markdown_action)
        file_menu.addSeparator()
        close_action = QAction("Завершить StorageCleaner", self)
        close_action.setShortcut(QKeySequence.StandardKey.Quit)
        close_action.setMenuRole(QAction.MenuRole.QuitRole)
        close_action.triggered.connect(self.close)
        file_menu.addAction(close_action)
        view_menu = self.menuBar().addMenu("Разделы")
        for position, (title, _) in enumerate(SECTIONS):
            action = QAction(title, self)
            action.setData(position)
            action.setCheckable(True)
            action.setShortcut(QKeySequence(f"Ctrl+{position + 1}"))
            action.triggered.connect(self.navigate_action)
            self.navigation_actions.append(action)
            view_menu.addAction(action)

        tools_menu = self.menuBar().addMenu("Дополнительные инструменты")
        self.archive_action.triggered.connect(self.open_archives)
        tools_menu.addAction(self.archive_action)

    @Slot()
    def navigate_action(self) -> None:
        action = self.sender()
        if isinstance(action, QAction):
            position = action.data()
            if isinstance(position, int):
                self.navigate(position)

    @Slot(int)
    def navigate(self, position: int) -> None:
        if not 0 <= position < self.stack.count():
            return
        changed = position != self.stack.currentIndex()
        self.stack.setCurrentIndex(position)
        self.heading.setText(SECTIONS[position][0])
        self.update_notice_visibility()
        if self.sidebar.items.currentRow() != position:
            with QSignalBlocker(self.sidebar.items):
                self.sidebar.items.setCurrentRow(position)
        for current, action in enumerate(self.navigation_actions):
            action.setChecked(current == position)
        if changed and position == Section.RECOVERY:
            self.recovery_timer.start()
            if self.view_model.busy:
                self.recovery_refresh_pending = True
            else:
                self.refresh_recovery()
        elif position != Section.RECOVERY:
            self.recovery_timer.stop()
            self.recovery_refresh_pending = False

    @Slot()
    def new_scan(self) -> None:
        self.navigate(Section.SCAN)
        self.scan.scope_selector.setFocus()

    @Slot()
    def open_results(self) -> None:
        self.navigate(Section.RESULTS)

    @Slot()
    def open_archives(self) -> None:
        snapshot = self.view_model.snapshot
        if snapshot is None or self.view_model.busy or self.view_model.closing:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Сравнение ZIP-архивов")
        dialog.resize(920, 590)
        layout = QVBoxLayout(dialog)
        page = ArchivesPage(self.theme)
        page.table.inspect_archive.connect(self.inspect_archive)
        page.table.reveal.connect(self.reveal_file)
        page.table.copied.connect(self.show_copy_notice)
        page.set_snapshot(snapshot)
        layout.addWidget(page)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    @Slot(object)
    def reveal_file(self, record: object) -> None:
        if isinstance(record, FileRecord):
            self.view_model.reveal_file(record)

    @Slot(object)
    def inspect_archive(self, record: object) -> None:
        if isinstance(record, FileRecord) and record.archive is not None:
            ArchiveDialog(record, record.archive, self).exec()

    @Slot()
    def choose_folder(self) -> None:
        if self.view_model.busy or self.view_model.scope != ScanScope.FOLDERS:
            return
        selected = self.folder_from_dialog()
        if selected is not None:
            self.view_model.add_roots((selected,))

    def folder_from_dialog(self) -> Path | None:
        selected = QFileDialog.getExistingDirectory(
            self, "Выберите папку для сканирования", str(Path.home()),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
        )
        return Path(selected) if selected else None

    @Slot()
    def scan_selected_folder(self) -> None:
        model = self.view_model
        if model.busy or model.closing:
            return
        selected = self.folder_from_dialog()
        if selected is None or model.busy or model.closing:
            return
        self.scan.scope_selector.setCurrentIndex(
            self.scan.scope_selector.findData(ScanScope.FOLDERS.value)
        )
        model.update_roots((selected,))
        self.navigate(Section.SCAN)
        model.start_scan()

    @Slot(object)
    def add_dropped(self, paths: object) -> None:
        if isinstance(paths, tuple):
            roots = tuple(path for path in paths if isinstance(path, Path))
            if len(roots) == len(paths):
                self.view_model.add_roots(roots)

    @Slot()
    def remove_selected(self) -> None:
        positions = tuple(
            index.row() for index in self.scan.folders.selectionModel().selectedRows()
        )
        self.view_model.remove_roots(positions)

    @Slot()
    def update_roots(self) -> None:
        self.scan.set_roots(self.view_model.roots)
        self.update_controls()

    @Slot()
    def update_scan_scope(self) -> None:
        scope = ScanScope(self.scan.scope_selector.currentData())
        self.view_model.update_scope(scope)
        with QSignalBlocker(self.scan.mode_selector), QSignalBlocker(self.scan.zip_checkbox):
            self.scan.mode_selector.setCurrentIndex(
                self.scan.mode_selector.findData(self.view_model.scan_mode.value)
            )
            self.scan.zip_checkbox.setChecked(self.view_model.analyze_zip)
        self.scan.set_scope(self.view_model.scope)
        self.update_controls()

    @Slot()
    def update_scan_options(self) -> None:
        self.view_model.update_scan_policy(
            ScanMode(self.scan.mode_selector.currentData()), self.scan.zip_checkbox.isChecked(),
        )

    @Slot()
    def update_controls(self) -> None:
        model = self.view_model
        enabled = not model.busy and not model.closing
        selects_folders = model.scope == ScanScope.FOLDERS
        self.scan.scope_selector.setEnabled(enabled)
        self.scan.add_button.setEnabled(enabled and selects_folders)
        self.scan.folders.setEnabled(enabled and selects_folders)
        self.scan.mode_selector.setEnabled(enabled)
        self.scan.zip_checkbox.setEnabled(enabled)
        selected = bool(self.scan.folders.selectionModel().selectedRows())
        self.scan.remove_button.setEnabled(enabled and selects_folders and selected)
        self.scan.start_button.setEnabled(enabled and (not selects_folders or bool(model.roots)))
        worker = model.worker
        self.scan.start_button.setVisible(model.task_kind != "scan")
        self.scan.cancel_button.setVisible(
            model.task_kind == "scan" and worker is not None
        )
        self.scan.results_button.setVisible(enabled and model.snapshot is not None)
        self.scan.cancel_button.setEnabled(
            model.task_kind == "scan" and worker is not None
            and not worker.cancel.is_set() and not model.closing
        )
        can_export = enabled and model.snapshot is not None
        self.results.export_button.setEnabled(can_export)
        self.results.folder_button.setEnabled(enabled)
        self.archive_action.setEnabled(can_export)
        self.json_action.setEnabled(can_export)
        self.markdown_action.setEnabled(can_export)

    @Slot(bool)
    def set_busy(self, busy: bool) -> None:
        if busy:
            self.active_kind = self.view_model.task_kind
        if self.active_kind == "scan" and busy:
            self.scan.progress_panel.show()
            self.set_scan_complete(False)
            self.scan.progress.setRange(0, 0)
            self.scan.processed.setText("Найдено: 0 · Объём: 0 Б · Ошибок: 0 · Пропусков: 0")
            self.scan.elapsed.setText("Прошло: 0,00 с")
            self.scan.current_file.setText("Подготовка списка файлов…")
        elif self.active_kind == "scan":
            self.scan.progress.setRange(0, 1)
            self.scan.progress.setValue(int(bool(self.scan.progress.property("complete"))))
        self.duplicates.set_busy(busy, busy and self.active_kind == "cleanup")
        self.results.large_files.reveal_enabled = not busy
        self.results.large_files.update_actions()
        self.recovery.set_busy(busy)
        if not busy:
            self.active_kind = ""
        self.update_controls()
        if not busy and self.recovery_refresh_pending:
            self.recovery_refresh_pending = False
            QTimer.singleShot(0, self.refresh_recovery)

    def set_scan_complete(self, complete: bool, *, limited: bool = False) -> None:
        for widget in (self.scan.progress, self.scan.stage):
            widget.setProperty("complete", complete)
            widget.setProperty("tone", "warning" if complete and limited else "success" if complete else "")
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    @Slot()
    def cancel_scan(self) -> None:
        self.view_model.cancel_scan()
        self.update_controls()

    @Slot(object)
    def start_cleanup(self, plan: object) -> None:
        if isinstance(plan, CleanupPlan):
            self.view_model.start_cleanup(plan)

    @Slot()
    def refresh_recovery(self) -> None:
        if self.stack.currentIndex() == Section.RECOVERY and not self.recovery.confirming:
            self.view_model.start_recovery(quiet=True)

    @Slot(object)
    def show_recovery(self, items: tuple[RecoveryItem, ...]) -> None:
        self.recovery.set_items(items)

    @Slot(str)
    def recovery_unavailable(self, reason: str) -> None:
        self.recovery.set_refresh_error(reason)

    @Slot()
    def cancel_cleanup(self) -> None:
        self.view_model.cancel_cleanup()
        self.duplicates.cancel_button.setEnabled(False)

    @Slot(object)
    def show_progress(self, progress: object) -> None:
        if not isinstance(progress, TaskProgress):
            return
        if self.view_model.task_kind == "cleanup":
            worker = self.view_model.worker
            self.duplicates.set_progress(
                progress.stage, progress.processed, progress.total, progress.filename,
                progress.cancellable and worker is not None and not worker.cancel.is_set(),
            )
            return
        if self.view_model.task_kind != "scan":
            return
        worker = self.view_model.worker
        if worker is not None and worker.cancel.is_set():
            return
        self.scan.stage.setText(progress.stage)
        if progress.filename:
            metrics = self.scan.current_file.fontMetrics()
            self.scan.current_file.setText(metrics.elidedText(
                progress.filename, Qt.TextElideMode.ElideMiddle,
                max(self.scan.current_file.width(), 200),
            ))
            self.scan.current_file.setAccessibleDescription(progress.filename)
            self.scan.current_file.setToolTip(f"<qt>{escape(progress.filename)}</qt>")
        else:
            self.scan.current_file.clear()
            self.scan.current_file.setAccessibleDescription("")
            self.scan.current_file.setToolTip("")
        scan = progress.scan
        if scan is not None:
            self.update_scan_counters(scan.found, scan.analyzed_bytes, scan.errors, scan.skipped)
            if scan.stage == ScanStage.ANALYSIS and scan.total:
                self.scan.progress.setRange(0, scan.total)
                self.scan.progress.setValue(max(0, scan.current - 1))
            else:
                self.scan.progress.setRange(0, 0)
        elif self.scan.progress.maximum() != 0:
            self.scan.progress.setRange(0, 0)

    def update_scan_counters(self, found: int, analyzed_bytes: int, errors: int, skipped: int) -> None:
        self.scan.processed.setText(
            f"Найдено: {local_number(found)} · Объём: {compact_size(analyzed_bytes)} · "
            f"Ошибок: {local_number(errors)} · Пропусков: {local_number(skipped)}"
        )

    @Slot(float)
    def show_elapsed(self, seconds: float) -> None:
        if self.view_model.task_kind == "scan":
            self.scan.elapsed.setText(f"Прошло: {local_number(max(seconds, 0.0), 2)} с")

    @Slot(str, bool)
    def show_notice(self, message: str, error: bool) -> None:
        self.journal_notice_active = False
        self.notice_timeout.stop()
        visible_message = message[:700]
        new_error = error and (
            self.notice_label.text() != visible_message or not self.notice_label.property("error")
        )
        self.notice_label.setText(visible_message)
        self.notice_label.setProperty("error", error)
        scan_complete = message.startswith("Сканирование завершено")
        cancelled = message.startswith(("Запрошена отмена", "Сканирование отменено"))
        success = not error and message.startswith((
            "Отчёт сохранён:", "Файл показан в Finder.", "Путь скопирован.",
            "SHA-256 скопирован.",
        ))
        self.notice_label.setProperty("scanComplete", scan_complete and not error)
        self.notice_label.setProperty("scanPartial", scan_complete and error)
        self.notice_label.setProperty(
            "tone", "success" if success else "warning" if cancelled else "",
        )
        self.notice_label.style().unpolish(self.notice_label)
        self.notice_label.style().polish(self.notice_label)
        self.update_notice_visibility()
        if new_error and visible_message:
            announce_error(self.notice_label, visible_message)
        if not self.view_model.busy:
            if scan_complete or cancelled:
                self.set_scan_complete(scan_complete, limited=error)
                if scan_complete and error:
                    self.scan.stage.setText("Сканирование завершено с ограничениями")
                else:
                    self.scan.stage.setText(
                        "Сканирование завершено" if scan_complete else "Сканирование отменено"
                    )
                self.scan.current_file.setText(
                    "" if scan_complete else "Операция чтения остановлена."
                )
            elif error and self.active_kind == "scan":
                self.scan.stage.setText("Ошибка операции")
                self.scan.current_file.clear()
        elif cancelled:
            self.scan.stage.setText("Отмена сканирования")
        if success:
            self.notice_timeout.start()

    @Slot(str, bool)
    def show_journal_notice(self, message: str, error: bool) -> None:
        if not message:
            if self.journal_notice_active:
                self.clear_notice()
            return
        if self.journal_notice_active or self.notice_label.isHidden():
            self.show_notice(message, error)
            self.journal_notice_active = True

    @Slot(str)
    def show_copy_notice(self, message: str) -> None:
        if not self.view_model.busy and (
            not self.notice_label.property("error") or self.notice_label.property("scanPartial")
        ):
            self.show_notice(message, False)

    @Slot()
    def clear_notice(self) -> None:
        self.show_notice("", False)

    def update_notice_visibility(self) -> None:
        self.notice_label.setVisible(
            self.stack.currentIndex() != Section.SETTINGS and bool(self.notice_label.text())
            and not self.notice_label.property("scanComplete")
        )

    @Slot(object)
    def show_report(self, prepared: object) -> None:
        if not isinstance(prepared, PreparedReport):
            return
        self.results.set_snapshot(prepared, cleanup_enabled=self.view_model.cleanup_current)
        if self.active_kind == "scan":
            self.results.tabs.setCurrentIndex(0)
            if self.stack.currentIndex() == Section.SCAN:
                self.open_results()
                self.results.tabs.tabBar().setFocus()
        found = prepared.report.found_count
        self.update_scan_counters(
            prepared.stats.files if found is None else found, prepared.stats.logical_bytes,
            prepared.stats.issues - prepared.stats.limitations, prepared.stats.limitations,
        )

    @Slot()
    def export_json(self) -> None:
        self.choose_export(".json")

    @Slot()
    def export_markdown(self) -> None:
        self.choose_export(".md")

    def choose_export(self, extension: str) -> None:
        snapshot = self.view_model.snapshot
        if self.view_model.busy or snapshot is None:
            return
        stamp = snapshot.report.created_utc.astimezone().strftime("%Y%m%d-%H%M")
        selected, _ = QFileDialog.getSaveFileName(
            self, "Сохранить новый файл отчёта",
            f"storagecleaner-{stamp}{extension}",
            "JSON (*.json)" if extension == ".json" else "Markdown (*.md)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not selected:
            return
        destination = Path(selected)
        if not destination.suffix:
            destination = destination.with_suffix(extension)
        if destination.suffix.casefold() != extension:
            self.show_notice(f"Выберите имя с расширением {extension}.", True)
            return
        self.view_model.start_export(destination)

    @Slot()
    def refresh_icons(self) -> None:
        colors = self.theme.colors
        self.scan.add_button.setIcon(icon("add", colors.accent))
        self.scan.cancel_button.setIcon(icon("cancel", colors.muted))

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.view_model.request_close():
            self.results.release_report()
            self.view_model.snapshot = None
            self.view_model.cleanup_current = False
            self.recovery_timer.stop()
            event.accept()
        else:
            self.sidebar.setEnabled(False)
            self.update_controls()
            event.ignore()
