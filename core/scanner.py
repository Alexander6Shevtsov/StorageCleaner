import os
import stat
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from core.archives import ArchiveLimits, zip_manifest
from core.duplicates import find_exact_duplicates, find_zip_content_matches
from core.errors import FileChangedError, check_cancel
from core.hashing import hash_file, open_directory, validate_file
from models.scan_result import (
    FileFingerprint,
    FileRecord,
    ScanIssue,
    ScanProgress,
    ScanResult,
)

type ProgressCallback = Callable[[ScanProgress], None]


@dataclass(frozen=True, slots=True)
class _Candidate:
    path: Path
    display: str
    fingerprint: FileFingerprint


def _collect_candidates(
    roots: Iterable[Path | str],
    cancel: Event,
    issues: list[ScanIssue],
) -> tuple[list[_Candidate], tuple[str, ...]]:
    candidates: list[_Candidate] = []
    labels: list[str] = []
    seen_directories: set[tuple[int, int]] = set()
    for index, selected in enumerate(roots, 1):
        check_cancel(cancel)
        root = Path(selected)
        label = f"Folder {index}: {root.name or root.anchor}"
        labels.append(label)
        try:
            status = root.lstat()
            if not stat.S_ISDIR(status.st_mode):
                raise ValueError(
                    "Корень должен быть папкой, а не ссылкой или файлом"
                )
            root_identity = status.st_dev, status.st_ino
            root = root.resolve(strict=True)
            resolved_status = root.lstat()
            resolved_identity = resolved_status.st_dev, resolved_status.st_ino
            if resolved_identity != root_identity:
                raise FileChangedError("Выбранная папка изменилась до обхода")
        except (OSError, ValueError, RuntimeError) as failure:
            issues.append(ScanIssue(label, str(failure)))
            continue
        pending = [root]
        while pending:
            check_cancel(cancel)
            directory = pending.pop()
            relative = directory.relative_to(root).as_posix()
            display_directory = (
                label if relative == "." else f"{label}/{relative}"
            )
            try:
                with open_directory(directory) as descriptor:
                    directory_status = os.fstat(descriptor)
                    identity = directory_status.st_dev, directory_status.st_ino
                    if directory == root and identity != root_identity:
                        raise FileChangedError(
                            "Выбранная папка изменилась до обхода"
                        )
                    if identity in seen_directories:
                        continue
                    seen_directories.add(identity)
                    children: list[Path] = []
                    with os.scandir(descriptor) as entries:
                        for entry in entries:
                            check_cancel(cancel)
                            path = directory / entry.name
                            file_relative = path.relative_to(root).as_posix()
                            display = f"{label}/{file_relative}"
                            try:
                                entry_status = entry.stat(
                                    follow_symlinks=False
                                )
                                if stat.S_ISDIR(entry_status.st_mode):
                                    children.append(path)
                                elif stat.S_ISREG(entry_status.st_mode):
                                    fingerprint = FileFingerprint.from_stat(
                                        entry_status
                                    )
                                    candidates.append(
                                        _Candidate(path, display, fingerprint)
                                    )
                                else:
                                    issues.append(ScanIssue(
                                        display,
                                        "Пропущена ссылка или "
                                        "специальный файл",
                                    ))
                            except OSError as failure:
                                issues.append(ScanIssue(display, str(failure)))
                    pending.extend(sorted(children, reverse=True))
            except OSError as failure:
                issues.append(ScanIssue(display_directory, str(failure)))
    candidates.sort(key=lambda candidate: candidate.display)
    return candidates, tuple(labels)


def scan_folders(
    roots: Iterable[Path | str],
    cancel: Event,
    notify: ProgressCallback | None = None,
    archive_limits: ArchiveLimits | None = None,
) -> ScanResult:
    check_cancel(cancel)
    issues: list[ScanIssue] = []
    records: list[FileRecord] = []
    candidates, labels = _collect_candidates(roots, cancel, issues)
    total = len(candidates)
    for index, candidate in enumerate(candidates, 1):
        check_cancel(cancel)
        if notify is not None:
            notify(ScanProgress(index, total, candidate.display))
        check_cancel(cancel)
        try:
            digest, fingerprint = hash_file(
                candidate.path, cancel, candidate.fingerprint
            )
            manifest = None
            if candidate.path.suffix.lower() == ".zip":
                try:
                    manifest = zip_manifest(
                        candidate.path, fingerprint, cancel, archive_limits
                    )
                    if manifest.name_ambiguities:
                        ambiguity = manifest.name_ambiguities[0]
                        issues.append(ScanIssue(
                            candidate.display,
                            "ZIP: неоднозначная кодировка имён "
                            f"({len(manifest.name_ambiguities)}). "
                            f"CP437: {ambiguity.cp437_filename[:200]!r}; "
                            f"UTF-8: {ambiguity.utf8_filename[:200]!r}. "
                            "Сравнение содержимого исключено; "
                            "полные варианты сохранены в JSON.",
                        ))
                except (
                    OSError,
                    ValueError,
                    zipfile.BadZipFile,
                    RuntimeError,
                    EOFError,
                    zlib.error,
                ) as archive_failure:
                    validate_file(candidate.path, fingerprint)
                    issues.append(ScanIssue(
                        candidate.display, f"ZIP: {archive_failure}"
                    ))
            records.append(FileRecord(
                path=candidate.path,
                file=candidate.display,
                sha256=digest,
                fingerprint=fingerprint,
                archive=manifest,
            ))
        except (OSError, ValueError) as failure:
            issues.append(ScanIssue(candidate.display, str(failure)))
    stable_records: list[FileRecord] = []
    for record in records:
        check_cancel(cancel)
        try:
            validate_file(record.path, record.fingerprint)
            stable_records.append(record)
        except OSError as failure:
            issues.append(ScanIssue(record.file, str(failure)))
    duplicates = find_exact_duplicates(stable_records, cancel)
    matches = find_zip_content_matches(stable_records, cancel)
    check_cancel(cancel)
    return ScanResult(
        created_utc=datetime.now(timezone.utc),
        folders=labels,
        inventory=tuple(stable_records),
        exact_duplicates=duplicates,
        zip_content_matches=matches,
        issues=tuple(issues),
    )
