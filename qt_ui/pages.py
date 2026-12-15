from html import escape
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal, Slot
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeySequence,
    QResizeEvent,
    QShortcut,
    QPainter,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QListView,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from app_resources import license_documents
from app_version import __version__
from models.scan_result import ScanMode, ScanScope
from qt_ui.presentation import PreparedReport, local_number
from qt_ui.table_models import ModelIndex
from qt_ui.theme import ThemeManager
from qt_ui.widgets import (
    Panel,
    ResultTable,
    action_button,
    disclosure,
    text_label,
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
        scope_label = text_label("Область сканирования", "section")
        folders_panel.content.addWidget(scope_label)
        self.scope_selector = QComboBox()
        for scope in (ScanScope.MAC, ScanScope.FOLDERS, ScanScope.EXTERNAL):
            self.scope_selector.addItem(scope.title, scope.value)
        scope_label.setBuddy(self.scope_selector)
        self.scope_selector.setAccessibleDescription("Область сканирования")
        folders_panel.content.addWidget(self.scope_selector, 0, Qt.AlignmentFlag.AlignLeft)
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
        self.set_scope(ScanScope.MAC)
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        options = QHBoxLayout()
        mode_label = text_label("Глубина анализа")
        self.mode_selector = QComboBox()
        self.mode_selector.addItem("Быстрый поиск дубликатов", ScanMode.FAST.value)
        self.mode_selector.addItem("Полная инвентаризация с SHA-256", ScanMode.FULL.value)
        self.mode_selector.setAccessibleName("Глубина анализа")
        mode_label.setBuddy(self.mode_selector)
        self.zip_checkbox = QCheckBox("Сравнивать содержимое ZIP")
        options.addWidget(mode_label)
        options.addWidget(self.mode_selector)
        options.addStretch()
        advanced_layout.addLayout(options)
        advanced_layout.addWidget(self.zip_checkbox)
        self.advanced_button = disclosure("Дополнительные параметры", advanced)
        folders_panel.content.addWidget(self.advanced_button, 0, Qt.AlignmentFlag.AlignLeft)
        folders_panel.content.addWidget(advanced)
        layout.addWidget(folders_panel)
        self.progress_panel = Panel()
        self.progress_panel.hide()
        progress_panel = self.progress_panel
        self.stage = text_label("Готово к сканированию", "section")
        progress_panel.content.addWidget(self.stage)
        self.current_file = text_label(
            "", "muted",
        )
        self.current_file.setMinimumHeight(20)
        self.current_file.setMinimumWidth(0)
        self.current_file.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        actions.addWidget(self.results_button)
        actions.addStretch()
        layout.addLayout(actions)
        progress_panel.content.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(progress_panel)
        layout.addStretch()
        QWidget.setTabOrder(self.advanced_button, self.mode_selector)
        QWidget.setTabOrder(self.mode_selector, self.zip_checkbox)
        QWidget.setTabOrder(self.zip_checkbox, self.start_button)
        for sequence in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            shortcut = QShortcut(QKeySequence(sequence), self.folders)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.remove_selected)

    def set_scope(self, scope: ScanScope) -> None:
        self.folder_controls.setVisible(scope == ScanScope.FOLDERS)
        self.scope_hint.setText({
            ScanScope.FOLDERS: "Добавьте папки или перетащите их из Finder. После проверки можно выбрать подтверждённые копии для переноса в корзину.",
            ScanScope.MAC: "Проверьте доступные файлы на внутренних дисках и найдите одинаковые копии. Сканирование не изменяет файлы.",
            ScanScope.EXTERNAL: "Проверьте файлы на подключённых внешних накопителях. Сканирование не изменяет файлы.",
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
                    "Включите сравнение содержимого ZIP в дополнительных параметрах сканирования."
                    if position > 0 and not self.snapshot.report.zip_analyzed
                    else f"Нет результатов · {self.titles[position]}"
                )
                self.table.empty.setText(text)


class SettingsPage(QWidget):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(20)
        appearance = Panel()
        appearance.content.addWidget(text_label("Внешний вид", "section"))
        theme_row = QHBoxLayout()
        label = text_label("Тема интерфейса")
        self.theme_picker = QComboBox()
        self.theme_picker.setAccessibleName("Тема интерфейса")
        for title, mode in (("Как в системе", "system"), ("Светлая", "light"), ("Тёмная", "dark")):
            self.theme_picker.addItem(title, mode)
        label.setBuddy(self.theme_picker)
        theme_row.addWidget(label)
        theme_row.addWidget(self.theme_picker)
        theme_row.addStretch()
        appearance.content.addLayout(theme_row)
        self.sync_theme()
        self.theme_picker.currentIndexChanged.connect(self.change_theme)
        theme.changed.connect(self.sync_theme)
        layout.addWidget(appearance)
        about = Panel()
        about.content.addWidget(text_label("StorageCleaner", "section"))
        about.content.addWidget(text_label(
            f"Версия приложения: {__version__}\n"
            "Код StorageCleaner распространяется по MIT.\n"
            "Приложение использует Qt, PySide6 и Shiboken по LGPLv3.",
            "muted", True,
        ))
        licenses = action_button("Лицензии")
        licenses.clicked.connect(self.show_licenses)
        about.content.addWidget(licenses, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(about)
        layout.addStretch()

    @Slot()
    def change_theme(self) -> None:
        self.theme.set_mode(self.theme_picker.currentData())

    @Slot()
    def sync_theme(self) -> None:
        with QSignalBlocker(self.theme_picker):
            self.theme_picker.setCurrentIndex(self.theme_picker.findData(self.theme.mode))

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
