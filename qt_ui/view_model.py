import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from time import perf_counter

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from core.errors import check_cancel
from core.hashing import validate_file
from core.macos_trash import move_reference_to_trash
from core.scanner import scan_folders
from models.cleanup import CleanupPlan, CleanupStatus
from models.recovery import CleanupPhase, RecoveryState
from models.scan_result import FileRecord, ScanMode, ScanProgress
from qt_ui.presentation import PreparedReport, prepare_report
from qt_ui.system_trash import move_to_system_trash, supports_trash
from qt_ui.tasks import CleanupOutcome, RecoveryOutcome, ProgressSink, TaskOperation, TaskProgress, TaskThread
from services.cleanup_journal import CleanupJournal, JournalError
from services.cleanup_service import run_cleanup
from services.recovery_service import inspect_operations, register_legacy, restore_operation
from services.report_service import export_report
from services.trash_service import TrashMover


class CleanerViewModel(QObject):
    roots_changed = Signal()
    busy_changed = Signal(bool)
    report_ready = Signal(object)
    report_invalid = Signal()
    cleanup_ready = Signal(object)
    recovery_ready = Signal(object)
    recovery_unavailable = Signal(str)
    progress_changed = Signal(object)
    elapsed_changed = Signal(float)
    notice = Signal(str, bool)
    close_ready = Signal()

    def __init__(self, parent: QObject | None = None, journal: CleanupJournal | None = None) -> None:
        super().__init__(parent)
        self.roots: tuple[Path, ...] = ()
        self.scan_mode = ScanMode.FAST
        self.analyze_zip = False
        self.journal = journal
        self.snapshot: PreparedReport | None = None
        self.cleanup_current = False
        self.worker: TaskThread | None = None
        self.task_kind = ""
        self.quiet_task = False
        self.closing = False
        self.started_at = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(75)
        self.timer.timeout.connect(self.poll_progress)

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def add_roots(self, paths: tuple[Path, ...]) -> None:
        if self.busy or self.closing:
            return
        roots = list(self.roots)
        for path in paths:
            absolute = Path(os.path.abspath(path))
            if absolute not in roots:
                roots.append(absolute)
        self.update_roots(tuple(roots))

    def remove_roots(self, positions: tuple[int, ...]) -> None:
        if self.busy or self.closing:
            return
        self.update_roots(tuple(
            path for position, path in enumerate(self.roots)
            if position not in positions
        ))

    def update_roots(self, roots: tuple[Path, ...]) -> None:
        if roots != self.roots and self.cleanup_current:
            self.cleanup_current = False
            self.report_invalid.emit()
        self.roots = roots
        self.roots_changed.emit()

    @Slot()
    def start_scan(self) -> None:
        if self.busy or self.closing:
            return
        if not self.roots:
            self.notice.emit("Добавьте хотя бы одну папку для сканирования.", True)
            return
        roots = self.roots
        mode = self.scan_mode
        analyze_zip = self.analyze_zip

        def operation(cancel: Event, publish: ProgressSink) -> PreparedReport:
            publish(TaskProgress("Сбор списка файлов"))

            def notify(update: ScanProgress) -> None:
                stage = "Выборочное чтение крупных файлов" if update.sampling else "Проверка файлов"
                publish(TaskProgress(
                    stage,
                    max(update.current - 1, 0), update.total, update.file,
                ))

            report = scan_folders(roots, cancel, notify, mode=mode, analyze_zip=analyze_zip)
            publish(TaskProgress("Подготовка таблиц и отчёта"))
            prepared = prepare_report(report, cancel)
            check_cancel(cancel)
            return prepared

        self.begin_task(operation, "scan")

    def start_export(self, destination: Path) -> None:
        snapshot = self.snapshot
        if self.busy or self.closing or snapshot is None:
            return
        report = snapshot.report

        def operation(cancel: Event, publish: ProgressSink) -> Path:
            check_cancel(cancel)
            publish(TaskProgress("Формирование и сохранение отчёта"))
            export_report(report, destination)
            return destination

        self.begin_task(operation, "export")

    def start_cleanup(self, plan: CleanupPlan) -> None:
        snapshot = self.snapshot
        if self.busy or self.closing or snapshot is None or not supports_trash():
            return
        if not self.cleanup_current:
            self.notice.emit("Для очистки запустите новое сканирование выбранных папок.", True)
            return
        report = snapshot.report

        def operation(cancel: Event, publish: ProgressSink) -> CleanupOutcome:
            def notify(update: ScanProgress) -> None:
                publish(TaskProgress(
                    "Проверка файлов перед переносом",
                    update.current - 1, update.total, update.file,
                ))

            recovery = None
            if self.journal is None:
                result = run_cleanup(report, plan, TrashMover(move_to_system_trash), cancel, notify)
            else:
                with self.journal.open() as session:
                    result = run_cleanup(
                        report, plan, TrashMover(move_to_system_trash, move_reference_to_trash),
                        cancel, notify, journal=session,
                    )
                    recovery = inspect_operations(session, Event())
            publish(TaskProgress("Обновление результатов сканирования", cancellable=False))
            refresh = Event()
            try:
                result_report = scan_folders(
                    report.scan_roots, refresh, mode=report.mode, analyze_zip=report.zip_analyzed,
                )
                prepared = prepare_report(result_report, refresh)
            except Exception as failure:
                return CleanupOutcome(result, None, str(failure), recovery)
            return CleanupOutcome(result, prepared, recovery=recovery)

        self.begin_task(operation, "cleanup")

    def start_recovery(
        self, request: tuple[str, ...] | str | Path | None = None, *, quiet: bool = False,
    ) -> None:
        journal = self.journal
        if journal is None or self.busy or self.closing:
            return
        previous = self.snapshot
        mode = previous.report.mode if previous is not None else self.scan_mode
        analyze_zip = previous.report.zip_analyzed if previous is not None else self.analyze_zip

        def operation(cancel: Event, publish: ProgressSink) -> RecoveryOutcome:
            restored: list[Path] = []
            restored_roots: list[Path] = []
            errors: list[str] = []
            with journal.open() as session:
                ids = request if isinstance(request, tuple) else (request,) if isinstance(request, str) else ()
                if isinstance(request, Path):
                    try:
                        ids = (register_legacy(session, request, cancel),)
                    except (OSError, ValueError) as failure:
                        errors.append(str(failure))
                ids = tuple(dict.fromkeys(ids))
                availability = {item.record.id: item for item in inspect_operations(session, cancel)} if ids else {}
                for position, id in enumerate(ids, 1):
                    current = availability.get(id)
                    if current is None:
                        errors.append("Выбранная запись отсутствует в журнале.")
                        continue
                    record = current.record
                    target = record.target
                    if current.state != RecoveryState.READY:
                        errors.append(f"{target.path.name!r} — {current.detail or current.state}")
                        continue
                    publish(TaskProgress(
                        "Восстановление файлов", position - 1, len(ids), target.file,
                        cancellable=False,
                    ))
                    try:
                        restored.append(restore_operation(session, id, cancel))
                    except JournalError as failure:
                        errors.append(f"{target.path.name!r} — {failure}")
                        break
                    except (OSError, ValueError) as failure:
                        if isinstance(failure, FileNotFoundError):
                            reason = "Исходная папка, том или файл для восстановления недоступны."
                        else:
                            reason = str(failure)
                        errors.append(f"{target.path.name!r} — {reason}")
                        try:
                            failed = session.get(id)
                            session.operation(id).mark(failed.phase, detail=f"Ошибка восстановления. {reason}")
                        except JournalError as journal_failure:
                            errors.append(str(journal_failure))
                            break
                    else:
                        restored_roots.append(target.cleanup.root if target.cleanup else target.path.parent)
                items = inspect_operations(session, cancel)
            if not restored:
                return RecoveryOutcome(items, errors=tuple(errors))
            publish(TaskProgress("Обновление результатов сканирования", cancellable=False))
            scan_roots = previous.report.scan_roots if previous is not None else ()
            roots = tuple(dict.fromkeys((*scan_roots, *restored_roots)))
            try:
                refreshed = prepare_report(
                    scan_folders(roots, cancel, mode=mode, analyze_zip=analyze_zip), cancel,
                )
            except Exception as failure:
                return RecoveryOutcome(items, tuple(restored), tuple(errors), refresh_error=str(failure))
            return RecoveryOutcome(items, tuple(restored), tuple(errors), snapshot=refreshed)

        self.begin_task(operation, "recovery", quiet=quiet)

    def reveal_file(self, record: FileRecord) -> None:
        if sys.platform != "darwin" or not record.path.is_absolute():
            self.notice.emit("Для этого пути показ в Finder недоступен.", True)
            return

        def operation(cancel: Event, publish: ProgressSink) -> Path:
            check_cancel(cancel)
            publish(TaskProgress("Проверка расположения файла"))
            try:
                validate_file(record.path, record.fingerprint)
            except (OSError, ValueError) as failure:
                raise OSError(
                    "Файл перемещён, изменился или больше недоступен."
                ) from failure
            subprocess.run(
                ["/usr/bin/open", "-R", str(record.path)],
                check=True, timeout=10, capture_output=True,
            )
            return record.path

        self.begin_task(operation, "reveal")

    def begin_task(self, operation: TaskOperation, kind: str, *, quiet: bool = False) -> None:
        if self.busy or self.closing:
            return
        worker = TaskThread(operation, self)
        self.worker = worker
        self.task_kind = kind
        self.quiet_task = quiet
        self.started_at = perf_counter()
        worker.finished.connect(self.finish_task)
        self.busy_changed.emit(True)
        notices = {
            "scan": "Сканирование выполняется только для чтения.",
            "export": "Сохраняем новый файл отчёта…",
            "reveal": "Проверяем расположение файла…",
            "cleanup": "Выполняется подтверждённый перенос дубликатов в корзину.",
            "recovery": "Проверка журнала восстановления…",
        }
        if not quiet:
            self.notice.emit(notices[kind], False)
        self.progress_changed.emit(TaskProgress(
            {
                "scan": "Сбор списка файлов", "cleanup": "Подготовка переноса в корзину",
                "export": "Экспорт отчёта", "reveal": "Проверка расположения файла",
                "recovery": "Проверка журнала восстановления",
            }[kind]
        ))
        self.timer.start()
        worker.start()

    @Slot()
    def poll_progress(self) -> None:
        worker = self.worker
        if worker is not None:
            update = worker.take_progress()
            if update is not None:
                self.progress_changed.emit(update)
            self.elapsed_changed.emit(perf_counter() - self.started_at)

    @Slot()
    def cancel_scan(self) -> None:
        worker = self.worker
        if worker is not None and self.task_kind == "scan":
            worker.cancel.set()
            self.notice.emit("Запрошена отмена. Ожидаем завершения чтения…", False)

    @Slot()
    def cancel_cleanup(self) -> None:
        worker = self.worker
        if worker is not None and self.task_kind == "cleanup":
            worker.cancel.set()
            self.notice.emit("Оставшиеся переносы отменяются…", False)

    def request_close(self) -> bool:
        self.closing = True
        if not self.busy:
            return True
        self.cancel_scan()
        self.cancel_cleanup()
        if self.task_kind == "export":
            self.notice.emit("Окно закроется после завершения экспорта…", False)
        return False

    @Slot()
    def finish_task(self) -> None:
        worker = self.worker
        if worker is None:
            return
        self.poll_progress()
        self.timer.stop()
        outcome = worker.outcome
        cancelled = outcome.cancelled or (
            self.task_kind == "scan" and worker.cancel.is_set()
        )
        self.worker = None
        kind = self.task_kind
        quiet = self.quiet_task
        self.task_kind = ""
        worker.deleteLater()
        if self.closing:
            self.busy_changed.emit(False)
            self.close_ready.emit()
            return
        if cancelled:
            suffix = (
                " Показан предыдущий завершённый результат."
                if self.snapshot is not None else " Неполный отчёт не сохранён."
            )
            self.notice.emit("Сканирование отменено." + suffix, False)
        elif outcome.error:
            if kind == "cleanup":
                self.snapshot = None
                self.cleanup_current = False
                self.report_invalid.emit()
            elif kind == "recovery":
                self.recovery_unavailable.emit(outcome.error)
            self.notice.emit(outcome.error, True)
        elif isinstance(outcome.value, PreparedReport):
            self.snapshot = outcome.value
            self.cleanup_current = True
            self.report_ready.emit(outcome.value)
            self.notice.emit("Сканирование завершено. Результаты готовы.", False)
        elif isinstance(outcome.value, CleanupOutcome):
            cleanup = outcome.value
            self.snapshot = cleanup.snapshot
            if cleanup.snapshot is None:
                self.cleanup_current = False
                self.report_invalid.emit()
            else:
                self.report_ready.emit(cleanup.snapshot)
            self.cleanup_ready.emit(cleanup.result)
            if cleanup.recovery is not None:
                self.recovery_ready.emit(cleanup.recovery)
            entries = cleanup.result.entries
            moved = sum(entry.status == CleanupStatus.MOVED for entry in entries)
            failed = sum(entry.status == CleanupStatus.FAILED for entry in entries)
            skipped = len(entries) - moved - failed
            message = f"В корзину  {moved} · Пропущено  {skipped} · Ошибок  {failed}. См. журнал очистки."
            if cleanup.refresh_error:
                message += f" Не удалось обновить результаты. {cleanup.refresh_error}"
            self.notice.emit(message, bool(
                failed or cleanup.refresh_error
                or any(entry.status == CleanupStatus.MOVED and entry.detail for entry in entries)
            ))
        elif isinstance(outcome.value, RecoveryOutcome):
            recovery = outcome.value
            self.recovery_ready.emit(recovery.items)
            if recovery.restored:
                if self.snapshot is None or recovery.snapshot is None or not set(
                    recovery.snapshot.report.scan_roots
                ).issubset(self.snapshot.report.scan_roots):
                    self.cleanup_current = False
                self.snapshot = recovery.snapshot
                if recovery.snapshot is None:
                    self.report_invalid.emit()
                else:
                    self.report_ready.emit(recovery.snapshot)
                message = f"Восстановлено файлов: {len(recovery.restored)}."
                if recovery.errors:
                    message += f" Ошибок: {len(recovery.errors)}. {recovery.errors[0]}"
                if recovery.refresh_error:
                    message += f" Не удалось обновить результаты. {recovery.refresh_error}"
                self.notice.emit(message, bool(recovery.errors or recovery.refresh_error))
            elif recovery.errors:
                self.notice.emit(recovery.errors[0], True)
            elif pending := sum(
                item.record.phase != CleanupPhase.FINISHED for item in recovery.items
            ):
                self.notice.emit(
                    f"В журнале есть незавершённые операции: {pending}. "
                    "Откройте «Журнал и восстановление» в разделе «Дубликаты».", True,
                )
            elif not quiet:
                self.notice.emit("", False)
        elif isinstance(outcome.value, Path):
            message = (
                "Файл показан в Finder." if kind == "reveal"
                else f"Отчёт сохранён: {outcome.value}"
            )
            self.notice.emit(message, False)
        self.busy_changed.emit(False)
