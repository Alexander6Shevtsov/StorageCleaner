from html import escape
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, Signal, Slot, qVersion
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QResizeEvent,
    QShortcut,
    QPainter,
    QPixmap,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QListView,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app_resources import license_documents
from app_version import __version__
from models.scan_result import ScanMode, ScanScope
from qt_ui.presentation import (
    CATEGORY_NAMES, PreparedReport, compact_size, local_date, local_number,
    savings_share, share,
)
from qt_ui.report_view import FormattedReport
from qt_ui.table_models import ModelIndex
from qt_ui.theme import CHART_COLORS, DARK, LIGHT, ThemeManager
from qt_ui.widgets import (
    CategoryChart,
    MetricCard,
    Panel,
    ResultTable,
    action_button,
    text_label,
)


class OverviewPage(QScrollArea):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(22)
        self.snapshot: PreparedReport | None = None
        self.cards = [MetricCard(title, caption) for title, caption in (
            ("Проверено файлов", "Успешно проверенные пути"),
            ("Логический объём", "Сумма размеров, не блоки диска"),
            ("Группы дубликатов", "Совпадают размер и SHA-256"),
            ("Теоретическая экономия", "Только байтовые дубликаты"),
            ("Совпадения ZIP", "По проверенному содержимому"),
            ("Ошибки и ограничения", "Недоступные и исключённые данные"),
        )]
        self.cards[3].setObjectName("savings")
        self.savings_share = text_label("Доля логического объёма: —", "muted", True)
        self.cards[3].content.addWidget(self.savings_share)
        self.columns = 3
        self.grid = QGridLayout()
        self.grid.setSpacing(16)
        for position, card in enumerate(self.cards):
            self.grid.addWidget(card, position // 3, position % 3)
        layout.addLayout(self.grid)
        distribution = Panel()
        chart_header = QHBoxLayout()
        chart_header.addWidget(text_label("Файлы по типам", "section"), 1)
        self.chart_mode = QComboBox()
        self.chart_mode.setAccessibleName("Единица распределения файлов")
        self.chart_mode.addItems(("Количество", "Объём"))
        self.chart_mode.currentIndexChanged.connect(self.update_chart)
        chart_header.addWidget(self.chart_mode)
        distribution.content.addLayout(chart_header)
        chart_layout = QHBoxLayout()
        chart_layout.setSpacing(28)
        self.chart = CategoryChart(theme)
        chart_layout.addWidget(self.chart)
        legend = QVBoxLayout()
        self.category_values = []
        for position, name in enumerate(CATEGORY_NAMES):
            entry = QHBoxLayout()
            marker = QFrame()
            marker.setFixedSize(9, 9)
            marker.setStyleSheet(
                f"background: {CHART_COLORS[position]}; border-radius: 4px;"
            )
            entry.addWidget(marker)
            entry.addWidget(text_label(name))
            value = text_label("—", "muted")
            value.setAlignment(Qt.AlignmentFlag.AlignRight)
            entry.addWidget(value)
            self.category_values.append(value)
            legend.addLayout(entry)
        chart_layout.addLayout(legend)
        chart_layout.addStretch(1)
        distribution.content.addLayout(chart_layout)
        layout.addWidget(distribution)
        recent = Panel()
        recent_row = QHBoxLayout()
        recent_text = QVBoxLayout()
        recent_text.addWidget(text_label("Последнее сканирование", "section"))
        self.last_scan = text_label(
            "В текущей сессии ещё нет завершённых сканирований.", "muted", True,
        )
        recent_text.addWidget(self.last_scan)
        recent_row.addLayout(recent_text, 1)
        recent.content.addLayout(recent_row)
        layout.addWidget(recent)
        layout.addStretch()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "grid"):
            return
        columns = 3 if self.viewport().width() >= 880 else 2
        if columns != self.columns:
            self.columns = columns
            for position, card in enumerate(self.cards):
                self.grid.removeWidget(card)
                self.grid.addWidget(card, position // columns, position % columns)

    def set_snapshot(self, snapshot: PreparedReport) -> None:
        self.snapshot = snapshot
        stats = snapshot.stats
        values = (
            local_number(stats.files), compact_size(stats.logical_bytes),
            str(stats.duplicate_groups), compact_size(stats.savings),
            str(stats.zip_groups), str(stats.issues),
        )
        for card, value in zip(self.cards, values, strict=True):
            card.set_value(value)
        self.cards[1].setToolTip(f"{local_number(stats.logical_bytes)} байт")
        self.cards[3].setToolTip(
            f"{local_number(stats.savings)} байт — логическая оценка"
        )
        self.savings_share.setText(
            f"{savings_share(stats.savings, stats.logical_bytes)} от логического объёма"
            if stats.logical_bytes else "Доля недоступна при нулевом объёме"
        )
        self.cards[5].caption.setText(
            f"Ошибки и пропуски: {stats.issues - stats.limitations}\n"
            f"Известные ограничения: {stats.limitations}"
        )
        self.update_chart()
        finished = local_date(snapshot.report.created_utc)
        self.last_scan.setText(
            f"Завершено {finished} · {snapshot.report.scope.title} · корней: {len(snapshot.report.folders)}\n"
            "Результат этой сессии, без отслеживания последующих изменений."
        )

    @Slot()
    def update_chart(self) -> None:
        if self.snapshot is None:
            return
        stats = self.snapshot.stats
        by_volume = self.chart_mode.currentIndex() == 1
        self.chart.by_volume = by_volume
        categories = stats.category_bytes if by_volume else stats.categories
        self.chart.set_categories(categories)
        for label, (_, count), (_, volume) in zip(
            self.category_values, stats.categories, stats.category_bytes, strict=True,
        ):
            fraction = share(volume, stats.logical_bytes) if by_volume else share(
                count, stats.files
            )
            label.setText(
                f"{local_number(count)} · {compact_size(volume)} · {fraction}"
            )


class FolderDelegate(QStyledItemDelegate):
    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem, index: ModelIndex, /,
    ) -> None:
        parent = self.parent()
        if not isinstance(parent, QListView):
            super().paint(painter, option, index)
            return
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ""
        parent.style().drawControl(
            QStyle.ControlElement.CE_ItemViewItem, styled, painter, parent
        )
        colors = parent.palette()
        painter.save()
        painter.setClipRect(option.rect)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        title = option.rect.adjusted(14, 3, -14, -23)
        path = option.rect.adjusted(14, 23, -14, -3)
        painter.setPen(colors.text().color())
        name = QFontMetrics(font).elidedText(
            str(index.data()), Qt.TextElideMode.ElideRight, title.width(),
        )
        painter.drawText(title, Qt.AlignmentFlag.AlignVCenter, name)
        painter.setFont(option.font)
        painter.setPen(colors.placeholderText().color())
        location = option.fontMetrics.elidedText(
            str(index.data(Qt.ItemDataRole.UserRole)),
            Qt.TextElideMode.ElideMiddle, path.width(),
        )
        painter.drawText(path, Qt.AlignmentFlag.AlignVCenter, location)
        painter.restore()


