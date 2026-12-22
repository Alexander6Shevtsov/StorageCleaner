from math import ceil, floor

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QResizeEvent
from PySide6.QtWidgets import QGridLayout, QLabel, QLayout, QSizePolicy, QWidget

from qt_ui.presentation import compact_size, local_number


TABULAR_DIGITS = QFont.Tag.fromString("tnum")
COUNTER_SAMPLE = local_number(888_888_888)
SIZE_SAMPLE = f"{local_number(888_888.88, 2)} TiB"
HORIZONTAL_SPACING = 14


class ScanMetric(QLabel):
    def __init__(self) -> None:
        super().__init__()
        self.caption = ""
        self.value = ""
        self.sample = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", "muted")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        digits_font = QFont()
        digits_font.setFeature(TABULAR_DIGITS, 1)
        self.setFont(digits_font)

    def set_caption(self, caption: str, sample: str) -> None:
        self.caption, self.sample = caption, sample
        self.updateGeometry()
        self.refresh_text()

    def set_value(self, value: str) -> None:
        if self.value != value:
            self.value = value
            self.refresh_text()

    def sizeHint(self) -> QSize:
        metrics = QFontMetricsF(self.font())
        width = ceil(metrics.horizontalAdvance(f"{self.caption} {self.sample}"))
        return QSize(width, ceil(metrics.height()))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.updateGeometry()
            self.refresh_text()

    def refresh_text(self) -> None:
        full = f"{self.caption} {self.value}"
        rendered = self.fontMetrics().elidedText(
            full, Qt.TextElideMode.ElideRight, self.sizeHint().width(),
        )
        self.setText(rendered)
        overflow = full if rendered != full else ""
        self.setAccessibleName(overflow)
        self.setToolTip(overflow)


class ScanStatistics(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(HORIZONTAL_SPACING)
        self.grid.setVerticalSpacing(4)
        self.grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.grid.setColumnStretch(4, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.found, self.volume, self.errors, self.skipped, self.elapsed = (
            ScanMetric() for _ in range(5)
        )
        self.labels = self.found, self.volume, self.errors, self.skipped, self.elapsed
        self.values = (0, 0, 0, 0)
        self.seconds = 0
        self.wide: bool | None = None
        self.translate_labels()

    def sizeHint(self) -> QSize:
        return QSize(0, self.grid.sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.arrange()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.translate_labels()
        elif event.type() == QEvent.Type.FontChange:
            self.arrange()

    def arrange(self) -> None:
        required = sum(label.sizeHint().width() for label in self.labels) + 4 * HORIZONTAL_SPACING
        wide = self.width() >= required
        if wide == self.wide:
            return
        self.wide = wide
        for label in self.labels:
            self.grid.removeWidget(label)
        for position, label in enumerate(self.labels[:-1]):
            row, column = (0, position) if wide else divmod(position, 2)
            self.grid.addWidget(
                label, row, column, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
        self.grid.addWidget(
            self.elapsed, 0, 4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )
        self.updateGeometry()

    def translate_labels(self) -> None:
        self.found.set_caption(self.tr("Найдено:"), COUNTER_SAMPLE)
        self.volume.set_caption(self.tr("Объём:"), SIZE_SAMPLE)
        self.errors.set_caption(self.tr("Ошибок:"), COUNTER_SAMPLE)
        self.skipped.set_caption(self.tr("Пропусков:"), COUNTER_SAMPLE)
        self.elapsed.set_caption(
            self.tr("Прошло:"), f"{local_number(8_888_888)} {self.tr('с')}",
        )
        self.set_counts(*self.values)
        self.update_elapsed()
        self.arrange()
        self.updateGeometry()

    def set_counts(self, found: int, analyzed_bytes: int, errors: int, skipped: int) -> None:
        self.values = (found, analyzed_bytes, errors, skipped)
        size = compact_size(analyzed_bytes)
        if size.endswith(" Б"):
            size = f"{size[:-1]}{self.tr('Б')}"
        self.found.set_value(local_number(found))
        self.volume.set_value(size)
        self.errors.set_value(local_number(errors))
        self.skipped.set_value(local_number(skipped))

    def set_elapsed(self, seconds: float) -> None:
        rounded = floor(max(seconds, 0.0) + 0.5)
        if rounded != self.seconds:
            self.seconds = rounded
            self.update_elapsed()

    def update_elapsed(self) -> None:
        self.elapsed.set_value(f"{local_number(self.seconds)} {self.tr('с')}")
