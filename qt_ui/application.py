import sys
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QLibraryInfo, QSettings, QTranslator
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication

from app_resources import app_icon_path
from app_version import __version__
from qt_ui.dock_icon import set_dock_icon
from qt_ui.main_window import MainWindow


class CleanerApplication(QApplication):
    def __init__(self, arguments: list[str]) -> None:
        super().__init__(arguments)
        self.translator = QTranslator(self)
        if self.translator.load(
            "qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath),
        ):
            self.installTranslator(self.translator)

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit:
            active = [
                window for window in self.topLevelWidgets()
                if isinstance(window, MainWindow) and window.view_model.busy
            ]
            if active:
                for window in active:
                    window.close()
                return True
        return super().event(event)


def create_application(
    arguments: Sequence[str] | None = None,
) -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = CleanerApplication(
            list(sys.argv if arguments is None else arguments)
        )
        application.setApplicationName("StorageCleaner")
        application.setOrganizationName("StorageCleaner")
        application.setStyle("Fusion")
    elif not isinstance(application, QApplication):
        raise RuntimeError("Для интерфейса требуется QApplication")
    application.setApplicationVersion(__version__)
    icon_path = app_icon_path()
    if icon_path is not None:
        pixmap = QPixmap(str(icon_path))
        if not pixmap.isNull():
            application.setWindowIcon(QIcon(pixmap))
            if application.platformName() == "cocoa":
                set_dock_icon(icon_path)
    return application


def run_application() -> int:
    application = create_application()
    window = MainWindow(application, QSettings("StorageCleaner", "StorageCleaner"))
    window.show()
    return application.exec()
