from collections.abc import Callable
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QSpinBox, QStyledItemDelegate, QTableView, QVBoxLayout, QWidget,
)

from core.storage_analysis import (
    FILE_PAGE_SIZE, FileCursor, FilePage, FilePages, FileQuery, FolderAnalysis, FolderUsage,
    analyze_folders, select_file_pages,
)
from models.scan_result import FileRecord, ScanResult
from qt_ui.presentation import compact_size, local_number
from qt_ui.tasks import TaskOperation, TaskOutcome, TaskThread
from qt_ui.widgets import action_button, text_label

DESCENDING = Qt.SortOrder.DescendingOrder
ASCENDING = Qt.SortOrder.AscendingOrder
SHARE_ROLE = Qt.ItemDataRole.UserRole


class StorageWorker(QObject):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.worker: TaskThread | None = None
        self.pending: tuple[TaskOperation, Callable[[TaskOutcome], None]] | None = None
        self.done: Callable[[TaskOutcome], None] | None = None

    def submit(self, operation: TaskOperation, done: Callable[[TaskOutcome], None]) -> None:
        self.cancel()
        self.pending = operation, done
        if self.worker is None:
            self.start_next()

    def start_next(self) -> None:
        if self.pending is not None:
            operation, self.done = self.pending
            self.pending = None
            self.worker = TaskThread(operation, self)
            self.worker.finished.connect(self.finish)
            self.worker.start()

    @Slot()
    def finish(self) -> None:
        worker = self.worker
        if worker is None or self.sender() is not worker:
            return
        self.worker = None
        done, self.done = self.done, None
        worker.deleteLater()
        if done is not None and not worker.cancel.is_set():
            done(worker.outcome)
        if self.worker is None:
            self.start_next()

    def cancel(self) -> None:
        self.pending = None
        self.done = None
        if self.worker is not None:
            self.worker.cancel.set()

    def shutdown(self) -> None:
        self.cancel()
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.wait()
            worker.deleteLater()


class StorageTableModel(QAbstractTableModel):
    headers: tuple[str, ...] = ()

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section] if 0 <= section < len(self.headers) else None
        return None


