import hashlib
import json
import os
import queue
import stat
import threading
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import tkinter as tkinter
from tkinter import filedialog, messagebox, ttk

CHUNK_SIZE = 1024 * 1024
ZIP_MAX_BYTES = 8 * 1024 ** 3
ZIP_MAX_ENTRIES = 50_000


class ScanCancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel.is_set():
        raise ScanCancelled()


def stream_hash(stream, cancel):
    digest = hashlib.sha256()
    count = 0
    while True:
        check_cancel(cancel)
        chunk = stream.read(CHUNK_SIZE)
        if not chunk:
            return digest.hexdigest(), count
        digest.update(chunk)
        count += len(chunk)


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def hash_file(path, cancel):
    before = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Не обычный файл')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if fingerprint(os.fstat(stream.fileno())) != fingerprint(before):
            raise ValueError('Файл изменился до чтения')
        digest, count = stream_hash(stream, cancel)
        if fingerprint(os.fstat(stream.fileno())) != fingerprint(before):
            raise ValueError('Файл изменился при чтении')
    if count != before.st_size or fingerprint(path.stat(follow_symlinks=False)) != fingerprint(before):
        raise ValueError('Файл изменился при чтении')
    return digest, before


def zip_manifest(path, expected, cancel):
    entries = []
    metadata = []
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if fingerprint(os.fstat(stream.fileno())) != fingerprint(expected):
            raise ValueError('ZIP изменился после вычисления SHA-256')
        with zipfile.ZipFile(stream) as archive:
            members = archive.infolist()
            if len(members) > ZIP_MAX_ENTRIES or sum(member.file_size for member in members) > ZIP_MAX_BYTES:
                raise ValueError('Превышен безопасный лимит распаковки в потоке')
            for member in members:
                check_cancel(cancel)
                if member.flag_bits & 1:
                    raise ValueError('Зашифрованный ZIP')
                with archive.open(member) as content:
                    digest, count = stream_hash(content, cancel)
                if count != member.file_size:
                    raise ValueError('Размер записи ZIP не совпадает')
                mode = (member.external_attr >> 16) & 0xFFFF
                kind = 'directory' if member.is_dir() else 'symlink' if stat.S_ISLNK(mode) else 'file'
                entries.append((member.filename, kind, count, digest))
                metadata.append((member.filename, member.date_time, member.external_attr, member.internal_attr, member.create_system, member.create_version, member.extract_version, member.flag_bits, member.compress_type, member.extra.hex(), member.comment.hex()))
            archive_comment = archive.comment.hex()
        if fingerprint(os.fstat(stream.fileno())) != fingerprint(expected):
            raise ValueError('ZIP изменился при чтении')
    if fingerprint(path.stat(follow_symlinks=False)) != fingerprint(expected):
        raise ValueError('ZIP изменился при чтении')
    entries.sort()
    content_hash = hashlib.sha256(json.dumps(entries, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
    metadata_hash = hashlib.sha256(json.dumps([metadata, archive_comment], ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
    return {'content_sha256': content_hash, 'metadata_sha256': metadata_hash, 'entries': entries}


def scan_folders(roots, cancel, notify=lambda *args: None):
    records, issues, candidates = [], [], []
    seen_paths = set()
    root_labels = []
    for index, root in enumerate(roots, 1):
        check_cancel(cancel)
        root = Path(root).resolve()
        label = f'Folder {index}: {root.name or root.anchor}'
        root_labels.append(label)
        def walk_error(error):
            issues.append({'file': label, 'error': str(error)})
        for directory, folders, filenames in os.walk(root, followlinks=False, onerror=walk_error):
            check_cancel(cancel)
            folders[:] = sorted(folder for folder in folders if not (Path(directory) / folder).is_symlink())
            for filename in sorted(filenames):
                check_cancel(cancel)
                path = Path(directory) / filename
                display = f'{label}/{path.relative_to(root).as_posix()}'
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                try:
                    info = path.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        candidates.append((path, display))
                    else:
                        issues.append({'file': display, 'error': 'Пропущена ссылка или специальный файл'})
                except OSError as error:
                    issues.append({'file': display, 'error': str(error)})
    total = len(candidates)
    for index, (path, display) in enumerate(candidates, 1):
        check_cancel(cancel)
        notify(index, total, display)
        try:
            digest, info = hash_file(path, cancel)
            record = {'file': display, 'size': info.st_size, 'sha256': digest, 'identity': f'{info.st_dev}:{info.st_ino}'}
            if path.suffix.lower() == '.zip':
                try:
                    record['zip'] = zip_manifest(path, info, cancel)
                except Exception as error:
                    if isinstance(error, ScanCancelled):
                        raise
                    issues.append({'file': display, 'error': f'ZIP: {error}'})
                    if fingerprint(path.stat(follow_symlinks=False)) != fingerprint(info):
                        raise ValueError('ZIP изменился после хеширования') from error
            records.append(record)
        except Exception as error:
            if isinstance(error, ScanCancelled):
                raise
            issues.append({'file': display, 'error': str(error)})
    by_hash, by_zip = defaultdict(list), defaultdict(list)
    for record in records:
        by_hash[(record['size'], record['sha256'])].append(record)
        if 'zip' in record:
            by_zip[record['zip']['content_sha256']].append(record)
    duplicates = []
    for (size, digest), group in by_hash.items():
        if len(group) > 1:
            distinct = len({record['identity'] for record in group})
            duplicates.append({'sha256': digest, 'size': size, 'files': [record['file'] for record in group], 'possible_local_bytes': size * (distinct - 1), 'distinct_file_identities': distinct})
    duplicates.sort(key=lambda group: group['possible_local_bytes'], reverse=True)
    equivalent = []
    for digest, group in by_zip.items():
        if len({record['sha256'] for record in group}) > 1:
            equivalent.append({'content_sha256': digest, 'files': [{'file': record['file'], 'sha256': record['sha256'], 'metadata_sha256': record['zip']['metadata_sha256']} for record in group], 'entry_count': len(group[0]['zip']['entries'])})
    return {'version': '1.0', 'created_utc': datetime.now(timezone.utc).isoformat(), 'folders': root_labels, 'file_count': len(records), 'total_bytes': sum(record['size'] for record in records), 'exact_duplicates': duplicates, 'zip_content_matches': equivalent, 'issues': issues, 'inventory': [{key: value for key, value in record.items() if key != 'identity'} for record in records]}


def format_bytes(count):
    return f'{count / 1024 ** 2:,.2f} MiB ({count:,} bytes)'


def markdown_report(report):
    lines = ['# StorageCleaner — локальный аудит', '', f"Дата UTC: {report['created_utc']}", f"Проверено файлов: {report['file_count']}", f"Объём проверенных файлов: {format_bytes(report['total_bytes'])}", f"Групп точных дубликатов: {len(report['exact_duplicates'])}", f"Групп ZIP с совпадающим содержимым и разными байтами: {len(report['zip_content_matches'])}", f"Ошибок и пропусков: {len(report['issues'])}", '', 'Это локальный отчёт. Он не подтверждает идентичность облачных экземпляров без проверенной привязки скачанных файлов к записям Библиотеки. Ничего не удалялось. Совпадение содержимого ZIP не означает совпадение всех метаданных или взаимозаменяемость в экспериментах.', '', '## Точные дубликаты']
    for index, group in enumerate(report['exact_duplicates'], 1):
        lines.extend(['', f"### {index}. {format_bytes(group['size'])} на файл", f"SHA-256: `{group['sha256']}`", f"Уникальных локальных файловых идентификаторов: {group['distinct_file_identities']}", f"Теоретическая экономия локального объёма: {format_bytes(group['possible_local_bytes'])}"])
        lines.extend(f'- {filename}' for filename in group['files'])
    lines.extend(['', '## ZIP: одинаковые записи, различные исходные байты'])
    for index, group in enumerate(report['zip_content_matches'], 1):
        lines.extend(['', f"### {index}. Записей: {group['entry_count']}", f"SHA-256 манифеста: `{group['content_sha256']}`"])
        for record in group['files']:
            lines.append(f"- {record['file']} — ZIP SHA-256 `{record['sha256']}`; метаданные ZIP `{record['metadata_sha256']}`")
    lines.extend(['', '## Ошибки и пропуски'])
    lines.extend(f"- {issue['file']}: {issue['error']}" for issue in report['issues'])
    lines.extend(['', '## Проверенные файлы'])
    for record in report['inventory']:
        lines.append(f"- {record['file']} — {record['size']} bytes; SHA-256 `{record['sha256']}`")
    return '\n'.join(lines) + '\n'


class StorageCleanerApp:
    def __init__(self, window):
        self.window = window
        self.roots = []
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.report = None
        self.running = False
        window.title('StorageCleaner 1.0')
        window.geometry('900x650')
        window.minsize(680, 480)
        frame = ttk.Frame(window, padding=18)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='StorageCleaner', font=('TkDefaultFont', 22, 'bold')).pack(anchor='w')
        ttk.Label(frame, text='Локальный аудит • SHA-256 • ZIP • Только чтение').pack(anchor='w', pady=(0, 15))
        self.folder_list = tkinter.Listbox(frame, height=4, selectmode='extended')
        self.folder_list.pack(fill='x')
        controls = ttk.Frame(frame)
        controls.pack(fill='x', pady=8)
        self.add_button = ttk.Button(controls, text='Добавить папку', command=self.add_folder)
        self.add_button.pack(side='left')
        self.remove_button = ttk.Button(controls, text='Убрать из списка', command=self.remove_folder)
        self.remove_button.pack(side='left', padx=6)
        self.scan_button = ttk.Button(controls, text='Начать проверку', command=self.start_scan)
        self.scan_button.pack(side='left', padx=6)
        self.cancel_button = ttk.Button(controls, text='Отмена', command=self.cancel.set, state='disabled')
        self.cancel_button.pack(side='left')
        self.export_button = ttk.Button(controls, text='Сохранить отчёт', command=self.export_report, state='disabled')
        self.export_button.pack(side='right')
        self.progress = ttk.Progressbar(frame, mode='determinate')
        self.progress.pack(fill='x', pady=(4, 6))
        self.status = tkinter.StringVar(value='Добавьте папку с файлами, скачанными из Библиотеки.')
        ttk.Label(frame, textvariable=self.status, wraplength=800).pack(anchor='w', pady=(0, 8))
        output_frame = ttk.Frame(frame)
        output_frame.pack(fill='both', expand=True)
        scrollbar = ttk.Scrollbar(output_frame)
        scrollbar.pack(side='right', fill='y')
        self.output = tkinter.Text(output_frame, wrap='word', yscrollcommand=scrollbar.set, state='disabled')
        self.output.pack(fill='both', expand=True)
        scrollbar.config(command=self.output.yview)
        window.after(100, self.poll_events)
        window.protocol('WM_DELETE_WINDOW', self.close_window)

    def add_folder(self):
        selected = filedialog.askdirectory(title='Выберите папку')
        if selected:
            folder = Path(selected).resolve()
            if folder not in self.roots:
                self.roots.append(folder)
                self.folder_list.insert('end', str(folder))
                self.invalidate_report()

    def remove_folder(self):
        for index in reversed(self.folder_list.curselection()):
            self.roots.pop(index)
            self.folder_list.delete(index)
        self.invalidate_report()

    def invalidate_report(self):
        self.report = None
        self.export_button.config(state='disabled')
        self.show_output('')
        self.status.set('Нажмите «Начать проверку».')

    def show_output(self, content):
        self.output.config(state='normal')
        self.output.delete('1.0', 'end')
        self.output.insert('1.0', content)
        self.output.config(state='disabled')

    def set_running(self, running):
        self.running = running
        for button in (self.add_button, self.remove_button, self.scan_button):
            button.config(state='disabled' if running else 'normal')
        self.cancel_button.config(state='normal' if running else 'disabled')
        self.export_button.config(state='normal' if not running and self.report else 'disabled')

    def start_scan(self):
        if not self.roots:
            messagebox.showinfo('StorageCleaner', 'Сначала добавьте папку.')
            return
        self.report = None
        self.cancel.clear()
        self.show_output('')
        self.progress['value'] = 0
        self.status.set('Составление списка файлов…')
        self.set_running(True)
        roots = list(self.roots)
        def worker():
            try:
                result = scan_folders(roots, self.cancel, lambda *args: self.events.put(('progress', args)))
                self.events.put(('done', result))
            except ScanCancelled:
                self.events.put(('cancelled', None))
            except Exception as error:
                self.events.put(('error', str(error)))
        threading.Thread(target=worker, daemon=True).start()

    def poll_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == 'progress':
                    current, total, filename = payload
                    self.progress['maximum'] = max(total, 1)
                    self.progress['value'] = current - 1
                    self.status.set(f'Проверка {current}/{total}: {filename}')
                elif kind == 'done':
                    self.report = payload
                    self.progress['value'] = self.progress['maximum']
                    self.show_output(markdown_report(payload))
                    self.status.set(f"Готово: {payload['file_count']} файлов, {len(payload['exact_duplicates'])} групп точных дубликатов, {len(payload['issues'])} ошибок/пропусков.")
                    self.set_running(False)
                elif kind == 'cancelled':
                    self.status.set('Проверка отменена. Неполный отчёт не сохранён.')
                    self.set_running(False)
                elif kind == 'error':
                    self.status.set('Проверка не завершена.')
                    self.set_running(False)
                    messagebox.showerror('StorageCleaner', payload)
        except queue.Empty:
            pass
        self.window.after(100, self.poll_events)

    def export_report(self):
        if not self.report:
            return
        selected = filedialog.asksaveasfilename(title='Сохранить локальный отчёт', initialfile='StorageCleaner_Report.md', defaultextension='.md', filetypes=[('Markdown', '*.md'), ('JSON', '*.json')])
        if not selected:
            return
        path = Path(selected)
        try:
            if path.suffix.lower() not in ('.md', '.json'):
                raise ValueError('Выберите расширение .md или .json')
            content = json.dumps(self.report, ensure_ascii=True, indent=2) if path.suffix.lower() == '.json' else markdown_report(self.report)
            with path.open('x', encoding='utf-8') as stream:
                stream.write(content)
            messagebox.showinfo('StorageCleaner', 'Отчёт сохранён. Исходные файлы не изменены.')
        except FileExistsError:
            messagebox.showwarning('StorageCleaner', 'Файл уже существует. Выберите новое имя; перезапись отключена.')
        except (OSError, ValueError) as error:
            messagebox.showerror('StorageCleaner', str(error))

    def close_window(self):
        self.cancel.set()
        self.window.destroy()


def main():
    window = tkinter.Tk()
    StorageCleanerApp(window)
    window.mainloop()


if __name__ == '__main__':
    main()
