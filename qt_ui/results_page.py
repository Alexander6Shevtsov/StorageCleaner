from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QMenu, QStackedWidget, QTabWidget, QVBoxLayout, QWidget

from models.scan_result import ScanScope
from qt_ui.duplicates_page import DuplicatesPage
from qt_ui.presentation import PreparedReport, compact_size, count_phrase, local_date, local_number
from qt_ui.storage_pages import FoldersPage, LargeFilesPage, StorageWorker
from qt_ui.theme import ThemeManager
from qt_ui.widgets import Panel, ResultTable, action_button, text_label


class ResultsPage(QWidget):
    metric_titles = ("Проверено файлов", "Логический объём", "Логический объём копий")
    select_folder = Signal()
    scan_requested = Signal()

    def __init__(self, theme: ThemeManager, durable_journal: bool) -> None:
        super().__init__()
        self.snapshot: PreparedReport | None = None
        self.cleanup_available = False
        self.stack = QStackedWidget()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)

        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.addWidget(text_label("Здесь появятся результаты после первого сканирования.", "muted", True))
        self.scan_button = action_button("К сканированию", True)
        self.scan_button.clicked.connect(self.scan_requested)
        empty_layout.addWidget(self.scan_button, 0, Qt.AlignmentFlag.AlignLeft)
        empty_layout.addStretch()
        self.stack.addWidget(empty)

        content = QWidget()
        results_layout = QVBoxLayout(content)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(10)
        toolbar = QHBoxLayout()
        self.summary = text_label("", "muted", True)
        toolbar.addWidget(self.summary, 1)
        self.export_button = action_button("Сохранить отчёт")
        self.export_menu = QMenu(self.export_button)
        self.export_button.setMenu(self.export_menu)
        toolbar.addWidget(self.export_button)
        results_layout.addLayout(toolbar)

        metrics = Panel()
        metrics.content.setContentsMargins(16, 10, 16, 10)
        metric_row = QHBoxLayout()
        metric_row.setSpacing(16)
        self.metrics = []
        for title in self.metric_titles:
            column = QVBoxLayout()
            column.setSpacing(2)
            value = text_label("", "metric")
            self.metrics.append(value)
            column.addWidget(value)
            column.addWidget(text_label(title, "muted", True))
            metric_row.addLayout(column, 1)
        metrics.content.addLayout(metric_row)
        results_layout.addWidget(metrics)
        self.storage_note = text_label(
            "Логический объём копий не показывает, сколько места освободится на диске.",
            "muted", True,
        )
        results_layout.addWidget(self.storage_note)

        followup = QHBoxLayout()
        self.followup = text_label("", wrap=True)
        followup.addWidget(self.followup, 1)
        self.folder_button = action_button("Выбрать папку и сканировать…", True)
        self.folder_button.clicked.connect(self.select_folder)
        followup.addWidget(self.folder_button)
        self.followup_area = QWidget()
        followup.setContentsMargins(0, 0, 0, 0)
        self.followup_area.setLayout(followup)
        results_layout.addWidget(self.followup_area)

        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Виды результатов")
        self.duplicates = DuplicatesPage(theme, durable_journal)
        self.storage_worker = StorageWorker(self)
        self.large_files = LargeFilesPage(self.storage_worker)
        self.folders = FoldersPage(self.storage_worker)
        self.issues = ResultTable(theme)
        self.issues.set_category(2)
        self.tabs.addTab(self.duplicates, "Дубликаты")
        self.tabs.addTab(self.large_files, "Крупные файлы")
        self.tabs.addTab(self.folders, "Папки")
        self.tabs.addTab(self.issues, "Ограничения")
        self.tabs.currentChanged.connect(self.activate_tab)
        self.folders.open_files.connect(self.open_folder_files)
        results_layout.addWidget(self.tabs, 1)
        self.stack.addWidget(content)

    def set_snapshot(self, snapshot: PreparedReport, *, cleanup_enabled: bool) -> None:
        self.storage_worker.cancel()
        self.snapshot = snapshot
        stats = snapshot.stats
        report = snapshot.report
        scope = report.scope.title
        if report.scope == ScanScope.FOLDERS and report.scan_roots:
            if len(report.scan_roots) == 1:
                folder = report.scan_roots[0]
                scope = f"Папка «{folder.name or folder.anchor}»"
            else:
                scope = count_phrase(len(report.scan_roots), "выбранная папка", "выбранные папки", "выбранных папок")
        self.summary.setText(f"{scope} · {local_date(report.created_utc)}")
        sample = "<br>".join(escape(folder) for folder in report.folders[:8])
        if len(report.folders) > 8:
            sample += "<br>… Полный список доступен в отчёте."
        self.summary.setToolTip(f"<qt>{sample}</qt>" if sample else "")
        values = (
            local_number(stats.files), compact_size(stats.logical_bytes),
            compact_size(stats.duplicate_bytes),
        )
        for label, title, value in zip(self.metrics, self.metric_titles, values, strict=True):
            label.setText(value)
            label.setAccessibleName(f"{title} · {value}")
        self.duplicates.set_snapshot(snapshot, cleanup_enabled=cleanup_enabled)
        self.large_files.set_report(report)
        self.folders.set_report(report)
        self.issues.set_groups(snapshot.issues)
        self.issues.empty.setText("Ошибок и ограничений не обнаружено.")
        self.tabs.setTabText(0, f"Дубликаты · {local_number(stats.duplicate_groups)}")
        self.tabs.setTabText(self.tabs.indexOf(self.issues), f"Ограничения · {local_number(stats.issues)}")
        self.update_storage_note()
        self.set_cleanup_available(cleanup_enabled)
        self.stack.setCurrentIndex(1)
        if self.isVisible():
            self.activate_tab()

    def update_storage_note(self) -> None:
        if self.snapshot is None:
            return
        if self.tabs.currentWidget() in (self.large_files, self.folders):
            report = self.snapshot.report
            partial = self.tabs.currentWidget() is self.large_files and (
                report.issues or (report.found_count is not None and report.found_count > report.file_count)
            )
            self.storage_note.setText(
                "Выделенное место рассчитано по метаданным. Объём освобождаемого места неизвестен."
                + (" Покрытие неполное." if partial else "")
            )
        else:
            self.storage_note.setText(
                "Логический объём копий не показывает, сколько места освободится на диске."
                + (" Здесь показана часть строк. Все строки включены в отчёт." if self.snapshot.tables_truncated else "")
            )

    def activate_tab(self) -> None:
        self.storage_worker.cancel()
        self.large_files.deactivate()
        self.folders.deactivate()
        self.update_storage_note()
        self.set_cleanup_available(self.cleanup_available)
        page = self.tabs.currentWidget()
        if self.isVisible() and page in (self.large_files, self.folders):
            page.activate()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.activate_tab()

    def hideEvent(self, event) -> None:
        self.storage_worker.cancel()
        self.large_files.deactivate()
        self.folders.deactivate()
        super().hideEvent(event)

    def release_report(self) -> None:
        self.storage_worker.shutdown()
        self.snapshot = None
        self.cleanup_available = False
        self.large_files.set_report(None)
        self.folders.set_report(None)
        self.duplicates.report = None
        self.duplicates.model.set_selection(None, ())
        self.issues.set_groups(())
        self.stack.setCurrentIndex(0)

    def open_folder_files(self, directory: Path, root: Path) -> None:
        self.large_files.clear_page()
        self.large_files.set_directory(directory, root)
        self.tabs.setCurrentWidget(self.large_files)
        self.large_files.table.setFocus()

    def set_cleanup_available(self, enabled: bool) -> None:
        self.cleanup_available = enabled
        if self.snapshot is None:
            return
        automatic = self.snapshot.report.scope != ScanScope.FOLDERS
        self.followup_area.setVisible(not enabled and self.tabs.currentWidget() is self.duplicates)
        self.followup.setText(
            "Чтобы очистить дубликаты, выберите конкретную папку и проверьте её отдельно."
            if automatic else
            "Для переноса копий в корзину нужно заново просканировать папку."
        )

    def invalidate(self) -> None:
        self.duplicates.invalidate()
        self.set_cleanup_available(False)