class FolderList(QListView):
    folders_dropped = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QListView.DragDropMode.DropOnly)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self.setAccessibleName("Выбранные папки для сканирования")
        self.setItemDelegate(FolderDelegate(self))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self.allow_copy(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        self.allow_copy(event)

    @staticmethod
    def allow_copy(event: QDropEvent) -> None:
        if (event.mimeData().hasUrls()
                and event.possibleActions() & Qt.DropAction.CopyAction):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        if not event.possibleActions() & Qt.DropAction.CopyAction:
            event.ignore()
            return
        paths = tuple(
            Path(address.toLocalFile()) for address in event.mimeData().urls()
            if address.isLocalFile() and Path(address.toLocalFile()).is_dir()
        )
        if paths:
            self.folders_dropped.emit(paths)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()


class ScanPage(QWidget):
    remove_selected = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)
        folders_panel = Panel()
        folders_panel.content.addWidget(text_label("Область сканирования", "section"))
        self.scope_selector = QComboBox()
        for scope in ScanScope:
            self.scope_selector.addItem(scope.title, scope.value)
        self.scope_selector.setAccessibleName("Область сканирования")
        folders_panel.content.addWidget(self.scope_selector)
        self.scope_hint = text_label("", "muted", True)
        folders_panel.content.addWidget(self.scope_hint)
        self.folder_controls = QWidget()
        folder_layout = QVBoxLayout(self.folder_controls)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        self.folders = FolderList()
        self.folder_model = QStandardItemModel(self)
        self.folders.setModel(self.folder_model)
        self.folders.setObjectName("dropFolders")
        self.folders.setMinimumHeight(90)
        self.folders.setMaximumHeight(124)
        self.folders.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        folder_layout.addWidget(self.folders)
        controls = QHBoxLayout()
        self.add_button = action_button("Добавить папку")
        self.remove_button = action_button("Убрать из списка")
        self.remove_button.setToolTip("Файлы и папки на диске не изменяются")
        self.remove_button.clicked.connect(self.remove_selected)
        controls.addWidget(self.add_button)
        controls.addWidget(self.remove_button)
        controls.addStretch()
        folder_layout.addLayout(controls)
        folders_panel.content.addWidget(self.folder_controls)
        self.set_scope(ScanScope.FOLDERS)
        options = QHBoxLayout()
        mode_label = text_label("Глубина анализа")
        self.mode_selector = QComboBox()
        self.mode_selector.addItem("Быстрый поиск дубликатов", ScanMode.FAST.value)
        self.mode_selector.addItem("Полная инвентаризация с SHA-256", ScanMode.FULL.value)
        self.mode_selector.setAccessibleName("Глубина анализа")
        mode_label.setBuddy(self.mode_selector)
        self.zip_checkbox = QCheckBox("Анализировать содержимое ZIP")
        options.addWidget(mode_label)
        options.addWidget(self.mode_selector)
        options.addStretch()
        folders_panel.content.addLayout(options)
        folders_panel.content.addWidget(self.zip_checkbox)
        layout.addWidget(folders_panel)
        progress_panel = Panel()
        self.stage = text_label("Готово к сканированию", "section")
        progress_panel.content.addWidget(self.stage)
        self.current_file = text_label(
            "Выберите папки и начните проверку.", "muted", True,
        )
        self.current_file.setMinimumHeight(20)
        progress_panel.content.addWidget(self.current_file)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Состояние сканирования")
        progress_panel.content.addWidget(self.progress)
        counters = QHBoxLayout()
        self.processed = text_label("Найдено: —", "muted", True)
        self.elapsed = text_label("Прошло: 0,00 с", "muted")
        counters.addWidget(self.processed)
        counters.addStretch()
        counters.addWidget(self.elapsed)
        progress_panel.content.addLayout(counters)
        actions = QHBoxLayout()
        self.start_button = action_button("Начать сканирование", True)
        self.cancel_button = action_button("Отмена")
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.results_button = action_button("Посмотреть результаты")
        self.results_button.hide()
        actions.addWidget(self.start_button)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.results_button)
        actions.addStretch()
        progress_panel.content.addLayout(actions)
        layout.addWidget(progress_panel)
        layout.addStretch()
        layout.addWidget(text_label(
            "Без удаления и изменения файлов. Оценка экономии относится "
            "к логическим размерам и не гарантирует освобождение блоков диска.",
            "muted", True,
        ))
        for sequence in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            shortcut = QShortcut(QKeySequence(sequence), self.folders)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.remove_selected)

    def set_scope(self, scope: ScanScope) -> None:
        self.folder_controls.setVisible(scope == ScanScope.FOLDERS)
        self.scope_hint.setText({
            ScanScope.FOLDERS: "Добавьте папки по очереди или перетащите их из Finder.",
            ScanScope.MAC: "Системный том, том данных и другие доступные внутренние тома. Только анализ.",
            ScanScope.EXTERNAL: "Все подключённые локальные внешние накопители. Только анализ.",
        }[scope])

    def set_roots(self, paths: tuple[Path, ...]) -> None:
        self.folder_model.clear()
        for path in paths:
            item = QStandardItem(path.name or path.anchor)
            item.setData(str(path), Qt.ItemDataRole.UserRole)
            item.setData(f"{item.text()} · {path}", Qt.ItemDataRole.AccessibleTextRole)
            item.setSizeHint(QSize(0, 48))
            item.setToolTip(f"<qt>{escape(str(path))}</qt>")
            self.folder_model.appendRow(item)


