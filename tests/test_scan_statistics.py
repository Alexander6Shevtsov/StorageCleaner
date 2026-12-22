import os
import unittest
from threading import Event
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTranslator
    from PySide6.QtGui import QFontMetricsF
    from PySide6.QtTest import QTest
except ModuleNotFoundError as failure:
    if failure.name == "PySide6":
        raise unittest.SkipTest("Qt-тесты требуют requirements-qt.txt") from failure
    raise

from models.scan_result import ScanProgress, ScanStage
from qt_ui.application import create_application
from qt_ui.main_window import MainWindow
from qt_ui.presentation import compact_size, local_number
from qt_ui.tasks import TaskProgress


class EnglishScanStatistics(QTranslator):
    def translate(self, context, source, disambiguation=None, n=-1):
        if context == "ScanStatistics":
            return {
                "Найдено:": "Found:", "Объём:": "Size:", "Ошибок:": "Errors:",
                "Пропусков:": "Skipped:", "Прошло:": "Elapsed:", "с": "s", "Б": "B",
            }.get(source)
        return None


class ScanStatisticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = create_application(["StorageCleaner scan statistics tests"])
        cls.application.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        self.window = MainWindow(self.application)
        self.addCleanup(self.close_window)
        self.scan = self.window.scan
        self.statistics = self.scan.statistics
        self.window.view_model.worker = SimpleNamespace(cancel=Event())
        self.window.view_model.task_kind = "scan"
        self.window.set_busy(True)
        self.window.show()
        self.application.processEvents()

    def close_window(self) -> None:
        self.window.view_model.worker = None
        self.window.view_model.task_kind = ""
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.application.processEvents()

    def show_sample(
        self, found: int, size: int, errors: int, skipped: int, elapsed: float,
    ) -> None:
        progress = ScanProgress(
            4, 10, "fixture", stage=ScanStage.ANALYSIS, found=found,
            analyzed_bytes=size, errors=errors, skipped=skipped,
        )
        self.window.view_model.progress_changed.emit(TaskProgress(
            ScanStage.ANALYSIS, filename="synthetic/fixture.bin", scan=progress,
        ))
        self.window.view_model.elapsed_changed.emit(elapsed)
        self.application.processEvents()

    def track_geometry(self) -> tuple:
        widgets = (
            self.scan.progress_panel, self.scan.stage, self.scan.current_file, self.scan.progress,
            self.statistics, *self.statistics.labels, self.scan.cancel_button,
        )
        return tuple((widget.mapTo(self.scan, QPoint()), widget.size()) for widget in widgets)

    def assert_geometry_stable(self, captions: tuple[str, ...], time_unit: str) -> None:
        for theme in ("light", "dark"):
            self.window.theme.set_mode(theme)
            for width, height in ((850, 620), (1040, 730), (850, 620)):
                with self.subTest(theme=theme, width=width, captions=captions):
                    self.window.resize(width, height)
                    QTest.qWait(20)
                    self.assertEqual(self.window.width(), width)
                    self.show_sample(8, 756, 1, 3, 9.02)
                    baseline = self.track_geometry()
                    for found, volume, errors, skipped, elapsed, displayed in (
                        (9, 1023, 9, 9, 9.49, 9),
                        (10, 1024, 10, 10, 9.50, 10),
                        (378_880, 188_888_888_888, 63, 18_568, 391.58, 392),
                        (111_111_111, 1024**5, 888_888_888, 999_999_999, 99_999.5, 100_000),
                        (0, 0, 0, 0, 0.0, 0),
                    ):
                        self.show_sample(found, volume, errors, skipped, elapsed)
                        self.assertEqual(self.track_geometry(), baseline)
                        formatted_volume = compact_size(volume)
                        if time_unit == "s" and formatted_volume.endswith(" Б"):
                            formatted_volume = formatted_volume[:-1] + "B"
                        values = (
                            local_number(found), formatted_volume, local_number(errors),
                            local_number(skipped), f"{local_number(displayed)} {time_unit}",
                        )
                        labels = self.statistics.labels
                        for index, (label, caption, value) in enumerate(zip(labels, captions, values)):
                            self.assertEqual(label.text(), f"{caption} {value}")
                            self.assertFalse(label.wordWrap())
                            self.assertTrue(self.statistics.rect().contains(label.geometry()))
                            for neighbor in labels[index + 1:]:
                                self.assertFalse(label.geometry().intersects(neighbor.geometry()))

    def test_russian_statistics_geometry_stays_stable(self) -> None:
        self.assert_geometry_stable(("Найдено:", "Объём:", "Ошибок:", "Пропусков:", "Прошло:"), "с")

    def test_english_statistics_geometry_stays_stable(self) -> None:
        language = EnglishScanStatistics()
        self.application.installTranslator(language)
        self.addCleanup(self.application.removeTranslator, language)
        QCoreApplication.sendEvent(self.statistics, QEvent(QEvent.Type.LanguageChange))
        self.assert_geometry_stable(("Found:", "Size:", "Errors:", "Skipped:", "Elapsed:"), "s")

    def test_statistics_digits_keep_the_original_typeface_and_equal_advance(self) -> None:
        reference = self.scan.current_file.font()
        for label in self.statistics.labels:
            font = label.font()
            self.assertEqual(font.family(), reference.family())
            self.assertEqual(font.pointSizeF(), reference.pointSizeF())
            self.assertEqual(font.weight(), reference.weight())
            metrics = QFontMetricsF(font)
            self.assertTrue(all(abs(metrics.horizontalAdvance(digit) - metrics.horizontalAdvance("0")) < 0.01
                                for digit in "123456789"))

    def test_overflow_preserves_full_value_without_changing_geometry(self) -> None:
        self.show_sample(8, 756, 1, 3, 9.02)
        baseline = self.track_geometry()
        extreme = 1_234_567_890_123
        self.show_sample(extreme, 756, 1, 3, 9.02)
        self.assertEqual(self.track_geometry(), baseline)
        full = f"Найдено: {local_number(extreme)}"
        self.assertEqual(self.statistics.found.toolTip(), full)
        self.assertEqual(self.statistics.found.accessibleName(), full)
        self.assertTrue(self.statistics.found.text().endswith("…"))
        self.show_sample(8, 756, 1, 3, 9.02)
        self.assertEqual(self.statistics.found.toolTip(), "")
        self.assertEqual(self.statistics.found.accessibleName(), "")
