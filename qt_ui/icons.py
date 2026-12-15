from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

PATHS = {
    "warning": '<path d="M12 3 22 20H2Z M12 9v5m0 3v1"/>',
    "recovery": '<path d="M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2"/>',
    "scan": '<circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/>',
    "duplicates": '<rect x="8" y="8" width="13" height="13" rx="3"/>'
                  '<path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
    "zip": '<rect x="4" y="3" width="16" height="18" rx="3"/>'
           '<path d="M11 3v3h2v3h-2v3h2v3h-2v3h2"/>',
    "reports": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Z"/>'
               '<path d="M14 3v6h6M8 13h8M8 17h5"/>',
    "settings": '<circle cx="12" cy="12" r="4"/>'
                '<path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2'
                'm10 10 2 2M5 19l2-2M17 7l2-2"/>',
    "folder": '<path d="M3 8V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2'
              'v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    "add": '<path d="M12 5v14M5 12h14"/>',
    "cancel": '<path d="m6 6 12 12M6 18 18 6"/>',
}


def icon(name: str, color: str, selected: str | None = None) -> QIcon:
    drawing = PATHS[name]
    result = QIcon()
    for mode, stroke in (
        (QIcon.Mode.Normal, color), (QIcon.Mode.Selected, selected or color),
    ):
        source = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
            f'fill="none" stroke="{stroke}" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round">{drawing}</svg>'
        )
        renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
        for ratio in (1, 2, 3):
            pixmap = QPixmap(32 * ratio, 32 * ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter)
            painter.end()
            pixmap.setDevicePixelRatio(ratio)
            result.addPixmap(pixmap, mode)
    return result
