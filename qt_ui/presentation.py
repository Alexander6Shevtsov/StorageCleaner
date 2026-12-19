from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import chain
from pathlib import Path
from threading import Event

from core.errors import check_cancel
from core.report_index import ReportIndex, display_path
from models.scan_result import FileRecord, ScanResult, ScanScope

TABLE_ROW_LIMIT = 2_000
INDEXED_DUPLICATE_LIMIT = 2_000
DUPLICATE_NOTE = "Полностью одинаковое содержимое. Указан логический объём копий."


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
            fields.append(("Логический объём копий", f"{local_number(self.savings)} байт"))
        return tuple(fields)

    @property
    def detail(self) -> str:
        lines = [self.name, *(f"{name}: {value}" for name, value in self.fields)]
        if self.note:
            lines.append(self.note)
        return _limit_detail("\n".join(lines))


@dataclass(frozen=True, slots=True)
class RowGroup:
    summary: TableRow
    children: Sequence[TableRow] = ()
    search_text: str = ""


@dataclass(frozen=True, slots=True)
class ReportStats:
    files: int
    logical_bytes: int
    duplicate_groups: int
    duplicate_bytes: int
    issues: int
    limitations: int
    duplicate_paths: int


@dataclass(frozen=True, slots=True)
class PreparedReport:
    report: ScanResult
    stats: ReportStats
    duplicates: Sequence[RowGroup]
    zip_sections: tuple[tuple[RowGroup, ...], ...]
    issues: tuple[RowGroup, ...]
    tables_truncated: bool = False
    duplicate_index: ReportIndex | None = None


def _limit_detail(detail: str) -> str:
    if len(detail) > 6000:
        return detail[:6000] + "\n… Полные данные доступны в JSON."
    return detail


def _file_row(record: FileRecord, note: str = "", warning: bool = False) -> TableRow:
    return TableRow(
        record.name, record.directory.name or record.directory.anchor, record.size,
        record.sha256 or "", note=note, record=record, warning=warning,
    )


def _file_rows(records: Iterable[FileRecord], cancel: Event) -> tuple[TableRow, ...]:
    rows = []
    for record in records:
        check_cancel(cancel)
        rows.append(_file_row(record))
    return tuple(rows)


def _row_group(summary: TableRow, children: tuple[TableRow, ...], cancel: Event) -> RowGroup:
    def search_parts() -> Iterator[str]:
        for entry in chain((summary,), children):
            check_cancel(cancel)
            yield entry.detail

    search = "\n".join(search_parts()).casefold()
    check_cancel(cancel)
    return RowGroup(summary, children, search)


class IndexedChildren(Sequence[TableRow]):
    __slots__ = ("ordinals", "records")

    def __init__(self, index: ReportIndex, position: int) -> None:
        self.ordinals = index.members(position)
        self.records = index.report.inventory

    def __len__(self) -> int:
        return len(self.ordinals)

    def __getitem__(self, row: int | slice) -> TableRow | tuple[TableRow, ...]:
        if isinstance(row, slice):
            return tuple(_file_row(self.records[i]) for i in self.ordinals[row])
        return _file_row(self.records[self.ordinals[row]])


class IndexedDuplicateRows(Sequence[RowGroup]):
    __slots__ = ("index", "search", "name_keys", "max_children", "_ends", "_members")

    def __init__(
        self, index: ReportIndex, search: tuple[str, ...], name_keys: tuple[str, ...], max_children: int,
    ) -> None:
        self.index = index
        self.search = search
        self.name_keys = name_keys
        self.max_children = max_children
        self._ends = memoryview(index.end_data).cast("Q")
        self._members = memoryview(index.member_data).cast("Q")

    def __len__(self) -> int:
        return len(self.search)

    def child_count(self, position: int) -> int:
        return self._ends[position + 1] - self._ends[position]

    def name(self, position: int) -> str:
        return self.index.report.inventory[self._members[self._ends[position]]].name

    def __getitem__(self, position: int | slice) -> RowGroup | tuple[RowGroup, ...]:
        if isinstance(position, slice):
            return tuple(self[row] for row in range(*position.indices(len(self))))
        if position < 0:
            position += len(self)
        if not 0 <= position < len(self):
            raise IndexError(position)
        group = self.index.report.exact_duplicates[position]
        summary = TableRow(self.name(position), "", group.size, group.sha256, len(group.files),
                           group.possible_local_bytes, DUPLICATE_NOTE)
        return RowGroup(summary, IndexedChildren(self.index, position), self.search[position])


