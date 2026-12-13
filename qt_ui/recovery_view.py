from pathlib import Path

from PySide6.QtCore import QDir, QItemSelectionModel, QSignalBlocker, Qt, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHeaderView, QMessageBox, QPlainTextEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from models.cleanup import CleanupStatus
from models.recovery import RecoveryItem, RecoveryState
from qt_ui.presentation import compact_size, count_phrase, local_number
from qt_ui.widgets import action_button, text_label
from services.recovery_service import legacy_destination

STATE_ROLE = Qt.ItemDataRole.UserRole


class RecoveryDialog(QDialog):
    def __init__(self, items: tuple[RecoveryItem, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.items: tuple[RecoveryItem, ...] = ()
        self.ready: tuple[RecoveryItem, ...] = ()
        self.restored_count = 0
        self.refresh_error = ""
        self.request: tuple[str, ...] | Path | None = None
        self.setWindowTitle("Журнал и восстановление")
        self.resize(960, 560)
        layout = QVBoxLayout(self)
        layout.addWidget(text_label(
            "Выберите одну или несколько записей из корзины или папок восстановления. "
            "Приложение вернёт проверенный файл только на свободный исходный путь.",
            wrap=True,
        ))
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Операции очистки и восстановления")
        self.tree.setHeaderLabels(("Файл", "Состояние", "Логический размер", "Восстановление"))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setRootIsDecorated(False)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tree, 2)
        self.count = text_label("", "muted", True)
        layout.addWidget(self.count)
        self.availability = text_label("", "muted", True)
        layout.addWidget(self.availability)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("Исходный и промежуточный пути")
        self.detail.setPlaceholderText("Здесь появятся сведения о выбранной операции.")
        layout.addWidget(self.detail, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.restore_button = action_button("Восстановить на исходный путь")
        self.restore_button.setAutoDefault(False)
        self.restore_button.setEnabled(False)
        self.restore_button.clicked.connect(self.restore_selected)
        buttons.addButton(self.restore_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.restore_all_button = action_button("Восстановить все доступные")
        self.restore_all_button.setAutoDefault(False)
        self.restore_all_button.clicked.connect(self.restore_all)
        buttons.addButton(self.restore_all_button, QDialogButtonBox.ButtonRole.ActionRole)
        legacy = action_button("Выбрать файл без записи…")
        legacy.setAutoDefault(False)
        legacy.clicked.connect(self.open_legacy)
        buttons.addButton(legacy, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.tree.currentItemChanged.connect(self.update_detail)
        self.tree.itemSelectionChanged.connect(self.update_detail)
        self.set_items(items)

    def set_items(self, items: tuple[RecoveryItem, ...]) -> None:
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
                    label = str(record.status) if record.status is not None else str(item.state)
                    availability = ""
                    if item.state == RecoveryState.READY:
                        availability = "Из корзины" if item.from_trash else "Из папки восстановления"
                    elif item.state in (RecoveryState.OCCUPIED, RecoveryState.SHADOWED):
                        availability = str(item.state)
                    elif item.detail:
                        availability = "Недоступно · см. причину"
                    row = QTreeWidgetItem((
                        repr(record.target.path.name), label, compact_size(record.target.size), availability,
                    ))
                    if item.detail:
                        row.setToolTip(3, item.detail)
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
        self.restore_button.setEnabled(bool(selected))
        self.restore_button.setText(
            "Восстановить выбранные" if len(selected) > 1 else "Восстановить на исходный путь"
        )
        ready = self.ready if not self.refresh_error else ()
        self.restore_all_button.setEnabled(bool(ready))
        self.count.setText(
            f"Доступно  {local_number(len(ready))} · "
            f"Выбрано для восстановления  {local_number(len(selected))} · "
            f"Восстановлено  {local_number(self.restored_count)}"
        )
        if self.refresh_error:
            reason = self.refresh_error
        elif ready:
            reason = ""
        elif not self.items:
            reason = "Журнал пока пуст."
        elif any(item.detail for item in self.items):
            reason = "Доступных файлов нет. Выберите строку, чтобы увидеть причину."
        else:
            reason = "В журнале нет операций, из которых можно вернуть файл."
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
        if not items:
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
            if prompt.exec() != QMessageBox.StandardButton.Ok:
                return
        self.request = tuple(item.record.id for item in items)
        self.accept()

    @Slot()
    def open_legacy(self) -> None:
        chooser = QFileDialog(self, "Выберите файл из папки восстановления")
        chooser.setOption(QFileDialog.Option.DontUseNativeDialog)
        chooser.setFileMode(QFileDialog.FileMode.ExistingFile)
        chooser.setFilter(QDir.Filter.AllDirs | QDir.Filter.Files | QDir.Filter.Hidden | QDir.Filter.NoDotAndDotDot)
        files = chooser.selectedFiles() if chooser.exec() else []
        chooser.deleteLater()
        if not files:
            return
        path = Path(files[0])
        prompt = QMessageBox(self)
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        try:
            _, target = legacy_destination(path)
        except OSError as failure:
            prompt.setIcon(QMessageBox.Icon.Warning)
            prompt.setText(str(failure))
            prompt.exec()
            return
        prompt.setWindowTitle("Подтверждение восстановления")
        prompt.setText(f"Из папки восстановления\n{str(path)!r}\n\nНа исходный путь\n{str(target)!r}")
        prompt.setInformativeText("Исходный путь определён по имени файла и родительской папке.")
        prompt.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if prompt.exec() == QMessageBox.StandardButton.Ok:
            self.request = path
            self.accept()
