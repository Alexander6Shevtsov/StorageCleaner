from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

from core.errors import check_cancel
from models.scan_result import FileRecord, ScanResult, ScanScope
from services.report_service import MARKDOWN_PREVIEW_LIMIT, markdown_preview

PREVIEW_LIMIT = MARKDOWN_PREVIEW_LIMIT
TABLE_ROW_LIMIT = 2_000
CATEGORY_NAMES = (
    "Изображения", "Документы", "ZIP-архивы", "Аудио и видео", "Прочие файлы",
)


def local_number(value: int | float, decimals: int = 0) -> str:
    if isinstance(value, int):
        return f"{value:,}".replace(",", "\u202f")
    return f"{value:,.{decimals}f}".translate(str.maketrans({",": "\u202f", ".": ","}))


def count_phrase(count: int, singular: str, few: str, many: str) -> str:
    ending = count % 10
    if 11 <= count % 100 <= 14:
        noun = many
    elif ending == 1:
        noun = singular
    elif 2 <= ending <= 4:
        noun = few
    else:
        noun = many
    return f"{local_number(count)} {noun}"


def share(part: int, total: int) -> str:
    return f"{local_number(part / total * 100, 2)} %" if total else "—"


def savings_share(part: int, total: int) -> str:
    return "менее 0,01 %" if 0 < part * 10_000 < total else share(part, total)


def local_date(value: datetime) -> str:
    return value.astimezone().strftime("%d.%m.%Y %H:%M:%S · %Z (UTC%z)")


