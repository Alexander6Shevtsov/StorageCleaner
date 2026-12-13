from PySide6.QtCore import QEvent, QPropertyAnimation, QSize, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from qt_ui.icons import icon
from qt_ui.theme import ThemeManager
from qt_ui.widgets import text_label

SECTIONS = (
    ("Обзор", "overview"), ("Сканирование", "scan"),
    ("Дубликаты", "duplicates"), ("ZIP-архивы", "zip"),
    ("Отчёты", "reports"), ("Настройки", "settings"),
)


class Sidebar(QFrame):
    navigate = Signal(int)

    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        self.setObjectName("sidebar")
        self.setFixedWidth(220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 28, 12, 24)
        brand = QHBoxLayout()
        self.brand_icon = text_label("")
        self.brand_icon.setFixedWidth(30)
        brand.addWidget(self.brand_icon)
        title = text_label("StorageCleaner", "section")
        brand.addWidget(title)
        layout.addLayout(brand)
        subtitle = text_label("Локальный анализ хранилища", "muted", True)
        subtitle.setContentsMargins(10, 4, 0, 22)
        layout.addWidget(subtitle)
        self.items = QListWidget()
        self.items.setObjectName("navigation")
        self.items.setAccessibleName("Разделы StorageCleaner")
        self.items.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.items.setIconSize(QSize(21, 21))
        for name, _ in SECTIONS:
            item = QListWidgetItem(name)
            item.setSizeHint(QSize(160, 43))
            self.items.addItem(item)
        self.items.currentRowChanged.connect(self.navigate)
        layout.addWidget(self.items, 1)
        self.safety_icon = text_label("")
        layout.addWidget(self.safety_icon)
        layout.addWidget(text_label("Локальная обработка", "section"))
        layout.addWidget(text_label(
            "Ваши файлы остаются\nна этом устройстве.", "muted", True,
        ))
        self.refresh_icons()
        theme.changed.connect(self.refresh_icons)

    @Slot()
    def refresh_icons(self) -> None:
        colors = self.theme.colors
        ratio = self.devicePixelRatioF()
        self.brand_icon.setPixmap(
            icon("storage", colors.accent).pixmap(QSize(28, 28), ratio)
        )
        self.safety_icon.setPixmap(
            icon("shield", colors.accent).pixmap(QSize(24, 24), ratio)
        )
        for position, (_, symbol) in enumerate(SECTIONS):
            self.items.item(position).setIcon(
                icon(symbol, colors.muted, colors.accent)
            )

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if (event.type() == QEvent.Type.DevicePixelRatioChange
                and hasattr(self, "safety_icon")):
            self.refresh_icons()
        return result


class PageStack(QStackedWidget):
    def __init__(self, theme: ThemeManager, heading: QWidget) -> None:
        super().__init__()
        self.theme = theme
        self.fade = QGraphicsOpacityEffect(heading)
        self.fade.setOpacity(1)
        heading.setGraphicsEffect(self.fade)
        self.animation = QPropertyAnimation(self.fade, b"opacity", self)
        self.animation.setDuration(140)
        self.animation.setStartValue(0.55)
        self.animation.setEndValue(1.0)

    @Slot(int)
    def navigate(self, position: int) -> None:
        if not 0 <= position < self.count() or position == self.currentIndex():
            return
        self.animation.stop()
        self.setCurrentIndex(position)
        duration = self.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration)
        if self.theme.motion_enabled and duration > 0 and self.isVisible():
            self.animation.start()
        else:
            self.fade.setOpacity(1.0)
