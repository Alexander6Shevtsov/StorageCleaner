import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QEvent, QLibraryInfo, QSettings, QTimer, QTranslator
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication

from app_resources import app_icon_path
from app_version import __version__
from core.hashing import open_directory
from qt_ui.dock_icon import bundled_dock_icon_available, set_dock_icon
from qt_ui.main_window import MainWindow
from services.cleanup_journal import CleanupJournal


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
                if isinstance(window, MainWindow)
                and (window.view_model.busy or window.results.storage_worker.worker is not None)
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
            if application.platformName() == "cocoa" and (
                not getattr(sys, "frozen", False)
                or not bundled_dock_icon_available(Path(sys.executable))
            ):
                set_dock_icon(icon_path)
    return application


def run_application() -> int:
    parser = argparse.ArgumentParser(description="StorageCleaner")
    parser.add_argument("--state-dir", type=Path, help="Существующая закрытая папка настроек и журнала")
    options, qt_arguments = parser.parse_known_args()
    state_dir = Path(os.path.abspath(options.state_dir)) if options.state_dir is not None else None
    if state_dir is not None:
        try:
            with open_directory(state_dir) as descriptor:
                status = os.fstat(descriptor)
                if status.st_uid != os.geteuid() or status.st_mode & 0o077:
                    raise PermissionError("Папка состояния должна быть доступна только владельцу")
        except OSError as failure:
            parser.error(str(failure))
    application = create_application([sys.argv[0], *qt_arguments])
    if state_dir is None:
        settings = QSettings("StorageCleaner", "StorageCleaner")
        data_dir = Path.home() / "Library/Application Support/StorageCleaner"
    else:
        settings = QSettings(str(state_dir / "appearance.ini"), QSettings.Format.IniFormat)
        data_dir = state_dir / "journal"
    journal = CleanupJournal(data_dir) if sys.platform == "darwin" else None
    window = MainWindow(application, settings, journal)
    window.show()
    if journal is not None:
        QTimer.singleShot(0, lambda: window.view_model.start_recovery(quiet=True))
    return application.exec()
