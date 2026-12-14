from html import escape
from math import ceil

from PySide6.QtCore import QSizeF, Qt, Slot
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from qt_ui.presentation import PreparedReport, compact_size, local_date, local_number
from qt_ui.theme import ThemeManager
from qt_ui.widgets import LocalTextBrowser, Panel, text_label

SAMPLE_LIMIT = 12


class LocalPreview(LocalTextBrowser):
    def __init__(self) -> None:
        super().__init__()
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().documentLayout().documentSizeChanged.connect(self.fit_height)
        self.setFixedHeight(36)

    @Slot(QSizeF)
    def fit_height(self, size: QSizeF) -> None:
        if size.height() > 0:
            self.setFixedHeight(ceil(size.height()) + 16)


class FormattedReport(QScrollArea):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.theme = theme
        self.snapshot: PreparedReport | None = None
        self.rendered: set[QToolButton] = set()
        content = QWidget()
        self.setWidget(content)
        layout = QVBoxLayout(content)
        self.date = text_label(
            "Здесь появится отчёт завершённой проверки.", "muted", True
        )
        layout.addWidget(self.date)
        self.sections: list[tuple[QToolButton, LocalPreview]] = []
        for title in (
            "Сводка", "Дубликаты", "Архивы с одинаковым содержимым",
            "Ошибки и ограничения", "Файлы",
        ):
            panel = Panel()
            panel.content.setContentsMargins(14, 10, 14, 10)
            panel.content.setSpacing(8)
            toggle = QToolButton()
            toggle.setText(title)
            toggle.setCheckable(True)
            toggle.setArrowType(Qt.ArrowType.RightArrow)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            panel.content.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
            browser = LocalPreview()
            browser.setOpenLinks(False)
            browser.setOpenExternalLinks(False)
            browser.setAccessibleName(title)
            browser.hide()
            panel.content.addWidget(browser)
            toggle.toggled.connect(browser.setVisible)
            toggle.toggled.connect(self.section_changed)
            panel.hide()
            self.sections.append((toggle, browser))
            layout.addWidget(panel)
        layout.addStretch()
        theme.changed.connect(self.invalidate)

    def invalidate(self) -> None:
        self.rendered.clear()
        self.refresh()

    def section_changed(self, opened: bool) -> None:
        sender = self.sender()
        if isinstance(sender, QToolButton):
            sender.setArrowType(
                Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
            )
        if opened:
            self.refresh()

    def set_snapshot(self, snapshot: PreparedReport) -> None:
        self.snapshot = snapshot
        self.rendered.clear()
        self.date.setText(local_date(snapshot.report.created_utc))
        for toggle, browser in self.sections:
            panel = toggle.parentWidget()
            if panel is not None:
                panel.show()
            browser.clear()
        self.sections[0][0].setChecked(True)
        self.refresh()

    def refresh(self) -> None:
        snapshot = self.snapshot
        if snapshot is None:
            return
        stats = snapshot.stats
        overview = (
            ("Проверено путей", local_number(stats.files), ""),
            ("Логический объём", compact_size(stats.logical_bytes), ""),
            ("Теоретическая экономия", compact_size(stats.savings), ""),
            ("Ошибки и пропуски", local_number(stats.issues - stats.limitations), ""),
            ("Известные ограничения", local_number(stats.limitations), ""),
        )
        duplicates = tuple(
            (group.summary.name, compact_size(group.summary.savings or 0),
             group.summary.digest) for group in snapshot.duplicates[:SAMPLE_LIMIT]
        )
        archives = tuple(
            (group.summary.name, group.summary.location, group.summary.digest)
            for group in snapshot.zip_sections[1][:SAMPLE_LIMIT]
        )
        issues = tuple(
            (group.summary.name, group.summary.note[:800], "")
            for group in snapshot.issues[:SAMPLE_LIMIT]
        )
        files = tuple(
            (
                record.file,
                compact_size(record.size) if record.sha256 is not None
                else f"{compact_size(record.size)} · SHA-256 не вычислялся",
                record.sha256 or "",
            )
            for record in snapshot.report.inventory[:SAMPLE_LIMIT]
        )
        counts = (
            len(overview), len(snapshot.duplicates), stats.zip_groups,
            stats.issues, stats.files,
        )
        for (toggle, browser), rows, count in zip(
            self.sections, (overview, duplicates, archives, issues, files),
            counts, strict=True,
        ):
            if toggle.isChecked() and toggle not in self.rendered:
                self.render_section(browser, rows, count)
                self.rendered.add(toggle)

    def render_section(
        self, browser: LocalPreview, rows: tuple[tuple[str, str, str], ...], count: int,
    ) -> None:
        colors = self.theme.colors
        if not rows:
            browser.setPlainText("Нет записей в этом разделе.")
            return
        cells = "".join(
            f'<tr><td><b>{escape(name)}</b></td><td>{escape(value)}</td></tr>'
            + (f'<tr><td colspan="2">{browser.checksum_html(digest)}</td></tr>'
               if digest else "")
            for name, value, digest in rows
        )
        caption = (
            f"<p>Показано {len(rows)} из {local_number(count)}. "
            "Полные данные доступны в экспорте.</p>" if count > len(rows) else ""
        )
        browser.setHtml(
            f'<body style="color:{colors.text}; background:{colors.surface}">'
            f'<table width="100%" border="1" cellspacing="0" cellpadding="6" '
            f'style="border-color:{colors.border}">{cells}</table>{caption}</body>'
        )
