from pathlib import Path

from PySide6.QtCore import QDir, QItemSelectionModel, QSignalBlocker, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHeaderView, QHBoxLayout, QMessageBox,
    QPlainTextEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from models.cleanup import CleanupStatus
from models.recovery import RecoveryItem, RecoveryState
from qt_ui.presentation import compact_size, count_phrase, local_number
from qt_ui.widgets import action_button, disclosure, text_label
from services.recovery_service import legacy_destination

STATE_ROLE = Qt.ItemDataRole.UserRole


class RecoveryPage(QWidget):
    restore_requested = Signal(object)
    refresh_requested = Signal()

    def __init__(self, available: bool) -> None:
        super().__init__()
        self.items: tuple[RecoveryItem, ...] = ()
        self.ready: tuple[RecoveryItem, ...] = ()
        self.restored_count = 0
        self.refresh_error = ""
        self.available = available
        self.busy = False
        self.confirming = False
        self.loaded = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(text_label(
            "Верните файлы, перемещённые при очистке. Для восстановления нужен свободный исходный путь.",
            "muted", True,
        ))
        toolbar = QHBoxLayout()
        self.count = text_label("", "muted", True)
        toolbar.addWidget(self.count, 1)
        self.refresh_button = action_button("Обновить")
        self.refresh_button.clicked.connect(self.refresh_requested)
        toolbar.addWidget(self.refresh_button)
        layout.addLayout(toolbar)
        self.availability = text_label("", "muted", True)
        layout.addWidget(self.availability)

        self.tree = QTreeWidget()
        self.tree.setAccessibleName("История очистки и восстановления")
        self.tree.setHeaderLabels(("Файл", "Состояние", "Откуда восстановить"))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("Исходный и промежуточный пути")
        self.detail.setPlaceholderText("Выберите запись, чтобы увидеть исходный путь и причину ограничения.")
        layout.addWidget(self.detail, 1)
        self.details_button = disclosure("Подробности", self.detail)
        layout.addWidget(self.details_button, 0, Qt.AlignmentFlag.AlignLeft)
        buttons = QHBoxLayout()
        self.legacy_button = action_button("Восстановить файл без записи…")
        self.legacy_button.clicked.connect(self.open_legacy)
        buttons.addWidget(self.legacy_button)
        buttons.addStretch()
        self.restore_all_button = action_button("Восстановить все")
        self.restore_all_button.clicked.connect(self.restore_all)
        buttons.addWidget(self.restore_all_button)
        self.restore_button = action_button("Восстановить выбранное", True)
        self.restore_button.clicked.connect(self.restore_selected)
        buttons.addWidget(self.restore_button)
        layout.addLayout(buttons)
        QWidget.setTabOrder(self.tree, self.details_button)
        QWidget.setTabOrder(self.details_button, self.detail)
        self.tree.currentItemChanged.connect(self.update_detail)
        self.tree.itemSelectionChanged.connect(self.update_detail)
        self.update_detail()

    def set_items(self, items: tuple[RecoveryItem, ...]) -> None:
        self.loaded = True
        self.refresh_error = ""
        if self.items != items:
            current = self.selected()
            selected = {self.items[row.data(0, STATE_ROLE)].record.id for row in self.tree.selectedItems()}
            self.items = items
            self.ready = tuple(item for item in items if item.state == RecoveryState.READY)
            self.restored_count = sum(item.record.status == CleanupStatus.RESTORED for item in items)
            rows = {}
            with QSignalBlocker(self.tree):
                self.tree.clear()
                for index, item in enumerate(items):
                    record = item.record
                    label = (
                        str(item.state) if item.state != RecoveryState.COMPLETED
                        else str(record.status or item.state)
                    )
                    availability = ""
                    if item.state == RecoveryState.READY:
                        availability = "Корзина" if item.from_trash else "Папка восстановления"
                    row = QTreeWidgetItem((record.target.path.name, label, availability))
                    if item.detail:
                        row.setToolTip(1, item.detail)
                    row.setData(0, STATE_ROLE, index)
                    self.tree.addTopLevelItem(row)
                    rows[record.id] = row
                    row.setSelected(record.id in selected)
                if current is not None and (row := rows.get(current.record.id)) is not None:
                    self.tree.setCurrentItem(row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
                elif items:
                    preferred = self.ready[0] if self.ready else items[0]
                    self.tree.setCurrentItem(rows[preferred.record.id])
        self.update_detail()

    def set_refresh_error(self, reason: str) -> None:
        self.refresh_error = reason
        self.update_detail()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.update_detail()

    def selected(self) -> RecoveryItem | None:
        row = self.tree.currentItem()
        return self.items[row.data(0, STATE_ROLE)] if row is not None else None

    def selected_ready(self) -> tuple[RecoveryItem, ...]:
        if self.refresh_error:
            return ()
        selected = (self.items[row.data(0, STATE_ROLE)] for row in self.tree.selectedItems())
        return tuple(item for item in selected if item.state == RecoveryState.READY)

    @Slot()
    def update_detail(self) -> None:
        item = self.selected()
        selected = self.selected_ready()
        enabled = self.available and not self.busy and not self.confirming
        self.refresh_button.setEnabled(enabled)
        self.legacy_button.setEnabled(enabled)
        self.restore_button.setEnabled(enabled and bool(selected))
        ready = self.ready if not self.refresh_error else ()
        self.restore_all_button.setEnabled(enabled and bool(ready))
        self.count.setText(
            f"Доступно {local_number(len(ready))} · "
            f"Выбрано {local_number(len(selected))} · "
            f"Восстановлено {local_number(self.restored_count)}"
            if self.loaded else ""
        )
        if not self.available:
            reason = "Журнал восстановления недоступен."
        elif self.refresh_error:
            reason = f"Не удалось прочитать журнал. {self.refresh_error}"
        elif not self.loaded:
            reason = "Читаем журнал…" if self.busy else "Журнал ещё не загружен."
        elif ready:
            reason = ""
        elif not self.items:
            reason = "Здесь появятся операции после первого переноса файлов в корзину."
        else:
            reason = "Доступных файлов нет. Выберите строку и откройте подробности."
        self.availability.setText(reason)
        self.availability.setVisible(bool(reason))
        self.restore_all_button.setToolTip(reason)
        if item is None:
            self.detail.clear()
            return
        record = item.record
        lines = [
            f"Исходный путь  {str(record.target.path)!r}",
            f"Папка восстановления  {str(item.stage_path)!r}",
            f"Запись  {record.created}",
            f"Размер  {compact_size(record.target.size)}",
            f"Состояние  {item.state}",
        ]
        if record.keeper is not None:
            lines.append(f"Сохраняемый файл  {str(record.keeper)!r}")
        if record.trash_path is not None:
            lines.append(f"Путь, возвращённый корзиной  {str(record.trash_path)!r}")
        lines.extend(filter(None, (item.detail, record.detail)))
        self.detail.setPlainText("\n".join(lines))

    @Slot()
    def restore_selected(self) -> None:
        self.request_restore(self.selected_ready())

    @Slot()
    def restore_all(self) -> None:
        if not self.refresh_error:
            self.request_restore(self.ready, confirm=True)

    def request_restore(self, items: tuple[RecoveryItem, ...], *, confirm: bool = False) -> None:
        if not items or self.busy or self.confirming or self.refresh_error:
            return
        if confirm or len(items) > 1:
            prompt = QMessageBox(self)
            prompt.setOption(QMessageBox.Option.DontUseNativeDialog)
            prompt.setWindowTitle("Подтверждение восстановления")
            prompt.setTextFormat(Qt.TextFormat.PlainText)
            prompt.setText(
                f"Восстановить {count_phrase(len(items), 'файл', 'файла', 'файлов')} на исходные пути? "
                "Файлы с занятым исходным путём будут пропущены."
            )
            prompt.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
            prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
            self.confirming = True
            try:
                if prompt.exec() != QMessageBox.StandardButton.Ok:
                    return
            finally:
                prompt.deleteLater()
                self.confirming = False
        self.restore_requested.emit(tuple(item.record.id for item in items))

    @Slot()
    def open_legacy(self) -> None:
        if not self.legacy_button.isEnabled():
            return
        self.confirming = True
        try:
            path = self.choose_legacy()
        finally:
            self.confirming = False
        if path is not None:
            self.restore_requested.emit(path)

    def choose_legacy(self) -> Path | None:
        chooser = QFileDialog(self, "Выберите файл из папки восстановления")
        chooser.setOption(QFileDialog.Option.DontUseNativeDialog)
        chooser.setFileMode(QFileDialog.FileMode.ExistingFile)
        chooser.setFilter(QDir.Filter.AllDirs | QDir.Filter.Files | QDir.Filter.Hidden | QDir.Filter.NoDotAndDotDot)
        try:
            files = chooser.selectedFiles() if chooser.exec() else []
        finally:
            chooser.deleteLater()
        if not files:
            return None
        path = Path(files[0])
        prompt = QMessageBox(self)
        try:
            prompt.setTextFormat(Qt.TextFormat.PlainText)
            try:
                _, target = legacy_destination(path)
            except OSError as failure:
                prompt.setIcon(QMessageBox.Icon.Warning)
                prompt.setText(str(failure))
                prompt.exec()
                return None
            prompt.setWindowTitle("Подтверждение восстановления")
            prompt.setText(f"Из папки восстановления\n{str(path)!r}\n\nНа исходный путь\n{str(target)!r}")
            prompt.setInformativeText("Исходный путь определён по имени файла и родительской папке.")
            prompt.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
            prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
            return path if prompt.exec() == QMessageBox.StandardButton.Ok else None
        finally:
            prompt.deleteLater()