class ArchivesPage(QWidget):
    short_titles = ("Байтовые", "Содержимое", "Кодировки", "Проблемы")
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.snapshot: PreparedReport | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(text_label(
            "Равное содержимое не доказывает взаимозаменяемость архивов "
            "и не увеличивает расчёт экономии.", "muted", True,
        ))
        self.tabs = QTabBar()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setExpanding(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setAccessibleName("Категория результатов ZIP")
        self.titles = (
            "Байтовые дубликаты", "Одинаковое содержимое",
            "Неоднозначные кодировки", "Повреждённые и неподдерживаемые",
        )
        for position, title in enumerate(self.titles):
            self.tabs.addTab(self.short_titles[position])
            self.tabs.setTabToolTip(position, title)
            self.tabs.setAccessibleTabName(position, title)
        layout.addWidget(self.tabs)
        self.table = ResultTable(theme, archives=True)
        layout.addWidget(self.table, 1)
        self.tabs.currentChanged.connect(self.change_section)

    def set_snapshot(self, snapshot: PreparedReport) -> None:
        self.snapshot = snapshot
        self.update_tabs()
        self.change_section()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.update_tabs()

    def update_tabs(self) -> None:
        titles = self.titles if self.width() >= 1000 else self.short_titles
        for position, title in enumerate(titles):
            count = (
                f" · {local_number(len(self.snapshot.zip_sections[position]))}"
                if self.snapshot is not None else ""
            )
            self.tabs.setTabText(position, title + count)

    @Slot()
    def change_section(self) -> None:
        position = self.tabs.currentIndex()
        self.table.set_category(position)
        if self.snapshot is not None:
            self.table.set_groups(
                self.snapshot.zip_sections[position]
            )
            if not self.table.model.groups:
                text = (
                    "Анализ содержимого ZIP был выключен при сканировании."
                    if position > 0 and not self.snapshot.report.zip_analyzed
                    else f"Нет результатов · {self.titles[position]}"
                )
                self.table.empty.setText(text)


class ReportsPage(QWidget):
    export_json = Signal()
    export_markdown = Signal()

    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        actions = QHBoxLayout()
        self.json_button = action_button("Экспорт JSON", True)
        self.markdown_button = action_button("Экспорт Markdown")
        self.json_button.clicked.connect(self.export_json)
        self.markdown_button.clicked.connect(self.export_markdown)
        self.json_button.setEnabled(False)
        self.markdown_button.setEnabled(False)
        actions.addWidget(self.json_button)
        actions.addWidget(self.markdown_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.preview_note = text_label(
            "Завершите сканирование, чтобы просмотреть и сохранить отчёт.",
            "muted", True,
        )
        layout.addWidget(self.preview_note)
        self.tabs = QTabWidget()
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Предпросмотр отчёта Markdown")
        self.preview.setPlaceholderText("Здесь появится отчёт завершённой проверки.")
        self.formatted = FormattedReport(theme)
        self.issues = ResultTable(theme)
        self.issues.set_category(2)
        self.tabs.addTab(self.formatted, "Предпросмотр")
        self.tabs.addTab(self.issues, "Ошибки и ограничения")
        self.tabs.addTab(self.preview, "Исходный Markdown")
        layout.addWidget(self.tabs, 1)

    def set_snapshot(self, snapshot: PreparedReport) -> None:
        self.preview.setPlainText(snapshot.preview)
        self.formatted.set_snapshot(snapshot)
        self.preview_note.setText(
            "Предпросмотр или таблицы сокращены. Экспорт сохранит все данные."
            if snapshot.preview_truncated or snapshot.tables_truncated else
            "Экспорт создаёт новый файл. Существующие файлы не перезаписываются."
        )
        self.issues.set_groups(snapshot.issues)
        self.tabs.setTabText(1, f"Ошибки и ограничения · {snapshot.stats.issues}")


class ThemeCards(QWidget):
    currentIndexChanged = Signal(int)
    modes = ("system", "light", "dark")

    def __init__(self, mode: str) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.group = QButtonGroup(self)
        for position, title in enumerate(("Системная", "Светлая", "Тёмная")):
            button = QPushButton(title)
            button.setProperty("themeCard", True)
            button.setCheckable(True)
            button.setAccessibleName(f"Тема · {title}")
            button.setIconSize(QSize(56, 38))
            button.setIcon(self.thumbnail(position, button.devicePixelRatioF()))
            self.group.addButton(button, position)
            layout.addWidget(button, 1)
        self.select_theme(self.modes.index(mode))
        self.group.idToggled.connect(self.toggled)

    @Slot(int, bool)
    def toggled(self, position: int, checked: bool) -> None:
        if checked:
            self.currentIndexChanged.emit(position)

    def select_theme(self, position: int) -> None:
        button = self.group.button(position)
        if button is not None:
            button.setChecked(True)

    @staticmethod
    def thumbnail(position: int, ratio: float) -> QIcon:
        pixmap = QPixmap(round(56 * ratio), round(38 * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        for palette, bounds in (
            ((DARK if position == 2 else LIGHT), QRect(1, 1, 54, 36)),
            ((DARK if position != 1 else LIGHT), QRect(28, 1, 27, 36)),
        ):
            painter.fillRect(bounds, QColor(palette.background))
            painter.fillRect(QRect(bounds.x(), 5, 9, 28), QColor(palette.sidebar))
            painter.fillRect(QRect(bounds.x() + 11, 6, 14, 7), QColor(palette.accent))
            painter.fillRect(
                QRect(bounds.x() + 11, 17, 14, 15), QColor(palette.surface)
            )
        painter.end()
        return QIcon(pixmap)


class SettingsPage(QWidget):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)
        appearance = Panel()
        appearance.content.addWidget(text_label("Внешний вид", "section"))
        appearance.content.addWidget(text_label("Тема интерфейса", "muted"))
        self.theme_picker = ThemeCards(theme.mode)
        self.theme_picker.currentIndexChanged.connect(self.change_theme)
        theme.changed.connect(self.sync_theme)
        appearance.content.addWidget(self.theme_picker)
        self.motion = QCheckBox("Анимация заголовков при переходе")
        self.motion.setObjectName("motionToggle")
        self.motion_state = text_label("", "muted")
        self.motion.setChecked(theme.motion_enabled)
        self.motion.toggled.connect(self.theme.set_motion)
        self.motion.toggled.connect(self.update_motion_label)
        self.update_motion_label(theme.motion_enabled)
        motion_row = QHBoxLayout()
        motion_row.addWidget(self.motion)
        motion_row.addWidget(self.motion_state)
        motion_row.addStretch()
        appearance.content.addLayout(motion_row)
        appearance.content.addWidget(text_label(
            "Локально сохраняются тема и положение переключателя анимации.",
            "muted", True,
        ))
        layout.addWidget(appearance)
        safety = Panel()
        safety.content.addWidget(text_label("Локальная обработка", "section"))
        safety.content.addWidget(text_label(
            "Сканирование читает файлы и ZIP без распаковки на диск. "
            "Перенос дубликатов в корзину требует отдельного подтверждения. "
            "Данные не отправляются по сети. Запись отчёта выполняется "
            "только после выбора нового имени файла.", "muted", True,
        ))
        layout.addWidget(safety)
        about = Panel()
        about.content.addWidget(text_label("StorageCleaner", "section"))
        about.content.addWidget(text_label(
            f"Версия приложения: {__version__}\n"
            f"Интерфейс Qt Widgets · Qt {qVersion()}\n"
            "Код StorageCleaner распространяется по MIT.\n"
            "Приложение использует Qt, PySide6 и Shiboken по LGPLv3.",
            "muted", True,
        ))
        licenses = action_button("Лицензии")
        licenses.clicked.connect(self.show_licenses)
        about.content.addWidget(licenses, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(about)
        layout.addStretch()

    @Slot(int)
    def change_theme(self, position: int) -> None:
        self.theme.set_mode(self.theme_picker.modes[position])

    @Slot()
    def sync_theme(self) -> None:
        self.theme_picker.select_theme(self.theme_picker.modes.index(self.theme.mode))

    @Slot()
    def show_licenses(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Лицензии")
        dialog.resize(760, 550)
        layout = QVBoxLayout(dialog)
        documents = license_documents()
        chooser = QComboBox(dialog)
        chooser.setAccessibleName("Документ")
        for path in documents:
            chooser.addItem(path.name)
        layout.addWidget(chooser)
        viewer = QPlainTextEdit(dialog)
        viewer.setAccessibleName("Текст документа")
        viewer.setReadOnly(True)
        layout.addWidget(viewer, 1)

        def display_document(index: int) -> None:
            try:
                viewer.setPlainText(documents[index].read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                viewer.setPlainText("Не удалось прочитать документ.")

        if documents:
            chooser.currentIndexChanged.connect(display_document)
            initial = chooser.findText("THIRD_PARTY_NOTICES.md")
            chooser.setCurrentIndex(max(0, initial))
            display_document(chooser.currentIndex())
        else:
            chooser.setEnabled(False)
            viewer.setPlainText("Документы о лицензиях недоступны.")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    @Slot(bool)
    def update_motion_label(self, enabled: bool) -> None:
        self.motion_state.setText("Включена" if enabled else "Выключена")
