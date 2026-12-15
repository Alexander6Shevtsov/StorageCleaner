from enum import IntEnum

from PySide6.QtCore import QSize, Qt, Signal, Slot
from PySide6.QtWidgets import QFrame, QListWidget, QListWidgetItem, QVBoxLayout

from qt_ui.icons import icon
from qt_ui.theme import ThemeManager
from qt_ui.widgets import text_label


class Section(IntEnum):
    SCAN = 0
    RESULTS = 1
    RECOVERY = 2
    SETTINGS = 3


SECTIONS = (
    ("Сканирование", "scan"),
    ("Результаты", "reports"),
    ("Восстановление", "recovery"),
    ("Настройки", "settings"),
)


class Sidebar(QFrame):
    navigate = Signal(int)

    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        self.setObjectName("sidebar")
        self.setFixedWidth(186)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 24, 12, 16)
        layout.setSpacing(18)
        title = text_label("StorageCleaner", "section")
        title.setContentsMargins(9, 0, 0, 0)
        layout.addWidget(title)
        self.items = QListWidget()
        self.items.setObjectName("navigation")
        self.items.setAccessibleName("Разделы StorageCleaner")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setIconSize(QSize(18, 18))
        for name, _ in SECTIONS:
            item = QListWidgetItem(name)
            item.setSizeHint(QSize(152, 38))
            self.items.addItem(item)
        self.items.currentRowChanged.connect(self.navigate)
        self.items.setFixedHeight(sum(self.items.sizeHintForRow(row) for row in range(self.items.count())) + 8)
        layout.addWidget(self.items)
        layout.addStretch()
        self.refresh_icons()
        theme.changed.connect(self.refresh_icons)

    @Slot()
    def refresh_icons(self) -> None:
        colors = self.theme.colors
        for position, (_, symbol) in enumerate(SECTIONS):
            self.items.item(position).setIcon(icon(symbol, colors.muted, colors.accent))