class FileTableModel(StorageTableModel):
    headers = ("Имя", "Логический размер", "Выделено", "Расположение", "Изменён")

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.records: tuple[FileRecord, ...] = ()

    def set_records(self, records: tuple[FileRecord, ...]) -> None:
        self.beginResetModel()
        self.records = records
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.records)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        record = self.records[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.ToolTipRole and column in (0, 3):
            return f"<qt>{escape(str(record.path))}</qt>"
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (1, 2):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        match column:
            case 0:
                return record.name
            case 1:
                return compact_size(record.size)
            case 2:
                size = record.allocated_bytes
                return compact_size(size) if size is not None else "Недоступно"
            case 3:
                return str(record.directory)
            case 4:
                try:
                    value = datetime.fromtimestamp(record.fingerprint.modified_ns // 1_000_000_000)
                    return value.strftime("%d.%m.%Y %H:%M")
                except (OSError, OverflowError, ValueError):
                    return "Недоступно"
        return None


class FolderTableModel(StorageTableModel):
    headers = ("Папка", "Логический размер", "Выделено", "Файлов", "Доля")

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.folder: FolderUsage | None = None
        self.total_bytes = 0
        self.ascending = False

    def set_folder(self, folder: FolderUsage | None, total_bytes: int, ascending: bool) -> None:
        self.beginResetModel()
        self.folder, self.total_bytes, self.ascending = folder, total_bytes, ascending
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self.folder.children) if self.folder is not None and not parent.isValid() else 0

    def item(self, index: QModelIndex) -> FolderUsage | None:
        if self.folder is None or not index.isValid():
            return None
        position = -index.row() - 1 if self.ascending else index.row()
        return self.folder.children[position]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        folder = self.item(index)
        if folder is None:
            return None
        column = index.column()
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 0:
                return f"<qt>{escape(folder.path)}</qt>"
            if column == 2 and folder.unknown_blocks:
                return f"Нет данных о блоках для {local_number(folder.unknown_blocks)} файлов."
        if role == Qt.ItemDataRole.TextAlignmentRole and column:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == SHARE_ROLE and column == 4:
            return folder.logical_bytes / self.total_bytes if self.total_bytes else 0.0
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        match column:
            case 0:
                return Path(folder.path).name if self.folder.path else folder.path
            case 1:
                return compact_size(folder.logical_bytes)
            case 2:
                return allocated_text(folder)
            case 3:
                return local_number(folder.files)
            case 4:
                if not self.total_bytes:
                    return "—"
                percent = 100 * folder.logical_bytes / self.total_bytes
                return "< 0,1 %" if 0 < percent < 0.1 else f"{local_number(percent, 1)} %"
        return None


def allocated_text(folder: FolderUsage) -> str:
    if not folder.files or folder.unknown_blocks == folder.files:
        return "Недоступно"
    size = compact_size(folder.allocated_bytes)
    return f"{size} (частично)" if folder.unknown_blocks else size


class ShareDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        share = index.data(SHARE_ROLE)
        if share:
            bar = option.rect.adjusted(4, option.rect.height() - 4, -4, -1)
            bar.setWidth(max(1, round(bar.width() * share)))
            color = option.palette.color(QPalette.ColorRole.Link)
            color.setAlpha(155)
            painter.fillRect(bar, color)


def storage_table(model: StorageTableModel, name: str, widths: tuple[int, ...]) -> QTableView:
    table = QTableView()
    table.setModel(model)
    table.setAccessibleName(name)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.verticalHeader().hide()
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    table.verticalHeader().setDefaultSectionSize(table.fontMetrics().height() + 12)
    header = table.horizontalHeader()
    header.setSectionsClickable(True)
    header.setSortIndicatorShown(True)
    header.setSortIndicator(1, DESCENDING)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column, width in enumerate(widths, 1):
        header.resizeSection(column, width)
    return table


class LargeFilesPage(QWidget):
    reveal = Signal(object)
    copied = Signal(str)

    def __init__(self, worker: StorageWorker) -> None:
        super().__init__()
        self.worker = worker
        self.report: ScanResult | None = None
        self.page: FilePage | None = None
        self.cached_pages: dict[FileCursor | None, FilePage] = {}
        self.cursors: list[FileCursor | None] = [None]
        self.directory: Path | None = None
        self.root: Path | None = None
        self.ascending = False
        self.active = False
        self.reveal_enabled = True
        self.model = FileTableModel(self)
        self.table = storage_table(self.model, "Крупные файлы", (161, 116, 184, 136))
        self.table.setAccessibleDescription("Сортировка по заголовку «Логический размер»")
        self.table.horizontalHeader().sectionClicked.connect(self.sort)
        self.table.selectionModel().currentChanged.connect(self.update_actions)
        self.table.selectionModel().selectionChanged.connect(self.update_actions)

        self.minimum = QSpinBox()
        self.minimum.setRange(0, 2_147_483_647)
        self.minimum.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.minimum.setSuffix(" MiB")
        self.minimum.setAccessibleName("Минимальный логический размер в MiB")
        self.minimum.setKeyboardTracking(False)
        self.name, self.extension, self.path = (
            self.filter_field(title) for title in ("Имя файла", "Расширение", "Путь")
        )
        grid = QGridLayout()
        for position, (label, field) in enumerate((
            ("&От", self.minimum), ("&Имя", self.name), ("&Расширение", self.extension), ("&Путь", self.path),
        )):
            row, column = divmod(position, 2)
            caption = QLabel(label)
            caption.setBuddy(field)
            grid.addWidget(caption, row, column * 2)
            grid.addWidget(field, row, column * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 2)
        self.scope_note = text_label("", "muted", True)
        self.scope_note.hide()
        self.clear_scope = action_button("По всем папкам")
        self.clear_scope.hide()
        self.clear_scope.clicked.connect(self.reset_directory)
        scope = QHBoxLayout()
        scope.addWidget(self.scope_note, 1)
        scope.addWidget(self.clear_scope)

        self.previous = action_button("Назад")
        self.next = action_button("Далее")
        self.previous.setAccessibleName("Предыдущая страница файлов")
        self.next.setAccessibleName("Следующая страница файлов")
        self.previous.clicked.connect(self.previous_page)
        self.next.clicked.connect(self.next_page)
        self.copy_button = action_button("Копировать путь")
        self.copy_button.clicked.connect(self.copy_path)
        self.finder_button = action_button("Показать в Finder")
        self.finder_button.clicked.connect(self.show_in_finder)
        self.copy_action = QAction(self.table)
        self.copy_action.setShortcut(QKeySequence.StandardKey.Copy)
        self.copy_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.copy_action.triggered.connect(self.copy_path)
        self.table.addAction(self.copy_action)
        navigation = QHBoxLayout()
        for button in (self.previous, self.next):
            navigation.addWidget(button)
        navigation.addStretch()
        navigation.addWidget(self.copy_button)
        navigation.addWidget(self.finder_button)
        self.status = text_label("", "muted", True)
        self.retry = action_button("Загрузить")
        self.retry.clicked.connect(self.load)
        self.cancel_button = action_button("Отменить")
        self.cancel_button.clicked.connect(self.cancel)
        feedback = QHBoxLayout()
        feedback.addWidget(self.status, 1)
        feedback.addWidget(self.retry)
        feedback.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addLayout(scope)
        layout.addWidget(self.table, 1)
        layout.addLayout(navigation)
        layout.addLayout(feedback)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(200)
        self.debounce.timeout.connect(self.load)
        self.minimum.valueChanged.connect(self.filters_changed)
        for field in (self.name, self.extension, self.path):
            field.textChanged.connect(self.filters_changed)
        self.set_report(None)

    def filter_field(self, title: str) -> QLineEdit:
        field = QLineEdit()
        field.setAccessibleName(title)
        return field

    def set_report(self, report: ScanResult | None) -> None:
        self.report = report
        self.set_directory(None, None)
        self.clear_page()
        self.status.clear()
        self.retry.hide()
        self.cancel_button.hide()

    def clear_page(self) -> None:
        self.debounce.stop()
        self.page = None
        self.cached_pages.clear()
        self.cursors = [None]
        self.model.set_records(())
        self.update_actions()

    def set_directory(self, directory: Path | None, root: Path | None) -> None:
        self.directory, self.root = directory, root
        self.scope_note.setText(f"Файлы непосредственно в {directory}" if directory else "")
        self.scope_note.setVisible(directory is not None)
        self.clear_scope.setVisible(directory is not None)

    @Slot()
    def reset_directory(self) -> None:
        self.set_directory(None, None)
        self.filters_changed()

    def activate(self) -> None:
        self.active = True
        if self.page is None:
            self.load()

    def deactivate(self) -> None:
        self.active = False
        self.debounce.stop()

    @Slot()
    def filters_changed(self) -> None:
        self.clear_page()
        if self.active:
            self.worker.cancel()
            self.status.setText("Подготовка выборки…")
            self.retry.hide()
            self.cancel_button.show()
            self.debounce.start()

    @Slot(int)
    def sort(self, column: int) -> None:
        if column == 1:
            self.ascending = not self.ascending
        self.table.horizontalHeader().setSortIndicator(1, ASCENDING if self.ascending else DESCENDING)
        if column == 1:
            self.clear_page()
            self.load()

    @Slot()
    def load(self) -> None:
        if not self.active or self.report is None:
            return
        self.debounce.stop()
        query = FileQuery(
            self.minimum.value() * 1024**2, self.name.text(), self.extension.text(),
            self.path.text(), self.ascending, self.directory, self.root,
        )
        inventory = self.report.inventory
        cursor = self.cursors[-1]
        if cursor in self.cached_pages:
            self.show_page(self.cached_pages[cursor])
            return
        self.page = None
        self.model.set_records(())
        self.status.setText("Подготовка выборки…")
        self.retry.hide()
        self.cancel_button.show()
        self.update_actions()
        self.worker.submit(lambda cancel, _: select_file_pages(inventory, query, cancel, cursor), self.loaded)

    def loaded(self, outcome: TaskOutcome) -> None:
        self.cancel_button.hide()
        result = outcome.value
        if not isinstance(result, FilePages):
            self.status.setText(outcome.error or "Выборка отменена.")
            self.retry.show()
            return
        self.cached_pages.clear()
        cursor = self.cursors[-1]
        for page in result.pages:
            self.cached_pages[cursor] = page
            cursor = page.next_cursor
        self.show_page(result.pages[0])

    def show_page(self, page: FilePage) -> None:
        self.page = page
        self.model.set_records(page.records)
        start = (len(self.cursors) - 1) * FILE_PAGE_SIZE + 1
        end = start + len(page.records) - 1
        self.status.setText(
            f"{local_number(start)}–{local_number(end)} из {local_number(page.matches)}"
            if page.records else "Подходящих файлов нет."
        )
        self.table.scrollToTop()
        self.update_actions()

    @Slot()
    def cancel(self) -> None:
        self.debounce.stop()
        self.worker.cancel()
        self.status.setText("Выборка отменена.")
        self.cancel_button.hide()
        self.retry.show()

    @Slot()
    def previous_page(self) -> None:
        if self.page is not None and len(self.cursors) > 1:
            self.cursors.pop()
            self.load()

    @Slot()
    def next_page(self) -> None:
        if self.page is not None and self.page.next_cursor is not None:
            self.cursors.append(self.page.next_cursor)
            self.load()

    def selected(self) -> FileRecord | None:
        current = self.table.currentIndex()
        if current.isValid() and self.table.selectionModel().isSelected(current):
            return self.model.records[current.row()]
        return None

    @Slot()
    def update_actions(self) -> None:
        record = self.selected()
        self.previous.setEnabled(self.page is not None and len(self.cursors) > 1)
        self.next.setEnabled(self.page is not None and self.page.next_cursor is not None)
        self.copy_button.setEnabled(record is not None)
        self.copy_action.setEnabled(record is not None)
        self.finder_button.setEnabled(record is not None and self.reveal_enabled)

    @Slot()
    def copy_path(self) -> None:
        record = self.selected()
        if record is not None:
            QApplication.clipboard().setText(str(record.path))
            self.copied.emit("Путь скопирован.")

    @Slot()
    def show_in_finder(self) -> None:
        record = self.selected()
        if record is not None and self.reveal_enabled:
            self.reveal.emit(record)


class FoldersPage(QWidget):
    open_files = Signal(object, object)

    def __init__(self, worker: StorageWorker) -> None:
        super().__init__()
        self.worker = worker
        self.report: ScanResult | None = None
        self.analysis: FolderAnalysis | None = None
        self.trail: list[FolderUsage] = []
        self.ascending = False
        self.active = False
        self.model = FolderTableModel(self)
        self.table = storage_table(self.model, "Папки по логическому размеру", (161, 160, 90, 110))
        self.table.setAccessibleDescription(
            "Enter открывает папку. Доля рассчитывается от общего логического объёма инвентаризации."
        )
        self.table.setItemDelegateForColumn(4, ShareDelegate(self.table))
        self.table.doubleClicked.connect(self.open_folder)
        self.table.installEventFilter(self)
        self.table.horizontalHeader().sectionClicked.connect(self.sort)
        self.back = action_button("На уровень выше")
        self.back.clicked.connect(self.go_back)
        self.location = text_label("Папки сканирования")
        self.location.setMinimumWidth(0)
        self.files = action_button("Файлы в этой папке")
        self.files.clicked.connect(self.show_files)
        breadcrumbs = QHBoxLayout()
        breadcrumbs.addWidget(self.back)
        breadcrumbs.addWidget(self.location, 1)
        breadcrumbs.addWidget(self.files)
        self.info = text_label("", "muted", True)
        self.capacity = text_label("", "muted", True)
        self.containers = action_button("Контейнеры APFS…")
        self.containers.clicked.connect(self.show_containers)
        space = QHBoxLayout()
        space.addWidget(self.capacity, 1)
        space.addWidget(self.containers)
        self.status = text_label("", "muted", True)
        self.retry = action_button("Загрузить")
        self.retry.clicked.connect(self.load)
        self.cancel_button = action_button("Отменить")
        self.cancel_button.clicked.connect(self.cancel)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.retry)
        footer.addWidget(self.cancel_button)
        layout = QVBoxLayout(self)
        layout.addLayout(breadcrumbs)
        layout.addWidget(self.info)
        layout.addLayout(space)
        layout.addWidget(self.table, 1)
        layout.addLayout(footer)
        self.set_report(None)

    def set_report(self, report: ScanResult | None) -> None:
        self.report = report
        self.analysis = None
        self.trail.clear()
        self.model.set_folder(None, 0, self.ascending)
        self.set_location("")
        self.info.clear()
        self.capacity.clear()
        self.containers.hide()
        self.back.setEnabled(False)
        self.files.setEnabled(False)
        self.status.clear()
        self.retry.hide()
        self.cancel_button.hide()

    def activate(self) -> None:
        self.active = True
        if self.analysis is None:
            self.load()

    def deactivate(self) -> None:
        self.active = False

    @Slot()
    def load(self) -> None:
        report = self.report
        if not self.active or report is None:
            return
        self.status.setText("Подсчёт размеров папок…")
        self.retry.hide()
        self.cancel_button.show()
        self.worker.submit(lambda cancel, _: analyze_folders(report, cancel), self.loaded)

    def loaded(self, outcome: TaskOutcome) -> None:
        self.cancel_button.hide()
        analysis = outcome.value
        if not isinstance(analysis, FolderAnalysis):
            self.status.setText(outcome.error or "Подсчёт отменён.")
            self.retry.show()
            return
        self.analysis = analysis
        capacities = analysis.capacities
        self.containers.setVisible(len(capacities) > 1)
        if len(capacities) == 1:
            capacity = capacities[0]
            self.capacity.setText(
                f"Контейнер APFS · Свободно {compact_size(capacity.free_bytes)} из {compact_size(capacity.total_bytes)}"
            )
            self.capacity.setToolTip(capacity.container_uuid)
        else:
            self.capacity.setText("Ёмкость и свободное место APFS недоступны." if not capacities
                                  else f"Контейнеров APFS со сведениями о ёмкости: {local_number(len(capacities))}")
            self.capacity.setToolTip("")
        self.show_level()

    def set_location(self, path: str) -> None:
        label = path or "Папки сканирования"
        display = self.location.fontMetrics().elidedText(
            label, Qt.TextElideMode.ElideMiddle, max(100, self.location.width()),
        )
        self.location.setText(display)
        self.location.setAccessibleName(label)
        self.location.setToolTip(f"<qt>{escape(label)}</qt>")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.set_location(self.trail[-1].path if self.trail else "")

    def show_level(self) -> None:
        if self.analysis is None:
            return
        total = self.analysis.total
        folder = self.trail[-1] if self.trail else total
        self.model.set_folder(folder, total.logical_bytes, self.ascending)
        self.set_location(folder.path)
        self.back.setEnabled(bool(self.trail))
        self.files.setEnabled(folder.direct_paths > 0)
        self.info.setText(
            f"Логический объём  {compact_size(folder.logical_bytes)} · "
            f"Выделено по метаданным  {allocated_text(folder)} · Файлов  {local_number(folder.files)}"
        )
        messages = []
        if not folder.children:
            messages.append("Вложенных папок с файлами нет.")
        if folder.unknown_blocks:
            messages.append(f"Нет данных о блоках для {local_number(folder.unknown_blocks)} файлов.")
        if self.analysis.incomplete:
            messages.append("Покрытие неполное. См. вкладку «Ограничения».")
        self.status.setText(" ".join(messages))
        self.table.scrollToTop()

    @Slot(int)
    def sort(self, column: int) -> None:
        if column == 1:
            self.ascending = not self.ascending
        self.table.horizontalHeader().setSortIndicator(1, ASCENDING if self.ascending else DESCENDING)
        if column == 1:
            self.show_level()

    @Slot(QModelIndex)
    def open_folder(self, index: QModelIndex) -> None:
        folder = self.model.item(index)
        if folder is not None:
            self.trail.append(folder)
            self.show_level()
            if self.model.rowCount():
                self.table.setCurrentIndex(self.model.index(0, 0))
            elif self.files.isEnabled():
                self.files.setFocus()
            else:
                self.back.setFocus()

    def eventFilter(self, watched, event) -> bool:
        if (watched is self.table and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            self.open_folder(self.table.currentIndex())
            return True
        return super().eventFilter(watched, event)

    @Slot()
    def go_back(self) -> None:
        if self.trail:
            self.trail.pop()
            self.show_level()
            if self.model.rowCount():
                self.table.setCurrentIndex(self.model.index(0, 0))
                self.table.setFocus()

    @Slot()
    def show_files(self) -> None:
        if self.trail:
            self.open_files.emit(Path(self.trail[-1].path), Path(self.trail[0].path))

    @Slot()
    def show_containers(self) -> None:
        if self.analysis is None:
            return
        details = "\n\n".join(
            f"{capacity.container_uuid}\nСвободно {compact_size(capacity.free_bytes)} "
            f"из {compact_size(capacity.total_bytes)}" for capacity in self.analysis.capacities
        )
        QMessageBox.information(self, "Контейнеры APFS", details)

    @Slot()
    def cancel(self) -> None:
        self.worker.cancel()
        self.status.setText("Подсчёт отменён.")
        self.cancel_button.hide()
        self.retry.show()
