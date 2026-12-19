import html
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import overload

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QFont, QIcon

from qt_ui.presentation import (
    DUPLICATE_NOTE, IndexedChildren, IndexedDuplicateRows, RowGroup, TableRow, compact_size, local_number,
)

SORT_ROLE = int(Qt.ItemDataRole.UserRole)
GROUP_ROLE = SORT_ROLE + 2
MATCH_ROLE = SORT_ROLE + 4
RESULT_FLAGS = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
type ModelIndex = QModelIndex | QPersistentModelIndex


@dataclass(slots=True)
class _ChildPage:
    order: list[int]
    ranks: list[int] = field(default_factory=list)
    start: int = 0
    window_size: int = 0

    def reorder(self, order: list[int], anchors: set[int]) -> tuple[list[int], set[int]]:
        count = len(self.ranks)
        if count == len(order):
            self.order = order
            self.ranks = list(range(count))
            return self.ranks, set()

        if self.window_size:
            shown = {self.order[rank] for rank in self.ranks}
            self.order = order
            self.start = 0
            retained = set()
            self.ranks = []
            for rank, entry in enumerate(order):
                if entry in shown:
                    self.ranks.append(rank)
                if entry in anchors:
                    retained.add(rank)
                if len(self.ranks) == count:
                    break
            desired = sorted(retained.union(range(min(self.window_size, len(order)))))
            return desired, retained

        shown = {self.order[rank] for rank in self.ranks}
        self.order = order
        previous = []
        desired = []
        retained = set()
        free = count - len(anchors)
        for rank, entry in enumerate(order):
            if entry in shown:
                previous.append(rank)
            if entry in anchors:
                retained.add(rank)
                desired.append(rank)
            elif free:
                free -= 1
                desired.append(rank)
            if len(previous) == len(desired) == count:
                break
        self.ranks = previous
        return desired, retained

    def missing(self, limit: int) -> Iterator[tuple[int, int]]:
        count = len(self.ranks)
        if count == 0 or self.ranks[-1] == count - 1:
            if count < len(self.order):
                yield count, min(count + limit, len(self.order))
            return
        start = 0
        for rank in (*self.ranks, len(self.order)):
            if start < rank:
                end = min(rank, start + limit)
                yield start, end
                limit -= end - start
                if not limit:
                    return
            start = rank + 1


