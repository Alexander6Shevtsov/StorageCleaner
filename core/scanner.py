import os
import stat
import sys
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from core import macos_files
from core.archives import ArchiveLimits, zip_manifest
from core.cleanup_safety import STAGING_PREFIX, capture_evidence
from core.duplicates import find_exact_duplicates, find_zip_content_matches
from core.errors import FileChangedError, check_cancel
from core.hashing import hash_file, open_directory, open_directory_chain, validate_file
from models.scan_result import (
    DirectoryIdentity,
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
    root: Path
    parents: tuple[DirectoryIdentity, ...]


def _collect_candidates(
    roots: Iterable[Path | str],
    cancel: Event,
    issues: list[ScanIssue],
) -> tuple[list[_Candidate], tuple[str, ...], tuple[Path, ...]]:
    candidates: list[_Candidate] = []
    labels: list[str] = []
    scanned_roots: list[Path] = []
    seen_directories: set[tuple[int, int]] = set()
    for index, selected in enumerate(roots, 1):
        check_cancel(cancel)
        root = Path(selected).absolute()
        label = f"Folder {index}: {root.name or root.anchor}"
        labels.append(label)
        try:
            if ".." in root.parts:
                raise ValueError("Укажите путь к папке без переходов ..")
            if sys.platform == "darwin" and root.parts[1:2] in (("tmp",), ("var",)):
                root = Path("/private", *root.parts[1:])
            with open_directory_chain(root) as (descriptor, chain):
                if sys.platform == "darwin":
                    root = macos_files.directory_path(descriptor)
            with open_directory_chain(root, chain):
                pass
        except (OSError, ValueError, RuntimeError) as failure:
            issues.append(ScanIssue(label, str(failure)))
            continue
        scanned_roots.append(root)
        pending = [(root, chain)]
        while pending:
            check_cancel(cancel)
            directory, parents = pending.pop()
            relative = directory.relative_to(root).as_posix()
            display_directory = (
                label if relative == "." else f"{label}/{relative}"
            )
            try:
                with open_directory(directory) as descriptor:
                    directory_status = os.fstat(descriptor)
                    identity = directory_status.st_dev, directory_status.st_ino
                    if DirectoryIdentity.from_stat(directory_status) != parents[-1]:
                        raise FileChangedError(
                            "Выбранная папка изменилась до обхода"
                        )
                    if identity in seen_directories:
                        continue
                    seen_directories.add(identity)
                    children: list[tuple[Path, tuple[DirectoryIdentity, ...]]] = []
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
                                    if entry.name.casefold().startswith(STAGING_PREFIX):
                                        with open_directory(path) as recovery:
                                            with os.scandir(recovery) as contents:
                                                if next(contents, None) is not None:
                                                    issues.append(ScanIssue(
                                                        display, f"Проверьте папку восстановления {str(path)!r}",
                                                    ))
                                    else:
                                        children.append((
                                            path, (*parents, DirectoryIdentity.from_stat(entry_status)),
                                        ))
                                elif stat.S_ISREG(entry_status.st_mode):
                                    fingerprint = FileFingerprint.from_stat(
                                        entry_status
                                    )
                                    candidates.append(
                                        _Candidate(path, display, fingerprint, root, parents)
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
    return candidates, tuple(labels), tuple(scanned_roots)


@macos_files.without_materialization()
def scan_folders(
    roots: Iterable[Path | str],
    cancel: Event,
    notify: ProgressCallback | None = None,
    archive_limits: ArchiveLimits | None = None,
) -> ScanResult:
    check_cancel(cancel)
    issues: list[ScanIssue] = []
    records: list[FileRecord] = []
    candidates, labels, scanned_roots = _collect_candidates(roots, cancel, issues)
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
    if duplicates and sys.platform == "darwin":
        duplicate_names = {name for group in duplicates for name in group.files}
        by_path = {candidate.path: candidate for candidate in candidates}
        for index, record in enumerate(stable_records):
            check_cancel(cancel)
            if record.file not in duplicate_names:
                continue
            candidate = by_path[record.path]
            try:
                evidence = capture_evidence(record, candidate.root, candidate.parents)
            except (OSError, ValueError) as failure:
                reason = failure.strerror if isinstance(failure, OSError) else None
                stable_records[index] = replace(record, cleanup_blocker=reason or str(failure))
                continue
            stable_records[index] = replace(record, cleanup=evidence)
    matches = find_zip_content_matches(stable_records, cancel)
    check_cancel(cancel)
    return ScanResult(
        created_utc=datetime.now(timezone.utc),
        folders=labels,
        inventory=tuple(stable_records),
        exact_duplicates=duplicates,
        zip_content_matches=matches,
        issues=tuple(issues),
        scan_roots=scanned_roots,
    )