def _indexed_rows(
    index: ReportIndex, count: int, cancel: Event,
) -> tuple[IndexedDuplicateRows, tuple[RowGroup, ...]]:
    searches = []
    name_keys = []
    max_children = 0
    zip_positions = []
    labels: dict[int, str] = {}
    prefixes: dict[Path, str] = {}
    records = index.report.inventory
    for position in range(count):
        check_cancel(cancel)
        group = index.report.exact_duplicates[position]
        members = index.members(position)
        max_children = max(max_children, len(members))
        size_label = labels.get(group.size)
        if size_label is None:
            size_label = labels[group.size] = f"Логический размер: {local_number(group.size)} байт"
        first_name = records[members[0]].name
        name_key = first_name.casefold()
        name_keys.append(first_name if first_name == name_key else name_key)
        digest = f"\nSHA-256: {group.sha256}" if group.sha256 else ""
        summary = (f"{first_name}\nРасположение: \n{size_label}{digest}\n"
                   f"Путей в группе: {local_number(len(group.files))}\n"
                   f"Логический объём копий: {local_number(group.possible_local_bytes)} байт\n{DUPLICATE_NOTE}")
        parts = [_limit_detail(summary)]
        has_zip = False
        for ordinal in members:
            check_cancel(cancel)
            record = records[ordinal]
            label = size_label if record.size == group.size else f"Логический размер: {local_number(record.size)} байт"
            record_digest = digest if record.sha256 == group.sha256 else (
                f"\nSHA-256: {record.sha256}" if record.sha256 else ""
            )
            name = record.name
            if index.distinct_paths:
                prefix = prefixes.get(record.directory)
                if prefix is None:
                    directory = str(record.directory)
                    prefix = prefixes[record.directory] = (
                        "" if directory == "." else directory + ("" if directory.endswith("/") else "/")
                    )
                path = prefix + name
            else:
                path = display_path(record)
            parts.append(_limit_detail(f"{name}\nПуть: {path}\n{label}{record_digest}"))
            has_zip |= record.suffix.casefold() == ".zip"
        searches.append("\n".join(parts).casefold())
        if has_zip:
            zip_positions.append(position)
    rows = IndexedDuplicateRows(index, tuple(searches), tuple(name_keys), max_children)
    return rows, tuple(rows[position] for position in zip_positions)


def prepare_report(report: ScanResult, cancel: Event) -> PreparedReport:
    lookup: dict[str, int] = {}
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
    duplicate_paths = sum(len(group.files) for group in report.exact_duplicates)
    use_index = not limited and duplicate_paths > INDEXED_DUPLICATE_LIMIT
    visible_duplicates = []
    for group in report.exact_duplicates:
        check_cancel(cancel)
        if limited and rows_left < 2:
            tables_truncated = True
            break
        names = group.files[:rows_left - 1] if limited else group.files
        if limited:
            rows_left -= len(names) + 1
            tables_truncated |= len(names) < len(group.files)
        if not use_index:
            visible_duplicates.append((group, names))
        for name in names:
            check_cancel(cancel)
            known_names.add(name)
    for ordinal, record in enumerate(report.inventory):
        check_cancel(cancel)
        if record.file in known_names:
            lookup[record.file] = ordinal
        fingerprint = record.fingerprint
        if fingerprint.links > 1:
            if fingerprint.identity in aliases:
                continue
            aliases.add(fingerprint.identity)
        logical_bytes += record.size
    del known_names, aliases
    index = None
    if use_index:
        index = ReportIndex.build(report, report.exact_duplicates, lookup, cancel)
        duplicates, zip_exact = _indexed_rows(index, len(report.exact_duplicates), cancel)
    else:
        duplicate_rows = []
        zip_rows = []
        for group, names in visible_duplicates:
            check_cancel(cancel)
            members = _file_rows((report.inventory[lookup[name]] for name in names), cancel)
            summary = TableRow(members[0].name, "", group.size, group.sha256, len(group.files),
                               group.possible_local_bytes, DUPLICATE_NOTE)
            prepared = _row_group(summary, members, cancel)
            duplicate_rows.append(prepared)
            if any(row.record.suffix.casefold() == ".zip" for row in members):
                zip_rows.append(prepared)
        duplicates, zip_exact = tuple(duplicate_rows), tuple(zip_rows)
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
        members = _file_rows(files, cancel)
        archives = count_phrase(len(group.files), "архив", "архива", "архивов")
        entries = count_phrase(group.entry_count, "запись", "записи", "записей")
        summary = TableRow(
            members[0].name, f"{archives} · {entries}",
            None, group.content_sha256, len(group.files), None,
            "SHA-256 манифеста содержимого. Совпадение не доказывает "
            "взаимозаменяемость и не прибавляет экономию.",
        )
        zip_content.append(_row_group(summary, members, cancel))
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
            ambiguous.append(_row_group(entry, (), cancel))
    issues: list[RowGroup] = []
    zip_issues: list[RowGroup] = []
    for issue in issue_rows:
        check_cancel(cancel)
        ordinal = lookup.get(issue.file)
        record = report.inventory[ordinal] if ordinal is not None else None
        limited_issue = issue.kind == "skip"
        label = "Ограничение" if limited_issue else "Ошибка / пропуск"
        note = f"{label} · {issue.error}"
        entry = (
            _file_row(record, note, warning=True) if record is not None else
            TableRow(Path(issue.file).name, issue.file, None, note=note, warning=True)
        )
        prepared = _row_group(entry, (), cancel)
        issues.append(prepared)
        if (issue.error.startswith("ZIP:")
                or issue.file.casefold().endswith(".zip")):
            if record is None or record.archive is None:
                zip_issues.append(prepared)
    stats = ReportStats(
        len(report.inventory), logical_bytes, len(report.exact_duplicates),
        sum(group.possible_local_bytes for group in report.exact_duplicates),
        len(report.issues),
        skipped, duplicate_paths,
    )
    check_cancel(cancel)
    return PreparedReport(
        report, stats, duplicates,
        (zip_exact, tuple(zip_content), tuple(ambiguous), tuple(zip_issues)),
        tuple(issues), tables_truncated, index,
    )
