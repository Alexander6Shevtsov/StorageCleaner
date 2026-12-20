from collections.abc import Callable
from html import escape

from PySide6.QtCore import (
    QModelIndex, QPersistentModelIndex, QPoint, QSignalBlocker, Qt, QTimer, QUrl,
    Signal, Slot,
)
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextBrowser,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from qt_ui.icons import icon
from qt_ui.presentation import RowGroup, TableRow, local_number
from qt_ui.table_models import (
    MATCH_ROLE, ModelIndex, PagedResultFilterModel, ResultFilterModel, ResultTreeModel,
)
from qt_ui.theme import ThemeManager, fixed_font


def text_label(text: str, role: str = "", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if role:
        label.setProperty("role", role)
    return label


def announce_error(widget: QWidget, message: str) -> None:
    if widget.isVisible() and QAccessible.isActive():
        event = QAccessibleAnnouncementEvent(widget, message)
        event.setPoliteness(QAccessible.AnnouncementPoliteness.Assertive)
        QAccessible.updateAccessibility(event)


def action_button(text: str, primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setProperty("primary", primary)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setMinimumHeight(38)
    return button


class Panel(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("panel")
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(22, 20, 22, 20)
        self.content.setSpacing(14)


def disclosure(title: str, content: QWidget) -> QToolButton:
    button = QToolButton()
    button.setText(title)
    button.setCheckable(True)
    button.setArrowType(Qt.ArrowType.RightArrow)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    content.hide()

    def toggle(expanded: bool) -> None:
        button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        content.setVisible(expanded)

    button.toggled.connect(toggle)
    return button


class LocalTextBrowser(QTextBrowser):
    def __init__(self) -> None:
        super().__init__()
        family = fixed_font().family().replace("\\", "\\\\").replace('"', '\\"')
        self.document().setDefaultStyleSheet(f'.checksum {{ font-family: "{family}" }}')

    @staticmethod
    def checksum_html(value: str) -> str:
        return f'<span class="checksum">{escape(value)}</span>'

    def loadResource(self, resource_type: int, name: QUrl | str, /) -> None:
        return None


class MatchDelegate(QStyledItemDelegate):
    def __init__(
        self, proxy: ResultFilterModel, theme: ThemeManager, parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.proxy = proxy
        self.theme = theme

    def initStyleOption(self, option: QStyleOptionViewItem, index: ModelIndex, /) -> None:
        super().initStyleOption(option, index)
        if not self.proxy.query:
            return
        value = index.data(MATCH_ROLE)
        if isinstance(value, str) and self.proxy.query in value.casefold():
            option.backgroundBrush = QBrush(QColor(self.theme.colors.selected))
            font = QFont(option.font)
            font.setUnderline(True)
            option.font = font


class ResultTable(QWidget):
    reveal = Signal(object)
    inspect_archive = Signal(object)
    copied = Signal(str)

    def __init__(
        self, theme: ThemeManager, filters: bool = False, archives: bool = False,
        model_type: type[ResultTreeModel] = ResultTreeModel, *, paged: bool = False,
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        controls = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по имени или пути")
        self.search.setAccessibleName("Поиск в результатах")
        self.search.setClearButtonEnabled(True)
        controls.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setAccessibleName("Фильтр групп дубликатов")
        for title, criterion in (
            ("Все группы", "all"), ("С лишними копиями", "savings"),
            ("3 и более копий", "multiple"), ("Пустые файлы", "empty"),
        ):
            self.filter.addItem(title, criterion)
        controls.addWidget(self.filter)
        layout.addLayout(controls)
        if not filters:
            self.filter.hide()
        self.model = model_type(self)
        self.pager = PagedResultFilterModel(self.model, self) if paged else None
        self.proxy = self.pager or ResultFilterModel(self)
        if self.pager is None:
            self.proxy.setSourceModel(self.model)
        self.tree = QTreeView()
        self.tree.setModel(self.proxy)
        self.tree.setItemDelegate(MatchDelegate(self.proxy, theme, self.tree))
        self.tree.setAccessibleName("Таблица результатов анализа")
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.setSelectionBehavior(QTreeView.SelectionBehavior.SelectRows)
        self.tree.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)
        self.tree.setIndentation(26)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.show_menu)
        self.tree.setColumnHidden(3, True)
        self.tree.setColumnHidden(6, True)
        for column, width in enumerate((140, 120, 94, 122, 59, 96, 180)):
            self.tree.setColumnWidth(column, width)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setMinimumSectionSize(48)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.archive_button = action_button("Записи архива")
        self.archive_button.clicked.connect(self.open_archive)
        self.archive_button.setEnabled(False)
        controls.addWidget(self.archive_button)
        if not archives:
            self.archive_button.hide()
        self.empty = text_label(
            "Результатов пока нет.",
            "muted", True,
        )
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(92)
        self.table_stack = QStackedWidget()
        self.table_stack.addWidget(self.tree)
        self.table_stack.addWidget(self.empty)
        self.counter = text_label("", "muted")
        self.details = LocalTextBrowser()
        self.details.setOpenLinks(False)
        self.details.setOpenExternalLinks(False)
        self.details.setAccessibleName("Подробности выбранного результата")
        self.details.setPlaceholderText(
            "Раскройте группу стрелкой. Выберите строку для полных сведений."
        )
        self.detail_row: TableRow | None = None
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)
        splitter.addWidget(self.table_stack)
        splitter.addWidget(self.details)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([350, 125])
        layout.addWidget(splitter, 1)
        footer = QHBoxLayout()
        footer.addWidget(self.counter, 1)
        self.group_page = QSpinBox()
        self.group_page.setAccessibleName("Страница групп")
        self.group_page.setPrefix("Группы · ")
        self.group_page.setKeyboardTracking(False)
        self.group_page.valueChanged.connect(self.show_group_page)
        self.group_page.hide()
        footer.addWidget(self.group_page)
        self.file_page = QSpinBox()
        self.file_page.setAccessibleName("Страница файлов выбранной группы")
        self.file_page.setPrefix("Файлы · ")
        self.file_page.setKeyboardTracking(False)
        self.file_page.valueChanged.connect(self.show_file_page)
        self.file_page.hide()
        footer.addWidget(self.file_page)
        self.load_more_button = action_button("Показать ещё файлы")
        self.load_more_button.setAccessibleName("Загрузить следующие файлы выбранной группы")
        self.load_more_button.hide()
        self.load_more_button.clicked.connect(self.load_more_children)
        footer.addWidget(self.load_more_button)
        self.details_button = disclosure("Подробности", self.details)
        footer.addWidget(self.details_button)
        layout.addLayout(footer)
        QWidget.setTabOrder(self.tree, self.group_page)
        QWidget.setTabOrder(self.group_page, self.file_page)
        QWidget.setTabOrder(self.file_page, self.load_more_button)
        QWidget.setTabOrder(self.load_more_button, self.details_button)
        QWidget.setTabOrder(self.details_button, self.details)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(180)
        self.search.textChanged.connect(self.schedule_search)
        self.search_timer.timeout.connect(self.apply_search)
        self.filter.currentIndexChanged.connect(self.apply_filter)
        self.proxy.modelReset.connect(self.refresh_count)
        self.proxy.rowsRemoved.connect(self.refresh_root_count)
        self.proxy.rowsInserted.connect(self.refresh_root_count)
        self.proxy.layoutChanged.connect(self.refresh_count)
        self.model.child_availability_changed.connect(self.refresh_fetch_button)
        self.tree.expanded.connect(self.refresh_fetch_button)
        self.tree.collapsed.connect(self.refresh_fetch_button)
        selection = self.tree.selectionModel()
        selection.currentChanged.connect(self.selection_changed)
        selection.selectionChanged.connect(self.selection_changed)
        self.theme = theme
        theme.changed.connect(self.refresh_icons)
        self.refresh_icons()
        self.refresh_count()

    @Slot()
    def refresh_icons(self) -> None:
        colors = self.theme.colors
        self.model.file_icons = {
            symbol: icon(
                symbol, colors.warning if symbol == "warning" else colors.accent
            )
            for symbol in ("warning", "duplicates", "zip", "reports")
        }
        self.tree.viewport().update()
        self.render_details(self.detail_row)

    def set_category(self, mode: int) -> None:
        for column in (4, 5):
            self.tree.setColumnHidden(column, mode >= 2 or (column == 5 and mode == 1))
        self.tree.setColumnHidden(2, mode == 1)
        self.tree.setColumnHidden(6, mode < 2)

    def selected_row(self) -> TableRow | None:
        current = self.tree.currentIndex()
        if not self.tree.selectionModel().isSelected(current):
            return None
        return self.model.row_data(self.proxy.mapToSource(current))

    @Slot()
    def open_archive(self) -> None:
        record = self.selected_row()
        if record is not None and record.record is not None and record.record.archive:
            self.inspect_archive.emit(record.record)

    @Slot(QPoint)
    def show_menu(self, point: QPoint) -> None:
        index = self.tree.indexAt(point)
        if not index.isValid():
            return
        self.tree.setCurrentIndex(index)
        entry = self.selected_row()
        if entry is None:
            return
        menu = QMenu(self.tree)
        reveal = menu.addAction("Показать в Finder")
        path_action = menu.addAction("Копировать путь")
        hash_action = menu.addAction("Копировать SHA-256")
        record = entry.record
        reveal.setEnabled(record is not None)
        path_action.setEnabled(record is not None)
        hash_action.setEnabled(bool(entry.digest))
        selected = menu.exec(self.tree.viewport().mapToGlobal(point))
        menu.deleteLater()
        if selected == reveal and record is not None:
            self.reveal.emit(record)
        elif selected == path_action and record is not None:
            QApplication.clipboard().setText(str(record.path))
            self.copied.emit("Путь скопирован.")
        elif selected == hash_action:
            QApplication.clipboard().setText(entry.digest)
            self.copied.emit("SHA-256 скопирован.")

    def set_groups(self, groups: tuple[RowGroup, ...]) -> None:
        if groups is self.model.groups:
            return
        self.tree.selectionModel().clear()
        self.model.set_groups(groups)
        self.selection_changed()
        self.refresh_count()

    @Slot()
    def schedule_search(self) -> None:
        self.search_timer.start()

    @Slot()
    def apply_search(self) -> None:
        self.search_timer.stop()
        self.update_filter(lambda: self.proxy.set_query(self.search.text()))

    @Slot()
    def apply_filter(self) -> None:
        criterion = self.filter.currentData()
        if isinstance(criterion, str):
            self.update_filter(lambda: self.proxy.set_criterion(criterion))

    def update_filter(self, change: Callable[[], None]) -> None:
        selection = self.tree.selectionModel()
        selected = self.tree.currentIndex()
        previous = QPersistentModelIndex(
            self.proxy.mapToSource(selected)
        ) if selection.isSelected(selected) else QPersistentModelIndex()
        change()
        current = self.proxy.mapFromSource(previous)
        if current.isValid():
            self.tree.setCurrentIndex(current)
        else:
            selection.clear()
        self.selection_changed()
        self.tree.viewport().update()
        self.refresh_count()

    @Slot(QModelIndex, int, int)
    def refresh_root_count(self, parent: QModelIndex, first: int, last: int) -> None:
        if not parent.isValid():
            self.refresh_count()

    def selected_group_index(self) -> QModelIndex:
        current = self.tree.currentIndex()
        if not current.isValid() or not self.tree.selectionModel().isSelected(current):
            return QModelIndex()
        parent = current.parent()
        return parent if parent.isValid() else self.proxy.index(current.row(), 0)

    @Slot(int)
    def show_group_page(self, value: int) -> None:
        if self.pager is not None:
            self.update_filter(lambda: self.pager.go_to_page(value - 1))
            self.tree.scrollToTop()

    @Slot(int)
    def show_file_page(self, value: int) -> None:
        if self.pager is None:
            return
        group = QPersistentModelIndex(self.selected_group_index())
        if not group.isValid():
            return
        self.tree.expand(group)
        start = (value - 1) * self.pager.files_per_page
        self.update_filter(lambda: self.pager.show_files(group, start))
        if group.isValid() and not self.selected_group_index().isValid():
            self.tree.setCurrentIndex(group)
        self.refresh_fetch_button()

    @Slot()
    def refresh_fetch_button(self) -> None:
        parent = self.selected_group_index()
        if self.pager is not None:
            page = self.model.child_page(self.proxy.mapToSource(parent))
            self.file_page.setVisible(page is not None)
            self.load_more_button.setVisible(page is not None and page[0] + self.pager.files_per_page < page[2])
            if page is not None:
                start, loaded, total = page
                size = self.pager.files_per_page
                with QSignalBlocker(self.file_page):
                    count = (total + size - 1) // size
                    self.file_page.setRange(1, count)
                    self.file_page.setValue(start // size + 1)
                    self.file_page.setSuffix(f" из {local_number(count)}")
                self.load_more_button.setText("Следующие файлы" if loaded else "Показать файлы")
            return
        available = parent.isValid() and self.proxy.canFetchMore(parent)
        self.load_more_button.setVisible(available)
        self.load_more_button.setEnabled(available)
        if available:
            source_parent = self.proxy.mapToSource(parent)
            total = len(self.model.group_at(source_parent.row()).children)
            loaded = self.proxy.rowCount(parent)
            remaining = total - loaded
            self.load_more_button.setText(
                f"Показать ещё {local_number(min(remaining, self.model.child_fetch_size))}"
            )
            self.load_more_button.setToolTip(
                f"В выбранной группе показано {local_number(loaded)} из {local_number(total)} файлов. "
                "Загрузка строк не изменяет выбор для очистки."
            )

    @Slot()
    def load_more_children(self) -> None:
        parent = self.selected_group_index()
        if self.pager is not None:
            state = self.model.child_page(self.proxy.mapToSource(parent))
            if state is not None:
                start, loaded, _ = state
                if loaded:
                    self.show_file_page(start // self.pager.files_per_page + 2)
                else:
                    self.tree.expand(parent)
            return
        if parent.isValid() and self.proxy.canFetchMore(parent):
            if self.tree.isExpanded(parent):
                self.proxy.fetchMore(parent)
            else:
                self.tree.expand(parent)
        self.refresh_fetch_button()

    @Slot()
    def refresh_count(self) -> None:
        count = self.proxy.rowCount()
        total = len(self.model.groups)
        if self.pager is not None:
            start = self.pager.page_start
            self.counter.setText(
                f"Группы {local_number(start + 1)}–{local_number(start + count)} из {local_number(self.pager.match_count)}"
                if count else "Групп: 0"
            )
            with QSignalBlocker(self.group_page):
                self.group_page.setRange(1, self.pager.page_count)
                self.group_page.setValue(self.pager.page + 1)
                self.group_page.setSuffix(f" из {local_number(self.pager.page_count)}")
            self.group_page.setVisible(self.pager.page_count > 1)
        else:
            self.counter.setText(f"Показано: {count} из {total}")
        self.table_stack.setCurrentIndex(0 if count else 1)
        if self.model.groups:
            self.empty.setText("Совпадений для заданного поиска и фильтра нет.")
        else:
            self.empty.setText("В этом разделе результатов нет.")
        self.refresh_fetch_button()

    @Slot()
    def selection_changed(self) -> None:
        if self.pager is not None:
            group = self.selected_group_index()
            self.pager.anchor = QPersistentModelIndex(self.proxy.mapToSource(group))
        row = self.selected_row()
        if row is not self.detail_row:
            self.detail_row = row
            self.render_details(row)
        self.archive_button.setEnabled(
            row is not None and row.record is not None
            and row.record.archive is not None
        )
        self.refresh_fetch_button()

    def render_details(self, row: TableRow | None) -> None:
        if row is None:
            self.details.clear()
            return
        color = self.theme.colors.text
        details = row.fields
        if row.record is not None:
            details += (("Идентификатор файла (inode)", local_number(row.record.fingerprint.inode)),)
        fields = "".join(
            f"<p><b>{escape(label)}</b><br>"
            f"{self.details.checksum_html(value) if label == 'SHA-256' else escape(value)}"
            "</p>" for label, value in details
        )
        note = escape(self.model.detail_note(row)).replace("\n", "<br>")
        self.details.setHtml(
            f'<body style="color:{color}"><h4>{escape(row.name)}</h4>'
            f"{fields}<p>{note}</p></body>"
        )
