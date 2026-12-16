import html
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from core import macos_files
from core.errors import check_cancel
from models.scan_result import FileRecord, ScanMode, ScanResult, ZipManifest

type JsonValue = (
    str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
)

MARKDOWN_PREVIEW_LIMIT = 120_000


def format_bytes(count: int) -> str:
    mebibytes: float = count / 1024**2
    return f"{mebibytes:,.2f} MiB ({count:,} bytes)"


def _archive_data(manifest: ZipManifest) -> dict[str, JsonValue]:
    return {
        "content_sha256": manifest.content_sha256,
        "metadata_sha256": manifest.metadata_sha256,
        "content_comparison_safe": manifest.content_comparison_safe,
        "name_ambiguities": [
            {
                "cp437_filename": ambiguity.cp437_filename,
                "utf8_filename": ambiguity.utf8_filename,
                "raw_filename_hex": ambiguity.raw_filename_hex,
            }
            for ambiguity in manifest.name_ambiguities
        ],
        "entries": [
            [entry.filename, entry.kind, entry.size, entry.sha256]
            for entry in manifest.entries
        ],
    }


def _file_data(record: FileRecord) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {
        "file": record.file,
        "size": record.size,
        "sha256": record.sha256,
    }
    if record.archive is not None:
        result["zip"] = _archive_data(record.archive)
    return result


def _zip_match_data(report: ScanResult) -> Iterator[JsonValue]:
    for match in report.zip_content_matches:
        files: list[JsonValue] = [
            {"file": record.file, "sha256": record.sha256,
             "metadata_sha256": record.archive.metadata_sha256}
            for record in match.files if record.archive is not None
        ]
        yield {
            "content_sha256": match.content_sha256,
            "entry_count": match.entry_count,
            "files": files,
        }


def _report_fields(report: ScanResult) -> Iterator[tuple[str, JsonValue | Iterator[JsonValue]]]:
    yield "version", report.version
    yield "created_utc", report.created_utc.isoformat()
    yield "scope", report.scope.value
    yield "mode", report.mode.value
    yield "zip_analyzed", report.zip_analyzed
    yield "folders", list(report.folders)
    yield "found_count", report.file_count if report.found_count is None else report.found_count
    yield "file_count", report.file_count
    yield "apfs_containers", [{
        "uuid": capacity.container_uuid, "total_bytes": capacity.total_bytes,
        "free_bytes": capacity.free_bytes,
    } for capacity in report.storage_capacities]
    yield "total_bytes", report.total_bytes
    yield "unique_file_bytes", report.unique_file_bytes
    yield "possible_local_bytes", report.possible_local_bytes
    yield "exact_duplicates", ({
        "sha256": duplicate.sha256,
        "size": duplicate.size,
        "files": list(duplicate.files),
        "possible_local_bytes": duplicate.possible_local_bytes,
        "distinct_file_identities": duplicate.distinct_file_identities,
    } for duplicate in report.exact_duplicates)
    yield "zip_content_matches", _zip_match_data(report)
    yield "issues", ({"file": issue.file, "error": issue.error, "kind": issue.kind} for issue in report.issues)
    yield "inventory", (_file_data(record) for record in report.inventory)


def report_data(report: ScanResult) -> dict[str, JsonValue]:
    return {
        name: list(value) if isinstance(value, Iterator) else value
        for name, value in _report_fields(report)
    }


def _json_fragments(report: ScanResult) -> Iterator[str]:
    encoder = json.JSONEncoder(ensure_ascii=True)
    yield "{"
    for index, (name, value) in enumerate(_report_fields(report)):
        yield (",\n  " if index else "\n  ") + encoder.encode(name) + ": "
        if isinstance(value, Iterator):
            yield "["
            empty = True
            for item in value:
                yield (",\n    " if not empty else "\n    ") + encoder.encode(item)
                empty = False
            yield "]" if empty else "\n  ]"
        else:
            yield from encoder.iterencode(value)
    yield "\n}\n"


def _escape_markdown(value: str) -> str:
    visible = "".join(
        f"\\u{ord(character):04x}"
        if ord(character) < 32 or ord(character) == 127
        or 0xD800 <= ord(character) <= 0xDFFF
        else character
        for character in value
    )
    escaped = html.escape(visible, quote=False)
    return "".join(
        f"\\{character}" if character in "\\`*_{}[]()#+!|" else character
        for character in escaped
    )


