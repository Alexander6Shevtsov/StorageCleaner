import threading
import tkinter
from pathlib import Path
from queue import Empty, Queue
from tkinter import filedialog, messagebox, ttk

from app_resources import app_icon_path
from app_version import __version__
from models.scan_result import ScanProgress, ScanResult
from ui.scan_worker import (
    ExportCompleted,
    ScanCompleted,
    ScanStopped,
    TaskFailed,
    WorkerEvent,
    run_export,
    run_scan,
)


class StorageCleanerApp:
    def __init__(self, window: tkinter.Tk) -> None:
        self.window = window
        self.roots: list[Path] = []
        self.events: Queue[WorkerEvent] = Queue()
        self.updates: Queue[ScanProgress] = Queue(maxsize=1)
        self.cancel = threading.Event()
        self.report: ScanResult | None = None
        self.worker: threading.Thread | None = None
        self.running = False
        self.exporting = False
        self.closed = False
        self.poll_identifier: str | None = None
        self.render_identifier: str | None = None
        window.title(f"StorageCleaner {__version__}")
        icon_path = app_icon_path()
        if icon_path is not None:
            try:
                image = tkinter.PhotoImage(master=window, file=str(icon_path))
                window.iconphoto(True, image)
            except tkinter.TclError:
                pass
        window.geometry("900x650")
        window.minsize(680, 480)
        frame = ttk.Frame(window, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame, text="StorageCleaner", font=("TkDefaultFont", 22, "bold")
        ).pack(anchor="w")
        ttk.Label(
            frame, text="Сканирование только для чтения • SHA-256 • ZIP • Очистка недоступна"
        ).pack(anchor="w", pady=(0, 15))
        self.folder_list = tkinter.Listbox(
            frame, height=4, selectmode="extended"
        )
        self.folder_list.pack(fill="x")
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=8)
        self.add_button = ttk.Button(
            controls, text="Добавить папку", command=self.add_folder
        )
        self.add_button.pack(side="left")
        self.remove_button = ttk.Button(
            controls, text="Убрать из списка", command=self.remove_folder
        )
        self.remove_button.pack(side="left", padx=6)
        self.scan_button = ttk.Button(
            controls, text="Начать проверку", command=self.start_scan
        )
        self.scan_button.pack(side="left", padx=6)
        self.cancel_button = ttk.Button(
            controls, text="Отмена", command=self.cancel_scan, state="disabled"
        )
        self.cancel_button.pack(side="left")
        self.export_button = ttk.Button(
            controls,
            text="Сохранить отчёт",
            command=self.export_report,
            state="disabled",
        )
        self.export_button.pack(side="right")
        self.progress = ttk.Progressbar(frame, mode="determinate")
        self.progress.pack(fill="x", pady=(4, 6))
        self.status = tkinter.StringVar(value="Добавьте папку для проверки.")
        ttk.Label(frame, textvariable=self.status, wraplength=800).pack(
            anchor="w", pady=(0, 8)
        )
        output_frame = ttk.Frame(frame)
        output_frame.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(output_frame)
        scrollbar.pack(side="right", fill="y")
        self.output = tkinter.Text(
            output_frame,
            wrap="word",
            yscrollcommand=scrollbar.set,
            state="disabled",
        )
        self.output.pack(fill="both", expand=True)
        scrollbar.config(command=self.output.yview)
        self.poll_identifier = window.after(100, self.poll_events)
        window.protocol("WM_DELETE_WINDOW", self.close_window)
        self.folder_list.bind("<<ListboxSelect>>", self.refresh_controls)
        self.refresh_controls()

    def add_folder(self) -> None:
        selected = filedialog.askdirectory(title="Выберите папку")
        if selected:
            folder = Path(selected)
            if folder not in self.roots:
                self.roots.append(folder)
                self.folder_list.insert("end", str(folder))
                self.invalidate_report()

    def remove_folder(self) -> None:
        selected = self.folder_list.curselection()
        if not selected:
            return
        for index in reversed(selected):
            self.roots.pop(index)
            self.folder_list.delete(index)
        self.invalidate_report()
        self.refresh_controls()

    def invalidate_report(self) -> None:
        self.report = None
        self.export_button.config(state="disabled")
        self.show_output("")
        self.status.set("Нажмите «Начать проверку».")

    def show_output(self, content: str) -> None:
        if self.render_identifier is not None:
            self.window.after_cancel(self.render_identifier)
            self.render_identifier = None
        self.output.config(state="normal")
        self.output.delete("1.0", "end")
        self.output.config(state="disabled")

        def append_fragment(offset: int = 0) -> None:
            if self.closed:
                return
            self.render_identifier = None
            self.output.config(state="normal")
            self.output.insert("end", content[offset:offset + 32_768])
            self.output.config(state="disabled")
            following = offset + 32_768
            if following < len(content):
                self.render_identifier = self.window.after(
                    1, append_fragment, following
                )

        if content:
            append_fragment()

    def refresh_controls(self, event: tkinter.Event | None = None) -> None:
        busy = self.running or self.exporting
        for button in (self.add_button, self.scan_button):
            button.config(state="disabled" if busy else "normal")
        can_remove = not busy and bool(self.folder_list.curselection())
        self.remove_button.config(state="normal" if can_remove else "disabled")
        self.cancel_button.config(
            state="normal" if self.running and not self.cancel.is_set() else "disabled"
        )
        can_export = not busy and self.report is not None
        self.export_button.config(state="normal" if can_export else "disabled")

    def cancel_scan(self) -> None:
        self.cancel.set()
        self.status.set("Отмена проверки…")
        self.cancel_button.config(state="disabled")

    def start_scan(self) -> None:
        if self.running or self.exporting:
            return
        if not self.roots:
            messagebox.showinfo("StorageCleaner", "Сначала добавьте папку.")
            return
        self.report = None
        self.cancel = threading.Event()
        try:
            self.updates.get_nowait()
        except Empty:
            pass
        self.show_output("")
        self.progress["value"] = 0
        self.status.set("Составление списка файлов…")
        self.running = True
        self.refresh_controls()
        worker = threading.Thread(
            target=run_scan,
            args=(tuple(self.roots), self.cancel, self.events, self.updates),
            daemon=True,
        )
        self.worker = worker
        try:
            worker.start()
        except RuntimeError as failure:
            self.handle_event(TaskFailed(str(failure)))

    def poll_events(self) -> None:
        if self.closed:
            return
        self.poll_identifier = None
        try:
            update = self.updates.get_nowait()
        except Empty:
            pass
        else:
            if self.running and not self.cancel.is_set():
                self.progress["maximum"] = max(update.total, 1)
                self.progress["value"] = update.current - 1
                self.status.set(
                    f"Проверка {update.current}/{update.total}: {update.file}"
                )
        for _ in range(20):
            try:
                event = self.events.get_nowait()
            except Empty:
                break
            self.handle_event(event)
            if self.closed:
                return
        if not self.closed:
            self.poll_identifier = self.window.after(100, self.poll_events)

    def handle_event(self, event: WorkerEvent) -> None:
        if isinstance(event, ScanCompleted):
            self.running = False
            if self.cancel.is_set():
                self.report = None
                self.status.set(
                    "Проверка отменена. Неполный отчёт не сохранён."
                )
            else:
                self.report = event.report
                self.progress["value"] = self.progress["maximum"]
                self.show_output(event.preview)
                self.status.set(
                    f"Готово: {event.report.file_count} файлов, "
                    f"{len(event.report.exact_duplicates)} групп точных "
                    f"дубликатов, {len(event.report.issues)} ошибок/пропусков."
                )
        elif isinstance(event, ScanStopped):
            self.running = False
            self.report = None
            self.status.set("Проверка отменена. Неполный отчёт не сохранён.")
        elif isinstance(event, ExportCompleted):
            self.exporting = False
            self.status.set(f"Отчёт сохранён: {event.path.name}")
            messagebox.showinfo(
                "StorageCleaner", "Отчёт сохранён. Исходные файлы не изменены."
            )
        elif isinstance(event, TaskFailed):
            self.running = False
            self.exporting = False
            self.status.set("Операция не завершена.")
            if event.file_exists:
                messagebox.showwarning("StorageCleaner", event.error)
            else:
                messagebox.showerror("StorageCleaner", event.error)
        if not self.closed:
            self.refresh_controls()

    def export_report(self) -> None:
        if self.report is None or self.running or self.exporting:
            return
        selected = filedialog.asksaveasfilename(
            title="Сохранить локальный отчёт",
            initialfile="StorageCleaner_Report.md",
            defaultextension=".md",
            filetypes=[("Markdown", "*.md"), ("JSON", "*.json")],
        )
        if not selected:
            return
        self.exporting = True
        self.refresh_controls()
        self.status.set("Сохранение отчёта…")
        worker = threading.Thread(
            target=run_export,
            args=(self.report, Path(selected), self.events),
            daemon=False,
        )
        self.worker = worker
        try:
            worker.start()
        except RuntimeError as failure:
            self.handle_event(TaskFailed(str(failure)))

    def close_window(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.cancel.set()
        for identifier in (self.poll_identifier, self.render_identifier):
            if identifier is not None:
                self.window.after_cancel(identifier)
        self.window.destroy()
