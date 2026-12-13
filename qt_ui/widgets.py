from collections.abc import Callable
from html import escape
from math import sqrt

from PySide6.QtCore import (
    QPersistentModelIndex, QPoint, QRectF, Qt, QTimer, QUrl,
    Signal, Slot,
)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPaintEvent, QPainter, QPen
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
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextBrowser,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from qt_ui.icons import icon
from qt_ui.presentation import RowGroup, TableRow, compact_size, local_number
from qt_ui.table_models import (
    MATCH_ROLE, ModelIndex, ResultFilterModel, ResultTreeModel,
)
from qt_ui.theme import CHART_COLORS, ThemeManager, fixed_font


def text_label(text: str, role: str = "", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if role:
        label.setProperty("role", role)
    return label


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


class MetricCard(Panel):
    def __init__(self, title: str, caption: str) -> None:
        super().__init__()
        self.title = title
        self.content.setContentsMargins(20, 16, 20, 16)
        self.content.setSpacing(8)
        self.content.addWidget(text_label(title, "muted"))
        self.value = text_label("—", "metric")
        self.content.addWidget(self.value)
        self.caption = text_label(caption, "muted", True)
        self.content.addWidget(self.caption)
        self.setMinimumHeight(116)

    def set_value(self, value: str, description: str = "") -> None:
        self.value.setText(value)
        self.setAccessibleName(f"{self.title}: {value}")
        self.setToolTip(description)


class CategoryChart(QWidget):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        self.categories: tuple[tuple[str, int], ...] = ()
        self.by_volume = False
        self.setMinimumSize(180, 180)
        self.setMaximumSize(220, 200)
        self.setAccessibleName("Распределение проверенных файлов по типам")
        theme.changed.connect(self.update)

    def set_categories(self, categories: tuple[tuple[str, int], ...]) -> None:
        self.categories = categories
        self.setAccessibleDescription(
            "; ".join(f"{name}: {count}" for name, count in categories)
            or "Нет данных до первого сканирования"
        )
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setClipRegion(event.region())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        diameter = min(self.width(), self.height()) - 42
        bounds = QRectF(
            (self.width() - diameter) / 2,
            (self.height() - diameter) / 2, diameter, diameter,
        )
        painter.setPen(QPen(QColor(self.theme.colors.border), 18))
        painter.drawEllipse(bounds)
        total = sum(count for _, count in self.categories)
        angle = 90 * 16
        if total:
            for position, (_, count) in enumerate(self.categories):
                span = round(count / total * 360 * 16)
                painter.setPen(QPen(QColor(CHART_COLORS[position]), 18))
                painter.drawArc(bounds, angle, -span)
                angle -= span
        side = max(0.0, (diameter - 18 - 12) / sqrt(2))
        interior = QRectF(
            bounds.center().x() - side / 2, bounds.center().y() - side / 2,
            side, side,
        )
        value = compact_size(total) if self.by_volume else local_number(total)
        caption = "логический объём" if self.by_volume else "проверено файлов"
        lines = (
            (value if self.categories else "—", 34, QFont.Weight.DemiBold,
             self.theme.colors.text),
            (caption if self.categories else "нет данных", 14, QFont.Weight.Normal,
             self.theme.colors.muted),
        )
        painter.setClipRect(interior, Qt.ClipOperation.IntersectClip)
        top = interior.top()
        for (text, maximum, weight, color), fraction in zip(lines, (0.62, 0.38)):
            height = interior.height() * fraction
            font = QFont(self.font())
            font.setWeight(weight)
            font = fit_chart_font(font, text, interior.width(), height, maximum)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(
                QRectF(interior.left(), top, interior.width(), height),
                Qt.AlignmentFlag.AlignCenter, text,
            )
            top += height
        painter.end()


def fit_chart_font(
    font: QFont, text: str, width: float, height: float, maximum: int,
) -> QFont:
    fitted = QFont(font)
    for pixels in range(maximum, 0, -1):
        fitted.setPixelSize(pixels)
        metrics = QFontMetricsF(fitted)
        if metrics.horizontalAdvance(text) <= width and metrics.height() <= height:
            break
    return fitted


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
        model_type: type[ResultTreeModel] = ResultTreeModel,
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        controls = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по имени, пути или SHA-256")
        self.search.setAccessibleName("Поиск в результатах")
        self.search.setClearButtonEnabled(True)
        controls.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setAccessibleName("Фильтр групп дубликатов")
        for title, criterion in (
            ("Все группы", "all"), ("С экономией", "savings"),
            ("3 и более копий", "multiple"), ("Пустые файлы", "empty"),
        ):
            self.filter.addItem(title, criterion)
        self.filter.setVisible(filters)
        controls.addWidget(self.filter)
        layout.addLayout(controls)
        self.model = model_type(self)
        self.proxy = ResultFilterModel(self)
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
        self.archive_button.setVisible(archives)
        self.archive_button.setEnabled(False)
        controls.addWidget(self.archive_button)
        self.expand_button = None
        self.collapse_button = None
        if filters:
            group_controls = QHBoxLayout()
            self.expand_button = action_button("Раскрыть все")
            self.collapse_button = action_button("Свернуть все")
            self.expand_button.clicked.connect(self.expand_groups)
            self.collapse_button.clicked.connect(self.tree.collapseAll)
            group_controls.addWidget(self.expand_button)
            group_controls.addWidget(self.collapse_button)
            group_controls.addStretch()
            layout.addLayout(group_controls)
        self.empty = text_label(
            "Результатов пока нет. Выполните сканирование выбранных папок.",
            "muted", True,
        )
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(140)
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
        layout.addWidget(self.counter)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(180)
        self.search.textChanged.connect(self.schedule_search)
        self.search_timer.timeout.connect(self.apply_search)
        self.filter.currentIndexChanged.connect(self.apply_filter)
        self.proxy.modelReset.connect(self.refresh_count)
        self.proxy.rowsRemoved.connect(self.refresh_count)
        self.proxy.rowsInserted.connect(self.refresh_count)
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

    @Slot()
    def expand_groups(self) -> None:
        if self.expand_button is not None and self.expand_button.isEnabled():
            self.tree.expandAll()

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

    @Slot()
    def refresh_count(self) -> None:
        count = self.proxy.rowCount()
        self.counter.setText(f"Показано: {count} из {len(self.model.groups)}")
        self.table_stack.setCurrentIndex(0 if count else 1)
        if self.collapse_button is not None:
            self.collapse_button.setEnabled(count > 0)
        if self.expand_button is not None:
            manageable = 0 < count <= 1000 and sum(
                len(group.children) for group in self.model.groups[:1000]
            ) <= 5000 and len(self.model.groups) <= 1000
            self.expand_button.setEnabled(manageable)
            self.expand_button.setToolTip(
                "Массовое раскрытие доступно до 1 000 групп и 5 000 файлов"
                if count and not manageable else ""
            )
        if self.model.groups:
            self.empty.setText("Совпадений для заданного поиска и фильтра нет.")
        else:
            self.empty.setText("В этом разделе результатов нет.")

    @Slot()
    def selection_changed(self) -> None:
        row = self.selected_row()
        if row is not self.detail_row:
            self.detail_row = row
            self.render_details(row)
        self.archive_button.setEnabled(
            row is not None and row.record is not None
            and row.record.archive is not None
        )

    def render_details(self, row: TableRow | None) -> None:
        if row is None:
            self.details.clear()
            return
        color = self.theme.colors.text
        fields = "".join(
            f"<p><b>{escape(label)}</b><br>"
            f"{self.details.checksum_html(value) if label == 'SHA-256' else escape(value)}"
            "</p>" for label, value in row.fields
        )
        note = escape(self.model.detail_note(row)).replace("\n", "<br>")
        self.details.setHtml(
            f'<body style="color:{color}"><h4>{escape(row.name)}</h4>'
            f"{fields}<p>{note}</p></body>"
        )
