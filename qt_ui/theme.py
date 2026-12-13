from dataclasses import dataclass

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True, slots=True)
class Colors:
    background: str
    sidebar: str
    surface: str
    text: str
    muted: str
    border: str
    accent: str
    selected: str
    danger: str
    success: str
    warning: str


LIGHT = Colors(
    "#f4f6fb", "#edf1f8", "#ffffff", "#19253a", "#465570",
    "#d8e0ec", "#2459cf", "#e2ebff", "#ad3039", "#156649", "#875012",
)
DARK = Colors(
    "#131924", "#10151f", "#1c2534", "#eff3fb", "#c4cee0",
    "#344156", "#a5beff", "#293e67", "#ffadb2", "#84dfb5", "#ffcb83",
)
CHART_COLORS = ("#4d78e4", "#2b927b", "#9473da", "#b7792e", "#76869f")


def fixed_font() -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    families = QFontDatabase.families()
    if font.family() not in families:
        for family in families:
            if QFontDatabase.isFixedPitch(family):
                font.setFamily(family)
                break
    return font


class ThemeManager(QObject):
    changed = Signal()

    def __init__(
        self, application: QApplication, parent: QObject,
        settings: QSettings | None = None,
    ) -> None:
        super().__init__(parent)
        self.application = application
        self.settings = settings
        mode = settings.value("appearance/theme", "system") if settings else "system"
        self.mode: str = mode if isinstance(mode, str) and mode in (
            "system", "light", "dark",
        ) else "system"
        self.motion_enabled = (
            settings.value("appearance/motion", True, type=bool)
            if settings else True
        )
        self.colors = LIGHT
        application.styleHints().colorSchemeChanged.connect(self.system_changed)
        self.apply()

    def set_mode(self, mode: str) -> None:
        if mode not in ("system", "light", "dark"):
            raise ValueError("Неизвестная тема")
        if self.mode == mode:
            return
        self.mode = mode
        if self.settings is not None:
            self.settings.setValue("appearance/theme", mode)
        self.apply()

    def set_motion(self, enabled: bool) -> None:
        self.motion_enabled = enabled
        if self.settings is not None:
            self.settings.setValue("appearance/motion", enabled)

    def system_changed(self, scheme: Qt.ColorScheme) -> None:
        if self.mode == "system":
            self.apply(scheme)

    def apply(self, scheme: Qt.ColorScheme | None = None) -> None:
        scheme = scheme or self.application.styleHints().colorScheme()
        dark = self.mode == "dark" or (
            self.mode == "system" and scheme == Qt.ColorScheme.Dark
        )
        colors = DARK if dark else LIGHT
        self.colors = colors
        palette = QPalette()
        for role, color in (
            (QPalette.ColorRole.Window, colors.background),
            (QPalette.ColorRole.Base, colors.surface),
            (QPalette.ColorRole.AlternateBase, colors.background),
            (QPalette.ColorRole.WindowText, colors.text),
            (QPalette.ColorRole.Text, colors.text),
            (QPalette.ColorRole.Button, colors.surface),
            (QPalette.ColorRole.ButtonText, colors.text),
            (QPalette.ColorRole.Highlight, colors.selected),
            (QPalette.ColorRole.HighlightedText, colors.text),
            (QPalette.ColorRole.ToolTipBase, colors.surface),
            (QPalette.ColorRole.ToolTipText, colors.text),
            (QPalette.ColorRole.PlaceholderText, colors.muted),
        ):
            palette.setColor(role, QColor(color))
        palette.setColor(
            QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,
            QColor(colors.muted),
        )
        self.application.setPalette(palette)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        if font.family() == "Sans Serif" and QFontDatabase.hasFamily("Helvetica Neue"):
            font.setFamily("Helvetica Neue")
        font.setWeight(QFont.Weight.Normal)
        font.setPointSizeF(13)
        self.application.setFont(font)
        self.application.setStyleSheet(self.stylesheet())
        self.changed.emit()

    def stylesheet(self) -> str:
        colors = self.colors
        return f"""
        QWidget {{ color: {colors.text}; font-size: 13px; }}
        QMainWindow, QStackedWidget {{ background: {colors.background}; }}
        QFrame#sidebar {{ background: {colors.sidebar};
            border-right: 1px solid {colors.border}; }}
        QFrame#card, QFrame#panel {{ background: {colors.surface};
            border: 1px solid {colors.border}; border-radius: 14px; }}
        QLabel {{ background: transparent; }}
        QLabel[role="muted"] {{ color: {colors.muted}; }}
        QLabel[role="title"] {{ font-size: 28px; font-weight: 600; }}
        QLabel[role="section"] {{ font-size: 16px; font-weight: 600; }}
        QLabel[role="metric"] {{ font-size: 32px; font-weight: 650; }}
        QFrame#savings {{ background: {colors.surface}; border-radius: 14px;
            border: 1px solid {colors.success}; }}
        QFrame#savings QLabel[role="metric"] {{ color: {colors.success}; }}
        QLabel#notice {{ background: {colors.selected};
            color: {colors.text}; border-radius: 8px; padding: 10px 14px; }}
        QLabel#notice[error="true"] {{ color: {colors.danger};
            border: 1px solid {colors.danger}; }}
        QLabel#notice[tone="success"] {{ color: {colors.success}; }}
        QLabel#notice[tone="warning"] {{ color: {colors.warning}; }}
        QLabel[role="warning"] {{ color: {colors.warning}; }}
        QLabel[tone="success"] {{ color: {colors.success}; }}
        QCheckBox#motionToggle::indicator:unchecked {{
            width: 14px; height: 14px; border: 2px solid {colors.muted};
            border-radius: 4px; background: {colors.background}; }}
        QTreeView#cleanupTree::indicator:unchecked {{
            width: 13px; height: 13px; border: 1px solid {colors.muted};
            border-radius: 3px; background: {colors.surface}; }}
        QPushButton[themeCard="true"]:checked {{ background: {colors.selected};
            border-color: {colors.accent}; }}
        QListView#dropFolders {{ border: 1px dashed {colors.accent}; }}
        QSplitter::handle {{ background: {colors.border}; }}
        QListWidget#navigation {{ background: transparent; border: none;
            outline: none; padding: 8px; }}
        QListWidget#navigation::item {{ padding: 10px 12px; border-radius: 9px;
            margin: 3px 0; color: {colors.muted}; }}
        QListWidget#navigation::item:selected {{ background: {colors.selected};
            color: {colors.accent}; font-weight: 600; }}
        QListWidget#navigation::item:hover {{ background: {colors.selected}; }}
        QPushButton {{ background: {colors.surface}; border: 1px solid
            {colors.border}; border-radius: 8px; padding: 9px 14px;
            font-weight: 500; }}
        QPushButton:hover {{ border-color: {colors.accent}; }}
        QPushButton[primary="true"] {{ background: #3262d2; color: white;
            border-color: #3262d2; }}
        QPushButton[primary="true"]:hover {{ background: #264fad; }}
        QPushButton:disabled {{ color: {colors.muted};
            background: {colors.background}; border-color: {colors.border}; }}
        QPushButton:focus, QLineEdit:focus, QComboBox:focus,
        QTreeView:focus, QListView:focus, QPlainTextEdit:focus {{
            border-color: {colors.accent}; }}
        QLineEdit, QComboBox {{ background: {colors.surface};
            border: 1px solid {colors.border}; border-radius: 8px;
            padding: 9px 12px; selection-background-color: {colors.selected}; }}
        QComboBox::drop-down {{ border: none; width: 24px; }}
        QTreeView, QListView, QPlainTextEdit {{ background: {colors.surface};
            border: 1px solid {colors.border}; border-radius: 9px;
            alternate-background-color: {colors.background};
            selection-background-color: {colors.selected};
            selection-color: {colors.text}; }}
        QTreeView::item {{ padding: 8px 4px; min-height: 23px; }}
        QListView::item {{ padding: 11px; }}
        QHeaderView::section {{ background: {colors.background};
            color: {colors.text}; font-weight: 600; border: none;
            border-bottom: 1px solid {colors.border}; padding: 10px 6px; }}
        QTabWidget::pane {{ border: none; }}
        QTabBar::tab {{ background: transparent; color: {colors.muted};
            padding: 12px 14px; border-bottom: 2px solid transparent; }}
        QTabBar::tab:selected {{ color: {colors.accent};
            border-bottom: 2px solid {colors.accent}; }}
        QToolButton {{ background: {colors.surface}; color: {colors.text};
            border: 1px solid {colors.border}; border-radius: 7px;
            padding: 6px 10px; font-weight: 600; }}
        QToolButton:focus {{ border-color: {colors.accent}; }}
        QTextBrowser {{ background: {colors.surface}; border: 1px solid
            {colors.border}; border-radius: 8px; padding: 6px; }}
        QProgressBar {{ border: none; background: {colors.selected};
            border-radius: 4px; min-height: 6px; max-height: 6px; }}
        QProgressBar::chunk {{ background: #4d78e4; border-radius: 4px; }}
        QProgressBar[complete="true"]::chunk {{
            background: {colors.success}; border-radius: 4px; }}
        QScrollArea {{ background: transparent; border: none; }}
        QScrollArea > QWidget > QWidget {{ background: transparent; }}
        QScrollBar:vertical {{ width: 10px; background: transparent; }}
        QScrollBar::handle:vertical {{ background: {colors.border};
            border-radius: 5px; min-height: 30px; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar:horizontal {{ height: 10px; background: transparent; }}
        QScrollBar::handle:horizontal {{ background: {colors.border};
            border-radius: 5px; min-width: 30px; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        QStatusBar {{ color: {colors.muted}; background: {colors.background}; }}
        """
