import sys
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QLibraryInfo, QSettings, QTranslator
from PySide6.QtWidgets import QApplication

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
    existing = QApplication.instance()
    if existing is not None:
        if not isinstance(existing, QApplication):
            raise RuntimeError("Для интерфейса требуется QApplication")
        return existing
    application = CleanerApplication(
        list(sys.argv if arguments is None else arguments)
    )
    application.setApplicationName("StorageCleaner")
    application.setOrganizationName("StorageCleaner")
    application.setStyle("Fusion")
    return application


def run_application() -> int:
    application = create_application()
    window = MainWindow(application, QSettings("StorageCleaner", "StorageCleaner"))
    window.show()
    return application.exec()