def _markdown_lines(report: ScanResult, cancel: Event | None) -> Iterator[str]:
    def checkpoint() -> None:
        if cancel is not None:
            check_cancel(cancel)

    checkpoint()
    scan_mode = "быстрый поиск дубликатов" if report.mode == ScanMode.FAST else "полная инвентаризация"
    zip_state = "включён" if report.zip_analyzed else "выключен"
    yield from (
        "# StorageCleaner — локальный аудит",
        "",
        f"Дата UTC: {report.created_utc.isoformat()}",
        f"Область сканирования — {report.scope.title}",
        f"Режим: {scan_mode}. Анализ содержимого ZIP: {zip_state}.",
        f"Проверено путей к файлам: {report.file_count}",
        f"Логический объём всех путей: {format_bytes(report.total_bytes)}",
        "Объём уникальных файловых идентификаторов: "
        f"{format_bytes(report.unique_file_bytes)}",
        f"Групп точных дубликатов: {len(report.exact_duplicates)}",
        f"Теоретическая экономия: {format_bytes(report.possible_local_bytes)}",
        "Групп ZIP с одинаковым содержимым и разными байтами: "
        f"{len(report.zip_content_matches)}",
        f"Ошибок и пропусков: {len(report.issues)}",
        "",
        "Сканирование выполнялось только для чтения. "
        "Совпадение SHA-256 и размера "
        "не гарантирует безопасность удаления. Экономия относится только к "
        "байтовым дубликатам и является логической оценкой, а не обещанием "
        "освобождения блоков диска. Жёсткие ссылки вне выбранных папок "
        "учитываются консервативно.",
        "",
        "Совпадение содержимого ZIP не означает совпадения байтов, всех "
        "метаданных или взаимозаменяемости архивов. Оно не включается в "
        "оценку экономии. Отчёт не подтверждает идентичность облачных копий.",
        "",
        "## Корни сканирования",
    )
    for folder in report.folders:
        checkpoint()
        yield f"- {_escape_markdown(folder)}"
    yield from ("", "## Точные дубликаты")
    for index, duplicate in enumerate(report.exact_duplicates, 1):
        checkpoint()
        yield from (
            "",
            f"### {index}. {format_bytes(duplicate.size)} на файл",
            f"SHA-256: `{duplicate.sha256}`",
            "Уникальных файловых идентификаторов: "
            f"{duplicate.distinct_file_identities}",
            "Теоретическая экономия локального объёма: "
            f"{format_bytes(duplicate.possible_local_bytes)}",
        )
        for filename in duplicate.files:
            checkpoint()
            yield f"- {_escape_markdown(filename)}"
    yield from ("", "## ZIP: одинаковые записи, различные исходные байты")
    for index, match in enumerate(report.zip_content_matches, 1):
        checkpoint()
        yield from (
            "",
            f"### {index}. Записей: {match.entry_count}",
            f"SHA-256 манифеста: `{match.content_sha256}`",
        )
        for record in match.files:
            checkpoint()
            manifest = record.archive
            if manifest is not None:
                yield (
                    f"- {_escape_markdown(record.file)} — ZIP SHA-256 "
                    f"`{record.sha256}`; метаданные ZIP "
                    f"`{manifest.metadata_sha256}`"
                )
    yield from ("", "## Ошибки и пропуски")
    for issue in report.issues:
        checkpoint()
        yield (
            f"- {_escape_markdown(issue.file)}: "
            f"{_escape_markdown(issue.error)}"
        )
    yield from ("", "## Проверенные файлы" if report.mode == ScanMode.FULL else "## Инвентаризация файлов")
    for record in report.inventory:
        checkpoint()
        digest = f"`{record.sha256}`" if record.sha256 is not None else "не вычислялся"
        yield f"- {_escape_markdown(record.file)} — {record.size} bytes; SHA-256 {digest}"
    checkpoint()


def markdown_report(report: ScanResult, cancel: Event | None = None) -> str:
    return "\n".join(_markdown_lines(report, cancel)) + "\n"


def markdown_preview(report: ScanResult, limit: int, cancel: Event) -> tuple[str, bool]:
    lines: list[str] = []
    remaining = limit
    for line in _markdown_lines(report, cancel):
        fragment = f"{line}\n"
        if len(fragment) > remaining:
            lines.append(fragment[:remaining])
            return "".join(lines), True
        lines.append(fragment)
        remaining -= len(fragment)
    return "".join(lines), False


def export_report(report: ScanResult, destination: Path) -> None:
    extension = destination.suffix.lower()
    if extension not in (".md", ".json"):
        raise ValueError("Выберите расширение .md или .json")
    content = (
        _json_fragments(report) if extension == ".json"
        else (f"{line}\n" for line in _markdown_lines(report, None))
    )
    with TemporaryDirectory(prefix=".storagecleaner-report-", dir=destination.parent) as directory:
        staged = Path(directory) / destination.name
        with open(
            staged, "x", encoding="utf-8", newline="\n",
            opener=lambda filename, flags: os.open(filename, flags, 0o600),
        ) as stream:
            for fragment in content:
                stream.write(fragment)
        if sys.platform == "darwin":
            macos_files.rename_exclusive(
                macos_files.AT_FDCWD, os.fspath(staged), macos_files.AT_FDCWD, os.fspath(destination),
            )
        else:
            destination.hardlink_to(staged)