def compact_size(count: int) -> str:
    value = float(count)
    for suffix in ("Б", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or suffix == "TiB":
            return (f"{local_number(count)} Б" if suffix == "Б"
                    else f"{local_number(value, 2)} {suffix}")
        value /= 1024
    raise ValueError("Невозможно представить размер")


@dataclass(frozen=True, slots=True)
class TableRow:
    name: str
    location: str
    size: int | None
    digest: str = ""
    copies: int | None = None
    savings: int | None = None
    note: str = ""
    record: FileRecord | None = None
    warning: bool = False

    @property
    def fields(self) -> tuple[tuple[str, str], ...]:
        fields = [
            ("Путь", str(self.record.path)) if self.record else
            ("Расположение", self.location)
        ]
        if self.size is not None:
            fields.append(("Логический размер", f"{local_number(self.size)} байт"))
        if self.digest:
            fields.append(("SHA-256", self.digest))
        if self.copies is not None:
            fields.append(("Путей в группе", local_number(self.copies)))
        if self.savings is not None:
            fields.append(("Теоретическая экономия", f"{local_number(self.savings)} байт"))
        return tuple(fields)

    @property
    def detail(self) -> str:
        lines = [self.name, *(f"{name}: {value}" for name, value in self.fields)]
        if self.note:
            lines.append(self.note)
        detail = "\n".join(lines)
        if len(detail) > 6000:
            return detail[:6000] + "\n… Полные данные доступны в JSON."
        return detail


@dataclass(frozen=True, slots=True)
class RowGroup:
    summary: TableRow
    children: tuple[TableRow, ...] = ()
    search_text: str = ""


@dataclass(frozen=True, slots=True)
class ReportStats:
    files: int
    logical_bytes: int
    duplicate_groups: int
    savings: int
    zip_groups: int
    issues: int
    categories: tuple[tuple[str, int], ...]
    category_bytes: tuple[tuple[str, int], ...]
    limitations: int
    duplicate_paths: int


@dataclass(frozen=True, slots=True)
class PreparedReport:
    report: ScanResult
    stats: ReportStats
    duplicates: tuple[RowGroup, ...]
    zip_sections: tuple[tuple[RowGroup, ...], ...]
    issues: tuple[RowGroup, ...]
    preview: str
    preview_truncated: bool
    tables_truncated: bool = False


def _file_row(record: FileRecord, note: str = "", warning: bool = False) -> TableRow:
    return TableRow(
        record.path.name, record.path.parent.name or record.path.anchor, record.size,
        record.sha256 or "", note=note, record=record, warning=warning,
    )


def _row_group(summary: TableRow, children: tuple[TableRow, ...]) -> RowGroup:
    search = "\n".join(entry.detail for entry in (summary, *children)).casefold()
    return RowGroup(summary, children, search)


def _category(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".zip":
        return "ZIP-архивы"
    if suffix in {".jpg", ".jpeg", ".png", ".heic", ".gif", ".svg", ".webp"}:
        return "Изображения"
    if suffix in {".pdf", ".txt", ".md", ".docx", ".csv", ".json", ".xlsx"}:
        return "Документы"
    if suffix in {".mp4", ".mov", ".mkv", ".mp3", ".wav", ".flac", ".m4a"}:
        return "Аудио и видео"
    return "Прочие файлы"


def prepare_report(report: ScanResult, cancel: Event) -> PreparedReport:
    lookup: dict[str, FileRecord] = {}
    categories: Counter[str] = Counter()
    category_bytes: Counter[str] = Counter()
    logical_bytes = 0
    aliases: set[tuple[int, int]] = set()
    limited = report.scope != ScanScope.FOLDERS
    rows_left = TABLE_ROW_LIMIT
    tables_truncated = len(report.issues) > TABLE_ROW_LIMIT
    skipped = 0
    access_issues = []
    other_issues = []
    for issue in report.issues:
        check_cancel(cancel)
        skipped += issue.kind == "skip"
        if tables_truncated:
            target = access_issues if issue.kind == "access" else other_issues
            if len(target) < TABLE_ROW_LIMIT:
                target.append(issue)
    if tables_truncated:
        issue_rows = (*access_issues, *other_issues[:TABLE_ROW_LIMIT - len(access_issues)])
    else:
        issue_rows = report.issues
    known_names = {issue.file for issue in issue_rows}
    visible_duplicates = []
    for group in report.exact_duplicates:
        check_cancel(cancel)
        if limited and rows_left < 2:
            tables_truncated = True
            break
        names = group.files[:rows_left - 1] if limited else group.files
        rows_left -= len(names) + 1
        tables_truncated |= len(names) < len(group.files)
        visible_duplicates.append((group, names))
        for name in names:
            check_cancel(cancel)
            known_names.add(name)
    for record in report.inventory:
        check_cancel(cancel)
        if record.file in known_names:
            lookup[record.file] = record
        category = _category(record.path)
        categories[category] += 1
        fingerprint = record.fingerprint
        if fingerprint.links > 1:
            if fingerprint.identity in aliases:
                continue
            aliases.add(fingerprint.identity)
        category_bytes[category] += record.size
        logical_bytes += record.size
    duplicates: list[RowGroup] = []
    zip_exact: list[RowGroup] = []
    for group, names in visible_duplicates:
        check_cancel(cancel)
        members = tuple(_file_row(lookup[name]) for name in names)
        count = len(group.files)
        summary = TableRow(
            members[0].name, f"{count_phrase(count, 'путь', 'пути', 'путей')} · раскройте группу",
            group.size, group.sha256, count, group.possible_local_bytes,
            "Точные байтовые дубликаты. Экономия — логическая оценка.",
        )
        prepared = _row_group(summary, members)
        duplicates.append(prepared)
        if any(lookup[name].path.suffix.casefold() == ".zip" for name in names):
            zip_exact.append(prepared)
    zip_content: list[RowGroup] = []
    rows_left = TABLE_ROW_LIMIT
    for group in report.zip_content_matches:
        check_cancel(cancel)
        if limited and rows_left < 2:
            tables_truncated = True
            break
        files = group.files[:rows_left - 1] if limited else group.files
        rows_left -= len(files) + 1
        tables_truncated |= len(files) < len(group.files)
        members = tuple(_file_row(record) for record in files)
        archives = count_phrase(len(group.files), "архив", "архива", "архивов")
        entries = count_phrase(group.entry_count, "запись", "записи", "записей")
        summary = TableRow(
            members[0].name, f"{archives} · {entries}",
            None, group.content_sha256, len(group.files), None,
            "SHA-256 манифеста содержимого. Совпадение не доказывает "
            "взаимозаменяемость и не прибавляет экономию.",
        )
        zip_content.append(_row_group(summary, members))
    ambiguous: list[RowGroup] = []
    for record in report.inventory if report.zip_analyzed else ():
        check_cancel(cancel)
        archive = record.archive
        if archive is not None and not archive.content_comparison_safe:
            if limited and len(ambiguous) >= TABLE_ROW_LIMIT:
                tables_truncated = True
                break
            notes: list[str] = ["Сравнение содержимого исключено."]
            for ambiguity in archive.name_ambiguities[:5]:
                check_cancel(cancel)
                notes.append(
                    f"CP437: {ambiguity.cp437_filename[:512]}\n"
                    f"UTF-8: {ambiguity.utf8_filename[:512]} (кандидат)"
                )
            notes.append("Все варианты имён без сокращений доступны в JSON.")
            entry = _file_row(record, "\n".join(notes), warning=True)
            ambiguous.append(_row_group(entry, ()))
    issues: list[RowGroup] = []
    zip_issues: list[RowGroup] = []
    for issue in issue_rows:
        check_cancel(cancel)
        record = lookup.get(issue.file)
        limited_issue = issue.kind == "skip"
        label = "Ограничение" if limited_issue else "Ошибка / пропуск"
        note = f"{label} · {issue.error}"
        entry = (
            _file_row(record, note, warning=True) if record is not None else
            TableRow(Path(issue.file).name, issue.file, None, note=note, warning=True)
        )
        prepared = _row_group(entry, ())
        issues.append(prepared)
        if (issue.error.startswith("ZIP:")
                or issue.file.casefold().endswith(".zip")):
            if record is None or record.archive is None:
                zip_issues.append(prepared)
    stats = ReportStats(
        len(report.inventory), logical_bytes, len(report.exact_duplicates),
        sum(group.possible_local_bytes for group in report.exact_duplicates),
        len(report.zip_content_matches), len(report.issues),
        tuple((name, categories[name]) for name in CATEGORY_NAMES),
        tuple((name, category_bytes[name]) for name in CATEGORY_NAMES),
        skipped, sum(len(group.files) for group in report.exact_duplicates),
    )
    preview, truncated = markdown_preview(report, PREVIEW_LIMIT, cancel)
    check_cancel(cancel)
    return PreparedReport(
        report, stats, tuple(duplicates),
        (tuple(zip_exact), tuple(zip_content), tuple(ambiguous), tuple(zip_issues)),
        tuple(issues), preview, truncated, tables_truncated,
    )
