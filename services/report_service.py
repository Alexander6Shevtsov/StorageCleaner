import html
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from core import macos_files
from core.errors import check_cancel
from models.scan_result import FileRecord, ScanResult, ZipManifest

type JsonValue = (
    str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
)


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


def report_data(report: ScanResult) -> dict[str, JsonValue]:
    matches: list[JsonValue] = []
    for match in report.zip_content_matches:
        files: list[JsonValue] = []
        for record in match.files:
            if record.archive is not None:
                files.append({
                    "file": record.file,
                    "sha256": record.sha256,
                    "metadata_sha256": record.archive.metadata_sha256,
                })
        matches.append({
            "content_sha256": match.content_sha256,
            "entry_count": match.entry_count,
            "files": files,
        })
    return {
        "version": report.version,
        "created_utc": report.created_utc.isoformat(),
        "folders": list(report.folders),
        "file_count": report.file_count,
        "total_bytes": report.total_bytes,
        "unique_file_bytes": report.unique_file_bytes,
        "possible_local_bytes": report.possible_local_bytes,
        "exact_duplicates": [
            {
                "sha256": duplicate.sha256,
                "size": duplicate.size,
                "files": list(duplicate.files),
                "possible_local_bytes": duplicate.possible_local_bytes,
                "distinct_file_identities": duplicate.distinct_file_identities,
            }
            for duplicate in report.exact_duplicates
        ],
        "zip_content_matches": matches,
        "issues": [
            {"file": issue.file, "error": issue.error}
            for issue in report.issues
        ],
        "inventory": [_file_data(record) for record in report.inventory],
    }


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


def markdown_report(report: ScanResult, cancel: Event | None = None) -> str:
    def checkpoint() -> None:
        if cancel is not None:
            check_cancel(cancel)

    checkpoint()
    lines = [
        "# StorageCleaner — локальный аудит",
        "",
        f"Дата UTC: {report.created_utc.isoformat()}",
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
        "## Выбранные папки",
    ]
    for folder in report.folders:
        checkpoint()
        lines.append(f"- {_escape_markdown(folder)}")
    lines.extend(["", "## Точные дубликаты"])
    for index, duplicate in enumerate(report.exact_duplicates, 1):
        checkpoint()
        lines.extend([
            "",
            f"### {index}. {format_bytes(duplicate.size)} на файл",
            f"SHA-256: `{duplicate.sha256}`",
            "Уникальных файловых идентификаторов: "
            f"{duplicate.distinct_file_identities}",
            "Теоретическая экономия локального объёма: "
            f"{format_bytes(duplicate.possible_local_bytes)}",
        ])
        for filename in duplicate.files:
            checkpoint()
            lines.append(f"- {_escape_markdown(filename)}")
    lines.extend(["", "## ZIP: одинаковые записи, различные исходные байты"])
    for index, match in enumerate(report.zip_content_matches, 1):
        checkpoint()
        lines.extend([
            "",
            f"### {index}. Записей: {match.entry_count}",
            f"SHA-256 манифеста: `{match.content_sha256}`",
        ])
        for record in match.files:
            checkpoint()
            manifest = record.archive
            if manifest is not None:
                lines.append(
                    f"- {_escape_markdown(record.file)} — ZIP SHA-256 "
                    f"`{record.sha256}`; метаданные ZIP "
                    f"`{manifest.metadata_sha256}`"
                )
    lines.extend(["", "## Ошибки и пропуски"])
    for issue in report.issues:
        checkpoint()
        lines.append(
            f"- {_escape_markdown(issue.file)}: "
            f"{_escape_markdown(issue.error)}"
        )
    lines.extend(["", "## Проверенные файлы"])
    for record in report.inventory:
        checkpoint()
        lines.append(
            f"- {_escape_markdown(record.file)} — {record.size} bytes; "
            f"SHA-256 `{record.sha256}`"
        )
    checkpoint()
    return "\n".join(lines) + "\n"


def export_report(report: ScanResult, destination: Path) -> None:
    extension = destination.suffix.lower()
    if extension not in (".md", ".json"):
        raise ValueError("Выберите расширение .md или .json")
    content = (
        json.JSONEncoder(ensure_ascii=True, indent=2).iterencode(
            report_data(report)
        )
        if extension == ".json"
        else (markdown_report(report),)
    )
    with TemporaryDirectory(prefix=".storagecleaner-report-", dir=destination.parent) as directory:
        staged = Path(directory) / destination.name
        with staged.open("x", encoding="utf-8", newline="\n") as stream:
            for fragment in content:
                stream.write(fragment)
        if sys.platform == "darwin":
            macos_files.rename_exclusive(
                macos_files.AT_FDCWD, os.fspath(staged), macos_files.AT_FDCWD, os.fspath(destination),
            )
        else:
            destination.hardlink_to(staged)
