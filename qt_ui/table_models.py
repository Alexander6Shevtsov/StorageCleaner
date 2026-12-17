import html
from typing import overload

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QFont, QIcon

from qt_ui.presentation import RowGroup, TableRow, compact_size, local_number

SORT_ROLE = int(Qt.ItemDataRole.UserRole)
GROUP_ROLE = SORT_ROLE + 2
MATCH_ROLE = SORT_ROLE + 4
type ModelIndex = QModelIndex | QPersistentModelIndex


class ResultTreeModel(QAbstractItemModel):
    deferred_child_threshold: int | None = None
    headers = (
        "Файл / группа", "Расположение", "Размер", "SHA-256",
        "Путей", "Объём копий", "Причина",
    )

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.groups: tuple[RowGroup, ...] = ()
        self.file_icons: dict[str, QIcon] = {}
        self._sort_column = -1
        self._sort_keys: dict[int, tuple[int | str, ...]] = {}
        self._deferred_groups: set[int] = set()

    def set_groups(self, groups: tuple[RowGroup, ...]) -> None:
        if groups is self.groups:
            return
        self.beginResetModel()
        self.groups = groups
        threshold = self.deferred_child_threshold
        self._deferred_groups = {
            position for position, group in enumerate(groups)
            if len(group.children) > threshold
        } if threshold is not None else set()
        self.invalidate_sort_keys()
        self.endResetModel()

    def invalidate_sort_keys(self, column: int | None = None) -> None:
        if column is None or column == self._sort_column:
            self._sort_keys.clear()
            self._sort_column = -1

    def sort_value(self, row: TableRow, column: int) -> int | str:
        value = (row.name, row.location, row.size, row.digest,
                 row.copies, row.savings, row.note)[column]
        return -1 if value is None else value

    def sort_key(self, index: ModelIndex) -> int | str:
        column = index.column()
        if column != self._sort_column:
            self.invalidate_sort_keys()
            self._sort_column = column
        identity = index.internalId()
        keys = self._sort_keys.get(identity)
        if keys is None:
            rows = (
                (group.summary for group in self.groups) if identity == 0
                else self.groups[identity - 1].children
            )
            def normalize(value: int | str) -> int | str:
                return value.casefold() if isinstance(value, str) else value

            keys = tuple(normalize(self.sort_value(row, column)) for row in rows)
            self._sort_keys[identity] = keys
        return keys[index.row()]

    def detail_note(self, row: TableRow) -> str:
        return row.note

    def columnCount(self, parent: ModelIndex = QModelIndex()) -> int:
        return len(self.headers)

    def rowCount(self, parent: ModelIndex = QModelIndex()) -> int:
        if not parent.isValid():
            return len(self.groups)
        if parent.column() != 0 or parent.internalId() != 0:
            return 0
        position = parent.row()
        if 0 <= position < len(self.groups) and position not in self._deferred_groups:
            return len(self.groups[position].children)
        return 0

    def canFetchMore(self, parent: ModelIndex) -> bool:
        return (
            parent.isValid() and parent.column() == 0 and parent.internalId() == 0
            and parent.row() in self._deferred_groups
        )

    def hasChildren(self, parent: ModelIndex = QModelIndex()) -> bool:
        return self.canFetchMore(parent) or self.rowCount(parent) > 0

    def fetchMore(self, parent: ModelIndex) -> None:
        if not self.canFetchMore(parent):
            return
        position = parent.row()
        count = len(self.groups[position].children)
        self.beginInsertRows(parent, 0, count - 1)
        self._deferred_groups.remove(position)
        self.endInsertRows()

    def index(
        self, row: int, column: int, parent: ModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if row < 0 or not 0 <= column < len(self.headers):
            return QModelIndex()
        if not parent.isValid():
            if row < len(self.groups):
                return self.createIndex(row, column, 0)
            return QModelIndex()
        if parent.column() != 0 or parent.internalId() != 0:
            return QModelIndex()
        position = parent.row()
        if (0 <= position < len(self.groups) and position not in self._deferred_groups
                and row < len(self.groups[position].children)):
            return self.createIndex(row, column, position + 1)
        return QModelIndex()

    @overload
    def parent(self, /) -> QObject | None:
        ...

    @overload
    def parent(self, child: ModelIndex, /) -> QModelIndex:
        ...

    def parent(
        self, child: ModelIndex | None = None, /,
    ) -> QObject | QModelIndex | None:
        if child is None:
            return super().parent()
        if not child.isValid() or child.internalId() == 0:
            return QModelIndex()
        return self.createIndex(child.internalId() - 1, 0, 0)

    def row_data(self, index: ModelIndex) -> TableRow | None:
        if not index.isValid():
            return None
        if index.internalId() == 0:
            if 0 <= index.row() < len(self.groups):
                return self.groups[index.row()].summary
        else:
            group_position = index.internalId() - 1
            if 0 <= group_position < len(self.groups):
                children = self.groups[group_position].children
                if 0 <= index.row() < len(children):
                    return children[index.row()]
        return None

    def data(
        self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        record = self.row_data(index)
        if record is None:
            return None
        values = (
            record.name, record.location, record.size, record.digest,
            record.copies, record.savings, record.note,
        )
        value = values[index.column()]
        group_position = (
            index.row() if index.internalId() == 0 else index.internalId() - 1
        )
        group = self.groups[group_position]
        if role == GROUP_ROLE:
            return group
        if index.column() == 0 and role == Qt.ItemDataRole.DecorationRole:
            if record.warning:
                symbol = "warning"
            elif group.children and index.internalId() == 0:
                symbol = "duplicates"
            elif record.name.casefold().endswith(".zip"):
                symbol = "zip"
            else:
                symbol = "reports"
            return self.file_icons.get(symbol)
        if (role == Qt.ItemDataRole.FontRole and index.internalId() == 0
                and group.children):
            font = QFont()
            font.setWeight(QFont.Weight.DemiBold)
            return font
        if role == SORT_ROLE:
            return self.sort_value(record, index.column())
        if role == MATCH_ROLE:
            if index.column() == 1 and record.record is not None:
                return str(record.record.path)
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            if index.column() == 6 and record.note:
                text = record.note
            elif record.record is not None:
                text = str(record.record.path)
            else:
                text = record.location or record.name
            return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() in (2, 4, 5):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if value is None or value == "":
            return "—"
        if index.column() in (2, 5) and isinstance(value, int):
            return compact_size(value)
        if index.column() == 3 and isinstance(value, str):
            return value[:12]
        if index.column() == 6 and isinstance(value, str):
            return value.split("\n", 1)[0]
        if isinstance(value, int):
            return local_number(value)
        return str(value)

    def headerData(
        self, section: int, orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if (orientation == Qt.Orientation.Horizontal
                and role == Qt.ItemDataRole.DisplayRole
                and 0 <= section < len(self.headers)):
            return self.headers[section]
        return None

    def flags(self, index: ModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


class ResultFilterModel(QSortFilterProxyModel):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.query = ""
        self.criterion = "all"
        self.setSortRole(SORT_ROLE)

    def set_query(self, query: str) -> None:
        normalized = query.casefold().strip()
        if normalized == self.query:
            return
        self.beginFilterChange()
        self.query = normalized
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        if not self.dynamicSortFilter() and self.sortColumn() >= 0:
            self.sort(self.sortColumn(), self.sortOrder())

    def set_criterion(self, criterion: str) -> None:
        if criterion == self.criterion:
            return
        self.beginFilterChange()
        self.criterion = criterion
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        if not self.dynamicSortFilter() and self.sortColumn() >= 0:
            self.sort(self.sortColumn(), self.sortOrder())

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        if source_parent.isValid():
            return True
        source = self.sourceModel()
        if not isinstance(source, ResultTreeModel):
            return False
        if not 0 <= source_row < len(source.groups):
            return False
        group = source.groups[source_row]
        if self.query and self.query not in group.search_text:
            return False
        summary = group.summary
        if self.criterion == "savings" and not summary.savings:
            return False
        if self.criterion == "multiple" and (summary.copies or 0) < 3:
            return False
        if self.criterion == "empty" and summary.size != 0:
            return False
        return True

    def lessThan(self, left: ModelIndex, right: ModelIndex) -> bool:
        source = self.sourceModel()
        if not isinstance(source, ResultTreeModel):
            return False
        first = source.sort_key(left)
        second = source.sort_key(right)
        if isinstance(first, int) and isinstance(second, int):
            return first < second
        return str(first) < str(second)
