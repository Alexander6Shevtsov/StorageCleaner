from collections.abc import Callable, Iterable, Mapping, Sequence
from html import escape
from pathlib import Path
from threading import Event

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QPlainTextEdit, QProgressBar, QSpinBox, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from core.errors import check_cancel
from core.report_index import ReportIndex
from models.cleanup import CleanupMode, CleanupPlan, CleanupResult, CleanupStatus
from models.scan_result import FileRecord, ScanResult
from qt_ui.presentation import IndexedDuplicateRows, PreparedReport, RowGroup, TableRow, compact_size, local_number
from qt_ui.system_trash import supports_trash
from qt_ui.table_models import RESULT_FLAGS, SORT_ROLE, ModelIndex, ResultTreeModel
from qt_ui.tasks import ReplaceableTask, TaskOperation, TaskOutcome, TaskValue
from qt_ui.theme import ThemeManager
from qt_ui.widgets import ResultTable, action_button, announce_error, disclosure, text_label
from services.cleanup_plan import CleanupSelection, GroupKey, different_attributes

CHECKABLE_RESULT_FLAGS = RESULT_FLAGS | Qt.ItemFlag.ItemIsUserCheckable
CONTENT_WARNING = (
    "Режим «По содержимому» допускает различия во времени последнего открытия файла, "
    "которое записывает macOS. У копий могут отличаться даты в Finder и Spotlight."
)


class CleanupTreeModel(ResultTreeModel):
    deferred_child_threshold = 1_024
    selection_changed = Signal()
    reason_sort_changed = Signal()
    headers = (*ResultTreeModel.headers[:6], "Очистка")

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.selection: CleanupSelection | None = None
        self.enabled = False
        self.positions: Mapping[GroupKey, int] = {}
        self._checkable_rows: dict[int, bool] = {}

    def set_groups(self, groups: Sequence[RowGroup]) -> None:
        self._checkable_rows.clear()
        super().set_groups(groups)

    def set_selection(
        self, selection: CleanupSelection | None, groups: Sequence[RowGroup],
        visible: Iterable[GroupKey] | None = None,
    ) -> None:
        same_groups = groups is self.groups
        previous = self.selection
        self.selection = selection
        self._checkable_rows.clear()
        if selection is None:
            self.positions = {}
        elif not same_groups or previous is None:
            self.positions = groups.index.positions if isinstance(groups, IndexedDuplicateRows) else {
                (group.summary.size, group.summary.digest): index
                for index, group in enumerate(groups)
                if group.summary.size is not None and group.summary.digest
            }
        if not same_groups:
            self.set_groups(groups)
            self.selection_changed.emit()
        elif selection is None:
            self.invalidate_sort(6)
            if previous is not None:
                self.reason_sort_changed.emit()
            self.selection_changed.emit()
        else:
            self.refresh_groups(self.positions if visible is None else visible)

    def row_record(self, index: ModelIndex) -> FileRecord | None:
        row = self.row_data(index)
        return row.record if row is not None and index.column() == 0 else None

    def _can_check(self, record: FileRecord, selection: CleanupSelection) -> bool:
        identity = id(record)
        checkable = self._checkable_rows.get(identity)
        if checkable is None:
            checkable = selection.can_select(record)
            self._checkable_rows[identity] = checkable
        return checkable

    def _keeper(self, record: FileRecord) -> FileRecord | None:
        selection = self.selection
        return selection.keeper_for(record) if selection else None

    def detail_note(self, row: TableRow) -> str:
        selection, record = self.selection, row.record
        if selection is None or record is None:
            return row.note
        detail = selection.blocker_for(record, detailed=True) or None
        if detail is None and selection.keeper_for(record) == record:
            detail = "Сохраняется в своей разновидности."
        return "\n".join(filter(None, (detail, row.note)))

    def sort_value(self, row: TableRow, column: int) -> int | str:
        if column == 6 and (record := row.record) is not None and (selection := self.selection) is not None:
            return selection.blocker_for(record) or (
                "Сохраняется" if selection.keeper_for(record) == record else ""
            )
        return super().sort_value(row, column)

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role == SORT_ROLE:
            return super().data(index, role)
        if role not in (
            Qt.ItemDataRole.CheckStateRole, Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.ToolTipRole,
        ):
            return super().data(index, role)
        row = self.row_data(index)
        record = row.record if row is not None else None
        selection = self.selection
        if record is not None and selection is not None:
            if role == Qt.ItemDataRole.CheckStateRole:
                if index.column() == 0 and self._can_check(record, selection):
                    return Qt.CheckState.Checked if selection.is_selected(record) else Qt.CheckState.Unchecked
                return None
            keeper = self._keeper(record)
            blocker = selection.blocker_for(record)
            detail = selection.blocker_for(record, detailed=True)
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
                if index.column() == 0 and keeper == record and not blocker:
                    return f"{record.path.name} · Сохраняется"
            if index.column() == 6 and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole, SORT_ROLE):
                return blocker or ("Сохраняется" if keeper == record else "")
            if index.column() == 6 and role == Qt.ItemDataRole.ToolTipRole:
                return f"<qt>{escape(detail)}</qt>" if detail else None
            if role == Qt.ItemDataRole.ToolTipRole:
                details = super().data(index, role)
                if isinstance(details, str):
                    reason = detail or ("Выбран для сохранения." if keeper == record else "")
                    if reason:
                        return details.replace("</qt>", f"<br>{escape(reason)}</qt>")
        if index.isValid() and index.column() == 6 and role == Qt.ItemDataRole.DisplayRole:
            return ""
        return super().data(index, role)

    def flags(self, index: ModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        selection = self.selection
        if self.enabled and selection is not None and index.internalId() != 0 and index.column() == 0:
            record = self.row_record(index)
            if record is not None and self._can_check(record, selection):
                return CHECKABLE_RESULT_FLAGS
        return RESULT_FLAGS

    def setData(self, index: ModelIndex, value: object, role: int = Qt.ItemDataRole.EditRole) -> bool:
        selection = self.selection
        record = self.row_record(index)
        if (
            role != Qt.ItemDataRole.CheckStateRole or selection is None or record is None
            or not self.flags(index) & Qt.ItemFlag.ItemIsUserCheckable
        ):
            return False
        changed = selection.set_selected(record, value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value))
        if changed:
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            self.selection_changed.emit()
        return changed

    def refresh_groups(self, keys: Iterable[GroupKey], *, check_only: bool = False) -> None:
        roles = [Qt.ItemDataRole.CheckStateRole]
        reason_roles = [
            Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole,
            Qt.ItemDataRole.ToolTipRole,
        ]
        if not check_only:
            self._checkable_rows.clear()
            roles.extend(reason_roles)
            self.invalidate_sort(6)
        for key in keys:
            position = self.positions.get(key)
            if position is None:
                continue
            parent = self.group_index(position)
            count = self.rowCount(parent)
            if count:
                self.dataChanged.emit(self.index(0, 0, parent), self.index(count - 1, 0, parent), roles)
                if not check_only:
                    self.dataChanged.emit(
                        self.index(0, 6, parent), self.index(count - 1, 6, parent),
                        [*reason_roles, SORT_ROLE],
                    )
        if not check_only:
            self.reason_sort_changed.emit()
        self.selection_changed.emit()


class CleanupConfirmationDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        host = parent.window()
        super().__init__(host, Qt.WindowType.Widget)
        self.host = host
        self.setObjectName("cleanupConfirmation")
        self.setAutoFillBackground(True)

    def center_in_host(self) -> None:
        width = min(780, self.host.width())
        height = min(500, self.host.height())
        self.setGeometry((self.host.width() - width) // 2, (self.host.height() - height) // 2, width, height)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.host:
            if event.type() == QEvent.Type.Resize:
                self.center_in_host()
            if event.type() == QEvent.Type.Close:
                self.reject()
                return True
        return super().eventFilter(watched, event)

    def run(self) -> QDialog.DialogCode:
        direct = Qt.FindChildOption.FindDirectChildrenOnly
        siblings = self.host.findChildren(QWidget, options=direct)
        actions = self.host.findChildren(QAction, options=direct)
        disabled = [widget for widget in (*siblings, *actions) if widget is not self and widget.isEnabled()]
        focus = QApplication.focusWidget()
        self.host.installEventFilter(self)
        try:
            for widget in disabled:
                widget.setEnabled(False)
            self.center_in_host()
            self.raise_()
            self.show()
            return self.exec()
        finally:
            self.host.removeEventFilter(self)
            for widget in disabled:
                if isValid(widget):
                    widget.setEnabled(True)
            if focus is not None and isValid(focus) and focus.isVisible() and focus.isEnabled():
                focus.setFocus()


def _dialog(
    title: str, hint: str, body: str, parent: QWidget, *, confirmation: bool = False,
) -> tuple[QDialog, QDialogButtonBox]:
    dialog = CleanupConfirmationDialog(parent) if confirmation else QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(780, 500)
    layout = QVBoxLayout(dialog)
    if confirmation:
        dialog.setAccessibleName(title)
        layout.addWidget(text_label(title, "title", True))
    layout.addWidget(text_label(hint, wrap=True))
    viewer = QPlainTextEdit()
    viewer.setReadOnly(True)
    viewer.setAccessibleName(title)
    viewer.setPlainText(body)
    layout.addWidget(viewer, 1)
    buttons = QDialogButtonBox()
    layout.addWidget(buttons)
    buttons.rejected.connect(dialog.reject)
    return dialog, buttons


def _path_text(path: Path) -> str:
    return repr(str(path))


def confirm_cleanup(plan: CleanupPlan, parent: QWidget) -> bool:
    page_size = 128

    def page_text(number: int) -> str:
        start = (number - 1) * page_size
        sections = []
        for item in plan.items[start:start + page_size]:
            detail = (
                f"В корзину  {_path_text(item.target.path)}  ·  {compact_size(item.target.size)}\n"
                f"Сохранить  {_path_text(item.keeper.path)}"
            )
            if plan.mode == CleanupMode.CONTENT and (names := different_attributes(item.keeper, item.target)):
                detail += "\nРазличаются  " + ", ".join(name.decode("utf-8", "backslashreplace") for name in names)
            sections.append(detail)
        return "\n\n".join(sections)

    warning = "\n" + CONTENT_WARNING if plan.mode == CleanupMode.CONTENT else ""
    dialog, buttons = _dialog(
        "Подтверждение переноса в корзину",
        f"Выбрано файлов  {local_number(len(plan.items))} · "
        f"Логический объём  {compact_size(plan.logical_bytes)}\n"
        "Перед переносом приложение заново проверит обе копии. "
        "Файлы в корзине продолжают занимать место." + warning,
        page_text(1), parent, confirmation=True,
    )
    if len(plan.items) > page_size:
        pages = QSpinBox(dialog)
        count = (len(plan.items) + page_size - 1) // page_size
        pages.setAccessibleName("Страница плана очистки")
        pages.setPrefix("Страница ")
        pages.setRange(1, count)
        pages.setSuffix(f" из {local_number(count)}")
        pages.setKeyboardTracking(False)
        viewer = dialog.findChild(QPlainTextEdit)
        pages.valueChanged.connect(lambda number: viewer.setPlainText(page_text(number)))
        dialog.layout().insertWidget(dialog.layout().indexOf(buttons), pages)
    cancel = buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
    confirm = buttons.addButton("Переместить в корзину", QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.accepted.connect(dialog.accept)
    confirm.setAutoDefault(False)
    cancel.setDefault(True)
    cancel.setFocus()
    assert isinstance(dialog, CleanupConfirmationDialog)
    try:
        return dialog.run() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


class DuplicatesPage(QWidget):
    background_threshold = 2_000
    cleanup_requested = Signal(object)
    cancel_requested = Signal()

    def __init__(self, theme: ThemeManager, durable_journal: bool = False) -> None:
        super().__init__()
        self.busy = False
        self.confirming = False
        self.preparing = False
        self.large_report = False
        self.cleaning = False
        self.operation = ReplaceableTask(self)
        self.durable_journal = durable_journal
        self.available = supports_trash()
        self.report: ScanResult | None = None
        self._duplicate_index: ReportIndex | None = None
        self._pending_snapshot: PreparedReport | None = None
        self.logs: list[CleanupResult] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.table = ResultTable(theme, filters=True, model_type=CleanupTreeModel, paged=True)
        self.table.tree.setObjectName("cleanupTree")
        model = self.table.model
        assert isinstance(model, CleanupTreeModel)
        self.model = model
        self.table.proxy.setDynamicSortFilter(False)
        self.model.reason_sort_changed.connect(self.resort_reasons)
        self.model.enabled = self.available
        self.selection_controls = QWidget()
        selection_layout = QVBoxLayout(self.selection_controls)
        selection_layout.setContentsMargins(0, 0, 0, 0)
        self.selection_options = QWidget()
        options_layout = QVBoxLayout(self.selection_options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        self.selection_button = disclosure("Управление выбором", self.selection_options)
        selection_layout.addWidget(self.selection_button, 0, Qt.AlignmentFlag.AlignLeft)
        selection_layout.addWidget(self.selection_options)
        layout.addWidget(self.selection_controls)
        mode_controls = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.setAccessibleName("Проверка копий")
        for mode in CleanupMode:
            self.mode_combo.addItem(
                "С учётом метаданных" if mode == CleanupMode.STRICT else mode.value, mode,
            )
        mode_label = text_label("Проверка копий")
        mode_label.setBuddy(self.mode_combo)
        mode_controls.addWidget(mode_label)
        mode_controls.addWidget(self.mode_combo)
        mode_controls.addStretch()
        options_layout.addLayout(mode_controls)
        self.mode_warning = text_label(CONTENT_WARNING, "muted", True)
        self.mode_warning.hide()
        options_layout.addWidget(self.mode_warning)
        self.mode_combo.currentIndexChanged.connect(self.change_mode)
        group_controls = QHBoxLayout()
        self.keep_button = action_button("Оставить выбранный")
        self.keep_button.clicked.connect(self.choose_keeper)
        group_controls.addWidget(self.keep_button)
        self.group_button = action_button("Выбрать копии в группе")
        self.group_button.clicked.connect(self.select_group)
        group_controls.addWidget(self.group_button)
        self.all_button = action_button("Выбрать лишние копии")
        self.all_button.setToolTip("Выбрать подходящие копии во всех группах, включая скрытые фильтром")
        self.all_button.clicked.connect(self.select_all)
        group_controls.addWidget(self.all_button)
        self.clear_button = action_button("Снять выбор")
        self.clear_button.clicked.connect(self.clear_selection)
        group_controls.addWidget(self.clear_button)
        group_controls.addStretch()
        options_layout.addLayout(group_controls)
        layout.addWidget(self.table, 1)
        self.operation_error = text_label("", "muted", True)
        self.operation_error.hide()
        layout.addWidget(self.operation_error)
        self.cleanup_actions = QWidget()
        footer = QHBoxLayout(self.cleanup_actions)
        footer.setContentsMargins(0, 0, 0, 0)
        self.count = text_label("", "muted", True)
        footer.addWidget(self.count, 1)
        self.file_checkbox = QCheckBox("Выбрать текущий файл")
        self.file_checkbox.clicked.connect(self.toggle_current_file)
        footer.addWidget(self.file_checkbox)
        self.log_button = action_button("Журнал очистки")
        self.log_button.clicked.connect(self.show_log)
        self.log_button.setVisible(not durable_journal)
        footer.addWidget(self.log_button)
        self.move_button = action_button("Переместить в корзину", True)
        self.move_button.clicked.connect(self.preview)
        footer.addWidget(self.move_button)
        layout.addWidget(self.cleanup_actions)
        self.progress_area = QWidget()
        progress_row = QHBoxLayout(self.progress_area)
        progress_row.setContentsMargins(0, 0, 0, 0)
        self.progress_label = text_label("", "muted", True)
        progress_row.addWidget(self.progress_label, 1)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Прогресс очистки")
        progress_row.addWidget(self.progress)
        self.cancel_button = action_button("Отменить оставшиеся")
        self.cancel_button.clicked.connect(self.cancel_operation)
        progress_row.addWidget(self.cancel_button)
        layout.addWidget(self.progress_area)
        self.progress_area.hide()
        self.model.selection_changed.connect(self.sync_controls)
        self.model.selection_changed.connect(lambda: self.table.render_details(self.table.selected_row()))
        self.table.tree.selectionModel().selectionChanged.connect(self.sync_controls)
        self.table.tree.selectionModel().currentChanged.connect(self.sync_controls)
        self.sync_controls()

    def _visible_groups(self) -> tuple[GroupKey, ...]:
        proxy = self.table.proxy
        keys = []
        for row in range(proxy.rowCount()):
            source = proxy.mapToSource(proxy.index(row, 0))
            summary = self.model.group_at(source.row()).summary
            if summary.size is not None and summary.digest:
                keys.append((summary.size, summary.digest))
        return tuple(keys)

    def set_snapshot(self, snapshot: PreparedReport, *, cleanup_enabled: bool = True) -> None:
        self._pending_snapshot = None
        self.cancel_operation()
        self.operation_error.hide()
        self.report = snapshot.report if cleanup_enabled else None
        self._duplicate_index = snapshot.duplicate_index if cleanup_enabled else None
        self.large_report = snapshot.stats.duplicate_paths > self.background_threshold
        if self.available and self.report is not None:
            if self.large_report:
                self._pending_snapshot = snapshot
                self.table.tree.selectionModel().clear()
                self.model.set_selection(None, ())
                self.table.tree.setColumnHidden(6, True)
                self._prepare_mode(self.report, self.cleanup_mode())
                return
            selection = CleanupSelection(self.report, self.cleanup_mode())
        else:
            selection = None
        self._install_snapshot(snapshot, selection)

    def _install_snapshot(self, snapshot: PreparedReport, selection: CleanupSelection | None) -> None:
        self.table.tree.selectionModel().clear()
        self.model.set_selection(selection, snapshot.duplicates)
        self.table.empty.setText("Одинаковые файлы не найдены.")
        self.table.tree.setColumnHidden(6, selection is None or not selection.has_blockers)
        self.table.selection_changed()
        self.table.refresh_count()
        stats = snapshot.stats
        if 0 < stats.duplicate_groups <= 10 and stats.duplicate_paths <= 16:
            self.table.tree.expandAll()

    def invalidate(self) -> None:
        self.cancel_operation()
        self.report = None
        self._duplicate_index = None
        self.model.set_selection(None, self.model.groups)
        self.sync_controls()
        self.table.tree.setColumnHidden(6, True)
        self.table.tree.viewport().update()

    def release_report(self) -> None:
        self.operation.shutdown()
        self.preparing = False
        self._pending_snapshot = None
        self.report = None
        self._duplicate_index = None
        self.model.set_selection(None, ())

    def closeEvent(self, event) -> None:
        self.operation.shutdown()
        self.preparing = False
        super().closeEvent(event)

    def set_busy(self, busy: bool, cleaning: bool) -> None:
        self.busy = busy
        self.cleaning = cleaning
        self._update_enabled()

    def _update_enabled(self) -> None:
        self.model.enabled = self.available and not (self.busy or self.confirming or self.preparing)
        self.table.tree.viewport().update()
        self.progress_area.setVisible(self.cleaning or self.preparing)
        self.sync_controls()

    def _restore_mode(self) -> None:
        selection = self.model.selection
        mode = selection.mode if selection is not None else self.cleanup_mode()
        with QSignalBlocker(self.mode_combo):
            self.mode_combo.setCurrentIndex(self.mode_combo.findData(mode))
        self.mode_warning.setVisible(mode == CleanupMode.CONTENT)

    @Slot()
    def cancel_operation(self) -> None:
        self.operation.cancel()
        if self.preparing:
            self.preparing = False
            self.cancel_button.setText("Отменить оставшиеся")
            self._restore_mode()
            self._update_enabled()
            if self.model.selection is None:
                self._publish_pending_read_only()
                self.operation_error.setText("Подготовка отменена. Выберите режим проверки копий.")
                self.operation_error.show()
        elif self.cleaning and self.sender() is self.cancel_button:
            self.cancel_requested.emit()

    def _publish_pending_read_only(self) -> None:
        snapshot, self._pending_snapshot = self._pending_snapshot, None
        if snapshot is not None:
            self._install_snapshot(snapshot, None)

    def _submit(
        self, label: str, operation: TaskOperation, apply: Callable[[TaskValue], None],
    ) -> None:
        self.preparing = True
        self.operation_error.hide()
        self.cancel_button.setText("Отмена")
        self.set_progress(label, 0, 0, "", True)
        self._update_enabled()

        def done(outcome: TaskOutcome) -> None:
            self.preparing = False
            self.cancel_button.setText("Отменить оставшиеся")
            self._update_enabled()
            if outcome.value is not None:
                apply(outcome.value)
            else:
                self._restore_mode()
                self._publish_pending_read_only()
                if outcome.error:
                    self.operation_error.setText(outcome.error)
                    self.operation_error.show()
                    announce_error(self.operation_error, outcome.error)

        self.operation.submit(operation, done)

    def set_progress(
        self, stage: str, processed: int, total: int, filename: str, can_cancel: bool,
    ) -> None:
        self.progress_label.setText(stage)
        self.progress_label.setToolTip(repr(filename) if filename else "")
        self.progress_label.setAccessibleDescription(filename)
        self.progress.setRange(0, total)
        if total:
            self.progress.setValue(processed)
        self.cancel_button.setEnabled(can_cancel)

    def current_group(self) -> GroupKey | None:
        row = self.table.selected_row()
        if row is not None and isinstance(row.size, int) and row.digest:
            return row.size, row.digest
        return None

    def cleanup_mode(self) -> CleanupMode:
        return CleanupMode(self.mode_combo.currentData())

    @Slot()
    def change_mode(self) -> None:
        mode = self.cleanup_mode()
        self.mode_warning.setVisible(mode == CleanupMode.CONTENT)
        if self.available and self.report is not None:
            self._prepare_mode(self.report, mode)

    def _prepare_mode(self, report: ScanResult, mode: CleanupMode) -> None:
        def apply(value: TaskValue) -> None:
            assert isinstance(value, CleanupSelection)
            if self.report is not report or self.cleanup_mode() != mode:
                return
            snapshot, self._pending_snapshot = self._pending_snapshot, None
            if snapshot is not None:
                self._install_snapshot(snapshot, value)
                return
            self.model.set_selection(value, self.model.groups, self._visible_groups())
            self.table.tree.setColumnHidden(6, not value.has_blockers)

        if self.large_report:
            previous = self.model.selection
            index = self._duplicate_index

            def prepare(cancel: Event, _publish) -> CleanupSelection:
                if previous is not None:
                    return previous.with_mode(mode, cancel)
                return CleanupSelection(report, mode, cancel=cancel, index=index)

            self._submit("Подготовка выбора дубликатов", prepare, apply)
        else:
            apply(CleanupSelection(report, mode))

    @Slot()
    def resort_reasons(self) -> None:
        proxy = self.table.proxy
        if proxy.sortColumn() == 6:
            proxy.sort(6, proxy.sortOrder())

    @Slot()
    def sync_controls(self) -> None:
        selection = self.model.selection
        enabled = selection is not None and not (self.busy or self.confirming or self.preparing)
        row = self.table.selected_row()
        record = row.record if row else None
        selected = selection.selected_count if selection is not None else 0
        self.selection_controls.setVisible(bool(self.available and self.report is not None and self.model.groups))
        self.cleanup_actions.setVisible(bool(selection is not None and selection.groups) or bool(self.logs))
        self.move_button.setVisible(selection is not None)
        self.count.setVisible(selection is not None)
        self.mode_combo.setEnabled(bool(
            self.available and self.report is not None and not (self.busy or self.confirming or self.preparing)
        ))
        selectable = bool(enabled and record and self.model._can_check(record, selection))
        self.keep_button.setEnabled(selectable)
        self.file_checkbox.setEnabled(selectable)
        self.file_checkbox.setVisible(bool(selection is not None and selection.groups))
        name = f"Выбрать для очистки: {record.path.name}" if record else "Выбрать текущий файл"
        if self.file_checkbox.accessibleName() != name:
            self.file_checkbox.setAccessibleName(name)
        description = str(record.path) if record is not None else ""
        if self.file_checkbox.accessibleDescription() != description:
            self.file_checkbox.setAccessibleDescription(description)
        with QSignalBlocker(self.file_checkbox):
            self.file_checkbox.setChecked(bool(selection is not None and record and selection.is_selected(record)))
        self.group_button.setEnabled(bool(enabled and selection.group_is_eligible(self.current_group())))
        self.all_button.setEnabled(bool(enabled and selection.has_eligible_groups))
        self.clear_button.setEnabled(bool(enabled and selected))
        self.move_button.setEnabled(bool(enabled and selected))
        self.log_button.setEnabled(
            not (self.confirming or self.preparing) and (not self.busy if self.durable_journal else bool(self.logs))
        )
        if selection is not None:
            self.count.setText(
                f"Выбрано {local_number(selected)} · Логический объём {compact_size(selection.logical_bytes)}"
            )

    @Slot(bool)
    def toggle_current_file(self, checked: bool) -> None:
        tree = self.table.tree
        current = tree.currentIndex()
        if self.file_checkbox.isEnabled() and tree.selectionModel().isSelected(current):
            index = self.table.proxy.mapToSource(current.siblingAtColumn(0))
            value = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            if self.model.setData(index, value, Qt.ItemDataRole.CheckStateRole):
                return
        self.sync_controls()

    @Slot()
    def choose_keeper(self) -> None:
        selection = self.model.selection
        row = self.table.selected_row()
        if self.keep_button.isEnabled() and selection is not None and row and row.record:
            record = row.record
            selection.set_keeper(record)
            self.model.refresh_groups(((record.size, record.sha256),))
            self.table.tree.setColumnHidden(6, not selection.has_blockers)

    @Slot()
    def select_group(self) -> None:
        selection = self.model.selection
        key = self.current_group()
        if self.group_button.isEnabled() and selection is not None and key is not None:
            selection.select_extras(key)
            self.model.refresh_groups((key,), check_only=True)

    @Slot()
    def select_all(self) -> None:
        selection = self.model.selection
        if not self.all_button.isEnabled() or selection is None:
            return

        def refresh() -> None:
            keys = (key for key in self._visible_groups() if selection.group_is_eligible(key))
            self.model.refresh_groups(keys, check_only=True)

        def prepare(cancel: Event, _publish) -> CleanupSelection:
            staged.select_extras(cancel=cancel)
            check_cancel(cancel)
            return staged

        def apply(value: TaskValue) -> None:
            assert isinstance(value, CleanupSelection)
            if self.model.selection is not selection:
                return
            selection.apply_bulk_selection(value)
            refresh()

        if self.large_report:
            staged = selection.copy_for_work(selecting=True)
            self._submit("Выбор лишних копий", prepare, apply)
        else:
            selection.select_extras()
            refresh()

    @Slot()
    def clear_selection(self) -> None:
        selection = self.model.selection
        if self.clear_button.isEnabled() and selection is not None:
            selection.clear()
            self.model.refresh_groups(self._visible_groups(), check_only=True)

    @Slot()
    def preview(self) -> None:
        selection = self.model.selection
        if not self.move_button.isEnabled() or selection is None:
            return
        if selection.selected_count > self.background_threshold:
            staged = selection.copy_for_work()

            def prepare(cancel: Event, _publish) -> CleanupPlan:
                check_cancel(cancel)
                plan = staged.plan()
                check_cancel(cancel)
                return plan

            self._submit("Подготовка плана очистки", prepare, self._show_plan)
        else:
            self._show_plan(selection.plan())

    def _show_plan(self, value: TaskValue) -> None:
        assert isinstance(value, CleanupPlan)
        report = self.report
        selection = self.model.selection
        if self.busy or report is None or selection is None or selection.mode != value.mode:
            return
        self.confirming = True
        self._update_enabled()
        accepted = False
        try:
            accepted = confirm_cleanup(value, self)
            if accepted and self.report is report and self.model.selection is selection:
                self.cleanup_requested.emit(value)
        finally:
            self.confirming = False
            self._update_enabled()
            if not accepted:
                QTimer.singleShot(0, self.move_button, self.restore_cleanup_focus)

    @Slot()
    def restore_cleanup_focus(self) -> None:
        if self.move_button.isVisible() and self.move_button.isEnabled():
            host = self.window()
            active = QApplication.activeWindow()
            if isinstance(active, CleanupConfirmationDialog) and active.host is host:
                host.activateWindow()
            self.move_button.setFocus(Qt.FocusReason.OtherFocusReason)

    @Slot(object)
    def add_log(self, result: CleanupResult) -> None:
        if not self.durable_journal:
            self.logs.append(result)
        self.sync_controls()

    @Slot()
    def show_log(self) -> None:
        sections = []
        for result in reversed(self.logs):
            counts = {status: sum(entry.status == status for entry in result.entries) for status in CleanupStatus}
            lines = [
                f"Перемещено  {counts[CleanupStatus.MOVED]} · "
                f"Пропущено  {counts[CleanupStatus.SKIPPED]} · Ошибок  {counts[CleanupStatus.FAILED]} · "
                f"Логический объём в корзине  {compact_size(result.logical_bytes)}"
            ]
            if result.cancelled:
                lines.append("Оставшиеся операции отменены.")
            for entry in result.entries:
                lines.append(f"{entry.status}  {_path_text(entry.item.target.path)}")
                if entry.detail:
                    lines.append(entry.detail)
                if entry.trash_path is not None:
                    lines.append(f"Корзина  {_path_text(entry.trash_path)}")
            sections.append("\n".join(lines))
        dialog, buttons = _dialog(
            "Журнал очистки", "Логический объём соответствует размеру файлов, перемещённых в корзину.",
            "\n\n".join(sections), self,
        )
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        dialog.exec()
        dialog.deleteLater()