class ResultTreeModel(QAbstractItemModel):
    child_availability_changed = Signal()
    deferred_child_threshold: int | None = None
    child_fetch_size = 1_024
    headers = (
        "Файл / группа", "Расположение", "Размер", "SHA-256",
        "Путей", "Объём копий", "Причина",
    )

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.groups: Sequence[RowGroup] = ()
        self.file_icons: dict[str, QIcon] = {}
        self.sort_spec = (-1, Qt.SortOrder.AscendingOrder)
        self._sort_dirty = False
        self._sorting = False
        self._group_order: list[int] = []
        self._group_rows: list[int] = []
        self._deferred_groups: dict[int, _ChildPage | None] = {}
        self._child_orders: dict[int, list[int]] = {}
        self._fetching_groups: set[int] = set()

    def set_groups(self, groups: Sequence[RowGroup]) -> None:
        if groups is self.groups:
            return
        self.beginResetModel()
        self.groups = groups
        threshold = self.deferred_child_threshold
        if threshold is None:
            self._deferred_groups = {}
        elif isinstance(groups, IndexedDuplicateRows):
            self._deferred_groups = {
                position: None for position in range(len(groups)) if groups.child_count(position) > threshold
            } if groups.max_children > threshold else {}
        else:
            self._deferred_groups = {
                position: None for position, group in enumerate(groups) if len(group.children) > threshold
            }
        self._child_orders.clear()
        self._fetching_groups.clear()
        self._sort_dirty = False
        self._order_groups()
        self.endResetModel()

    def group_at(self, row: int) -> RowGroup:
        return self.groups[self._group_order[row]]

    def group_index(self, position: int) -> QModelIndex:
        return self.createIndex(self._group_rows[position], 0, 0)

    def invalidate_sort(self, column: int) -> None:
        if self.sort_spec[0] == column:
            self._sort_dirty = True

    def sort_value(self, row: TableRow, column: int) -> int | str:
        field_name = ("name", "location", "size", "digest", "copies", "savings", "note")[column]
        value = getattr(row, field_name)
        return -1 if value is None else value

    def normalized_sort_value(self, row: TableRow, column: int) -> int | str:
        value = self.sort_value(row, column)
        return value.casefold() if isinstance(value, str) else value

    def _order_groups(self) -> None:
        column, order = self.sort_spec
        positions = range(len(self.groups))
        descending = order == Qt.SortOrder.DescendingOrder
        if column < 0:
            self._group_order = list(reversed(positions) if descending else positions)
        else:
            groups = self.groups
            if isinstance(groups, IndexedDuplicateRows):
                metadata = groups.index.report.exact_duplicates
                keys = (
                    groups.name_keys.__getitem__,
                    lambda position: "",
                    lambda position: metadata[position].size,
                    lambda position: metadata[position].sha256.casefold(),
                    lambda position: len(metadata[position].files),
                    lambda position: metadata[position].possible_local_bytes,
                    lambda position: DUPLICATE_NOTE.casefold(),
                )
                key = keys[column]
            else:
                key = lambda position: self.normalized_sort_value(groups[position].summary, column)
            self._group_order = sorted(positions, key=key, reverse=descending)
        self._group_rows = [0] * len(self.groups)
        for row, position in enumerate(self._group_order):
            self._group_rows[position] = row

    def _order_children(self, position: int) -> list[int]:
        column, order = self.sort_spec
        children = self.groups[position].children
        positions = range(len(children))
        descending = order == Qt.SortOrder.DescendingOrder
        if column < 0:
            return list(reversed(positions) if descending else positions)
        if isinstance(children, IndexedChildren) and column < 4:
            keys = (
                lambda record: record.name.casefold(),
                lambda record: (record.directory.name or record.directory.anchor).casefold(),
                lambda record: record.size,
                lambda record: (record.sha256 or "").casefold(),
            )
            extract = keys[column]
            records, ordinals = children.records, children.ordinals
            return sorted(positions, key=lambda entry: extract(records[ordinals[entry]]), reverse=descending)
        return sorted(positions, key=lambda entry: self.normalized_sort_value(children[entry], column),
                      reverse=descending)

    def _child_order(self, position: int) -> list[int]:
        order = self._child_orders.get(position)
        if order is None:
            order = self._order_children(position)
            self._child_orders[position] = order
        return order

    def _child_entry(self, position: int, row: int) -> int:
        page = self._deferred_groups.get(position)
        if page is not None:
            return page.order[page.ranks[row]]
        return self._child_order(position)[row]

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        requested = (column, order)
        if self._sorting or column >= len(self.headers) or (requested == self.sort_spec and not self._sort_dirty):
            return
        if not self.groups:
            self.sort_spec = requested
            return
        self._sorting = True
        try:
            self._sort_rows(requested)
        finally:
            self._sorting = False
            self.child_availability_changed.emit()

    def _sort_rows(self, requested: tuple[int, Qt.SortOrder]) -> None:
        hint = QAbstractItemModel.LayoutChangeHint.VerticalSortHint
        layout_args = ("QList<QPersistentModelIndex>", "QAbstractItemModel::LayoutChangeHint")
        previous_spec = self.sort_spec
        previous_order = self._group_order
        previous_rows = self._group_rows
        self.sort_spec = requested
        try:
            self._order_groups()
            next_order = self._group_order
            next_rows = self._group_rows
            next_children = {
                position: self._order_children(position)
                for position, page in self._deferred_groups.items()
                if page is not None
            }
        finally:
            self.sort_spec = previous_spec
            self._group_order = previous_order
            self._group_rows = previous_rows

        self.layoutAboutToBeChanged[layout_args].emit([], hint)
        try:
            indexes = self.persistentIndexList()
            identities = []
            pinned: dict[int, set[int]] = defaultdict(set)
            for index in indexes:
                identity = index.internalId()
                if identity:
                    position = identity - 1
                    entry = self._child_entry(position, index.row())
                    pinned[position].add(entry)
                    identities.append((position, entry))
                else:
                    identities.append((self._group_order[index.row()], None))

            self.sort_spec = requested
            try:
                next_cached = {
                    position: self._order_children(position)
                    for position in pinned
                    if self._deferred_groups.get(position) is None
                }
            finally:
                self.sort_spec = previous_spec

            replacements = []
            next_pages = {}
            for position, page in self._deferred_groups.items():
                if page is None:
                    continue
                staged = _ChildPage(page.order, page.ranks, page.start, page.window_size)
                desired, retained = staged.reorder(next_children[position], pinned.get(position, set()))
                next_pages[position] = staged
                if staged.ranks != desired:
                    replacements.append((position, staged, desired, retained))

            mapped = []
            child_rows: dict[int, dict[int, int]] = {}
            for index, (position, entry) in zip(indexes, identities, strict=True):
                if entry is None:
                    row = next_rows[position]
                else:
                    rows = child_rows.get(position)
                    if rows is None:
                        page = next_pages.get(position)
                        ordered = (page.order[rank] for rank in page.ranks) if page else next_cached[position]
                        rows = {item: row for row, item in enumerate(ordered) if item in pinned[position]}
                        child_rows[position] = rows
                    row = rows[entry]
                mapped.append(self.createIndex(row, index.column(), index.internalId()))

            deferred_groups = self._deferred_groups | next_pages
            persistent = [QPersistentModelIndex(index) for index in indexes]
            previous_dirty = self._sort_dirty
            previous_cached = self._child_orders
            previous_deferred = self._deferred_groups
            self.sort_spec = requested
            self._sort_dirty = False
            self._group_order = next_order
            self._group_rows = next_rows
            self._child_orders = next_cached
            self._deferred_groups = deferred_groups
            try:
                self.changePersistentIndexList(indexes, mapped)
            except BaseException:
                self.sort_spec = previous_spec
                self._sort_dirty = previous_dirty
                self._group_order = previous_order
                self._group_rows = previous_rows
                self._child_orders = previous_cached
                self._deferred_groups = previous_deferred
                super().changePersistentIndexList([QModelIndex(index) for index in persistent], indexes)
                raise
        finally:
            self.layoutChanged[layout_args].emit([], hint)

        for position, page, desired, retained in replacements:
            self._replace_page(self.group_index(position), page, desired, retained)

    def _replace_page(
        self, parent: QModelIndex, page: _ChildPage, desired: list[int], retained: set[int],
    ) -> None:
        last = len(page.ranks) - 1
        for row in range(last, -2, -1):
            if row >= 0 and page.ranks[row] not in retained:
                continue
            if row < last:
                remaining = page.ranks.copy()
                del remaining[row + 1:last + 1]
                self.beginRemoveRows(parent, row + 1, last)
                page.ranks = remaining
                self.endRemoveRows()
            last = row - 1

        first = 0
        for row, rank in enumerate(desired):
            if rank in retained:
                self._insert_ranks(parent, page, first, desired[first:row])
                first = row + 1
        self._insert_ranks(parent, page, first, desired[first:])

    def _insert_ranks(
        self, parent: QModelIndex, page: _ChildPage, row: int, ranks: list[int] | range,
    ) -> None:
        if ranks:
            expanded = page.ranks.copy()
            expanded[row:row] = ranks
            self.beginInsertRows(parent, row, row + len(ranks) - 1)
            page.ranks = expanded
            self.endInsertRows()

    def detail_note(self, row: TableRow) -> str:
        return row.note

    def columnCount(self, parent: ModelIndex = QModelIndex()) -> int:
        return len(self.headers)

    def rowCount(self, parent: ModelIndex = QModelIndex()) -> int:
        if not parent.isValid():
            return len(self.groups)
        if parent.column() != 0 or parent.internalId() != 0:
            return 0
        if not 0 <= parent.row() < len(self.groups):
            return 0
        return self._child_count(self._group_order[parent.row()])

    def _child_count(self, position: int) -> int:
        if position in self._deferred_groups:
            page = self._deferred_groups[position]
            return len(page.ranks) if page else 0
        return len(self.groups[position].children)

    def canFetchMore(self, parent: ModelIndex) -> bool:
        if not self._deferred_groups or self._sorting or not self.hasChildren(parent) or not parent.isValid():
            return False
        position = self._group_order[parent.row()]
        return (position in self._deferred_groups and position not in self._fetching_groups
                and self._child_count(position) < len(self.groups[position].children))

    def hasChildren(self, parent: ModelIndex = QModelIndex()) -> bool:
        if not parent.isValid():
            return bool(self.groups)
        position = parent.row()
        return (
            parent.column() == 0 and parent.internalId() == 0
            and 0 <= position < len(self.groups)
            and bool(self.groups[self._group_order[position]].children)
        )

    def fetchMore(self, parent: ModelIndex) -> None:
        self._fetch_children(parent, self.child_fetch_size)

    def fetch_remaining(self, parent: ModelIndex) -> None:
        if self.canFetchMore(parent):
            self._fetch_children(parent, len(self.group_at(parent.row()).children))

    def child_page(self, parent: ModelIndex) -> tuple[int, int, int] | None:
        if not self.hasChildren(parent) or not parent.isValid():
            return None
        position = self._group_order[parent.row()]
        if position not in self._deferred_groups:
            return None
        page = self._deferred_groups[position]
        return (page.start, len(page.ranks), len(page.order)) if page else (0, 0, len(self.groups[position].children))

    def show_child_page(self, parent: QModelIndex, start: int, size: int) -> None:
        if self._sorting or not parent.isValid():
            return
        position = self._group_order[parent.row()]
        if position not in self._deferred_groups or position in self._fetching_groups:
            return
        page = self._deferred_groups[position]
        if page is None:
            page = _ChildPage(self._order_children(position))
            self._deferred_groups[position] = page
        if not 0 <= start < len(page.order):
            return
        desired = list(range(start, min(start + size, len(page.order))))
        if page.ranks == desired:
            return
        self._fetching_groups.add(position)
        try:
            self._replace_page(parent, page, desired, set(page.ranks).intersection(desired))
            page.start = start
            page.window_size = size
        finally:
            self._fetching_groups.remove(position)
            self.child_availability_changed.emit()

    def _fetch_children(self, parent: ModelIndex, limit: int) -> None:
        if not self.canFetchMore(parent):
            return
        position = self._group_order[parent.row()]
        page = self._deferred_groups[position]
        if page is None:
            page = _ChildPage(self._order_children(position))
            self._deferred_groups[position] = page
        self._fetching_groups.add(position)
        try:
            for first, last in page.missing(limit):
                row = bisect_left(page.ranks, first)
                self._insert_ranks(parent, page, row, range(first, last))
        finally:
            self._fetching_groups.remove(position)
            self.child_availability_changed.emit()

    def index(
        self, row: int, column: int, parent: ModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if row < 0 or not 0 <= column < len(self.headers):
            return QModelIndex()
        if not parent.isValid():
            if row < len(self.groups):
                return self.createIndex(row, column, 0)
            return QModelIndex()
        if row >= self.rowCount(parent):
            return QModelIndex()
        position = self._group_order[parent.row()]
        if position not in self._deferred_groups:
            self._child_order(position)
        return self.createIndex(row, column, position + 1)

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
        return self.group_index(child.internalId() - 1)

    def row_data(self, index: ModelIndex) -> TableRow | None:
        if not index.isValid():
            return None
        identity = index.internalId()
        row = index.row()
        if identity == 0:
            return self.group_at(row).summary if 0 <= row < len(self.groups) else None
        position = identity - 1
        if 0 <= position < len(self.groups) and 0 <= row < self._child_count(position):
            return self.groups[position].children[self._child_entry(position, row)]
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
            self._group_order[index.row()] if index.internalId() == 0 else index.internalId() - 1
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
        return RESULT_FLAGS if index.isValid() else Qt.ItemFlag.NoItemFlags


class ResultFilterModel(QSortFilterProxyModel):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.query = ""
        self.criterion = "all"

    def sortColumn(self) -> int:
        source = self.sourceModel()
        return source.sort_spec[0] if isinstance(source, ResultTreeModel) else -1

    def sortOrder(self) -> Qt.SortOrder:
        source = self.sourceModel()
        return source.sort_spec[1] if isinstance(source, ResultTreeModel) else Qt.SortOrder.AscendingOrder

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        source = self.sourceModel()
        if isinstance(source, ResultTreeModel):
            source.sort(column, order)

    def set_query(self, query: str) -> None:
        normalized = query.casefold().strip()
        if normalized == self.query:
            return
        self.beginFilterChange()
        self.query = normalized
        self.prepare_filter()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_criterion(self, criterion: str) -> None:
        if criterion == self.criterion:
            return
        self.beginFilterChange()
        self.criterion = criterion
        self.prepare_filter()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        if source_parent.isValid() or (not self.query and self.criterion == "all"):
            return True
        source = self.sourceModel()
        if not isinstance(source, ResultTreeModel):
            return False
        if not 0 <= source_row < len(source.groups):
            return False
        return self.accepts_group(source.group_at(source_row))

    def prepare_filter(self) -> None:
        pass

    def accepts_group(self, group: RowGroup) -> bool:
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


class PagedResultFilterModel(ResultFilterModel):
    groups_per_page = 128
    files_per_page = 256

    def __init__(self, source: ResultTreeModel, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tree = source
        self.page = 0
        self.match_count = 0
        self.page_start = 0
        self._rows: range | set[int] = range(0)
        self.anchor = QPersistentModelIndex()
        source.modelReset.connect(self.reset_page)
        source.layoutChanged.connect(self.update_page_after_sort)
        self.setSourceModel(source)
        self.reset_page()

    @property
    def page_count(self) -> int:
        return max(1, (self.match_count + self.groups_per_page - 1) // self.groups_per_page)

    def _set_rows(self, anchor: int = -1) -> None:
        total = len(self._tree.groups)
        groups = self._tree.groups
        if not self.query and self.criterion == "all":
            hits = None
        elif isinstance(groups, IndexedDuplicateRows):
            metadata = groups.index.report.exact_duplicates
            query, criterion = self.query, self.criterion
            hits = [
                row for row, position in enumerate(self._tree._group_order)
                if (not query or query in groups.search[position])
                and (criterion != "savings" or metadata[position].possible_local_bytes)
                and (criterion != "multiple" or len(metadata[position].files) >= 3)
                and (criterion != "empty" or metadata[position].size == 0)
            ]
        else:
            hits = [row for row in range(total) if self.accepts_group(self._tree.group_at(row))]
        self.match_count = total if hits is None else len(hits)
        if anchor >= 0:
            rank = anchor if hits is None else bisect_left(hits, anchor)
            if hits is None or (rank < len(hits) and hits[rank] == anchor):
                self.page = rank // self.groups_per_page
        self.page = min(self.page, self.page_count - 1)
        start = min(self.page * self.groups_per_page, max(0, self.match_count - self.groups_per_page))
        self.page_start = start
        stop = min(start + self.groups_per_page, self.match_count)
        self._rows = range(start, stop) if hits is None else set(hits[start:stop])

    def reset_page(self) -> None:
        self.anchor = QPersistentModelIndex()
        self.prepare_filter()

    def prepare_filter(self) -> None:
        self.page = 0
        self._set_rows(self.anchor.row())

    def update_page_after_sort(self) -> None:
        self._set_rows(self.anchor.row())

    def go_to_page(self, page: int) -> None:
        if page == self.page or not 0 <= page < self.page_count:
            return
        self.beginFilterChange()
        self.page = page
        self._set_rows()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        return source_parent.isValid() or source_row in self._rows

    def canFetchMore(self, parent: ModelIndex) -> bool:
        if not parent.isValid():
            return False
        source = self.mapToSource(parent)
        return self._tree.canFetchMore(source) and not self._tree.rowCount(source)

    def fetchMore(self, parent: ModelIndex) -> None:
        if self.canFetchMore(parent):
            self.show_files(parent, 0)

    def show_files(self, parent: ModelIndex, start: int) -> None:
        self._tree.show_child_page(self.mapToSource(parent), start, self.files_per_page)
