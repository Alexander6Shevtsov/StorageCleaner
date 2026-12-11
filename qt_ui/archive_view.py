from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QHeaderView, QLineEdit, QTableView,
    QTabWidget, QVBoxLayout, QWidget,
)

from models.scan_result import FileRecord, ZipManifest
from qt_ui.presentation import compact_size
from qt_ui.table_models import ModelIndex
from qt_ui.theme import fixed_font
from qt_ui.widgets import text_label


class ArchiveRows(QAbstractTableModel):
    def __init__(self, manifest: ZipManifest, names: bool, parent: QWidget) -> None:
        super().__init__(parent)
        self.manifest = manifest
        self.names = names
        self.headers = (
            ("CP437", "Кандидат UTF-8", "Исходные байты, hex") if names else
            ("Имя в манифесте", "Тип", "Размер", "SHA-256 записи")
        )
        self.fixed = fixed_font()

    def rowCount(self, /, parent: ModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        if self.names:
            return len(self.manifest.name_ambiguities)
        return len(self.manifest.entries)

    def columnCount(self, /, parent: ModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.headers)

    def headerData(
        self, section: int, orientation: Qt.Orientation, /,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if (orientation == Qt.Orientation.Horizontal
                and role == Qt.ItemDataRole.DisplayRole
                and 0 <= section < len(self.headers)):
            return self.headers[section]
        return None

    def data(
        self, index: ModelIndex, /, role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.FontRole and index.column() == len(self.headers) - 1:
            return self.fixed
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        if self.names:
            item = self.manifest.name_ambiguities[index.row()]
            values = (item.cp437_filename, item.utf8_filename, item.raw_filename_hex)
        else:
            entry = self.manifest.entries[index.row()]
            kinds = {"file": "Файл", "directory": "Папка", "symlink": "Ссылка"}
            kind = kinds[entry.kind]
            values = (entry.filename, kind, compact_size(entry.size), entry.sha256)
        value = values[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"<qt>{escape(value)}</qt>"
        return value


class ArchiveDialog(QDialog):
    def __init__(
        self, record: FileRecord, manifest: ZipManifest, parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Записи архива")
        self.resize(880, 480)
        layout = QVBoxLayout(self)
        label = text_label(record.path.name, "section", True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        fields = QFormLayout()
        checksum_font = fixed_font()
        for field, checksum in (
            ("SHA-256 файла", record.sha256),
            ("SHA-256 содержимого", manifest.content_sha256),
            ("SHA-256 метаданных", manifest.metadata_sha256),
        ):
            value = QLineEdit(checksum)
            value.setReadOnly(True)
            value.setFont(checksum_font)
            value.setAccessibleName(field)
            fields.addRow(text_label(field), value)
        layout.addLayout(fields)
        if manifest.name_ambiguities:
            layout.addWidget(text_label(
                "Ограничение. UTF-8 — кандидат, сравнение содержимого исключено.",
                "warning", True,
            ))
        tabs = QTabWidget()
        layout.addWidget(tabs)
        for names, title in ((False, "Записи"), (True, "Варианты имён")):
            if names and not manifest.name_ambiguities:
                continue
            table = QTableView()
            table.setModel(ArchiveRows(manifest, names, table))
            table.setAlternatingRowColors(True)
            table.setWordWrap(False)
            table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
            tabs.addTab(table, title)
            shortcut = QShortcut(QKeySequence.StandardKey.Copy, table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda view=table: self.copy_cell(view))
        if manifest.name_ambiguities:
            tabs.setCurrentIndex(1)
        layout.addWidget(text_label("Выберите ячейку и нажмите ⌘C, чтобы скопировать."))

    @staticmethod
    def copy_cell(table: QTableView) -> None:
        value = table.currentIndex().data()
        if isinstance(value, str):
            QApplication.clipboard().setText(value)
