import os
import stat
import sys
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import batched, groupby
from pathlib import Path
from threading import Event

from core import macos_files
from core.archives import ArchiveLimits, zip_manifest
from core.cleanup_safety import STAGING_PREFIX, capture_evidence
from core.duplicates import find_exact_duplicates, find_zip_content_matches
from core.errors import FileChangedError, check_cancel
from core.hashing import (
    DIGEST_SAMPLE_MIN_SIZE, HardlinkDigests, files_equal, hash_file, open_directory,
    open_directory_chain, partial_hash_file, read_fingerprint_at, reject_dataless,
    validate_file,
)
from models.scan_result import (
    DirectoryIdentity,
    FileFingerprint,
    ExactDuplicateGroup,
    FileRecord,
    ScanIssue,
    ScanMode,
    ScanProgress,
    ScanResult,
    ZipManifest,
)

type ProgressCallback = Callable[[ScanProgress], None]


@dataclass(slots=True)
class _Candidate:
    path: Path
    display: str
    fingerprint: FileFingerprint
    root: Path
    parents: tuple[DirectoryIdentity, ...]
    record: FileRecord | None = None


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
            with open_directory_chain(root, chain, capture=False):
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
                with open_directory_chain(directory, parents, capture=False) as (descriptor, _):
                    identity = parents[-1].device, parents[-1].inode
                    if identity in seen_directories:
                        continue
                    seen_directories.add(identity)
                    children: list[tuple[Path, tuple[DirectoryIdentity, ...]]] = []
                    display_prefix = f"{display_directory}/"
                    with os.scandir(descriptor) as entries:
                        for entry in entries:
                            check_cancel(cancel)
                            path = directory / entry.name
                            display = display_prefix + entry.name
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
                                    reject_dataless(entry_status)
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


def _count_sizes(candidates: list[_Candidate], cancel: Event) -> Counter[int]:
    sizes: Counter[int] = Counter()
    for candidate in candidates:
        check_cancel(cancel)
        sizes[candidate.fingerprint.size] += 1
    return sizes


def _select_hash_candidates(
    candidates: list[_Candidate], sizes: Counter[int], cancel: Event,
    notify: ProgressCallback | None, issues: list[ScanIssue],
) -> tuple[set[str], set[str]]:
    first_by_sample: dict[tuple[int, bytes], str] = {}
    collisions: set[tuple[int, bytes]] = set()
    failed: set[str] = set()
    total = len(candidates)
    for index, candidate in enumerate(candidates, 1):
        check_cancel(cancel)
        size = candidate.fingerprint.size
        if size < DIGEST_SAMPLE_MIN_SIZE or sizes[size] < 2:
            continue
        if notify is not None:
            notify(ScanProgress(index, total, candidate.display, sampling=True))
        try:
            sample = partial_hash_file(candidate.path, candidate.fingerprint, cancel)
        except (OSError, ValueError) as failure:
            issues.append(ScanIssue(candidate.display, str(failure)))
            failed.add(candidate.display)
            continue
        key = size, sample
        if key in first_by_sample:
            collisions.add(key)
        else:
            first_by_sample[key] = candidate.display
    excluded: set[str] = set()
    for key, name in first_by_sample.items():
        check_cancel(cancel)
        if key not in collisions:
            excluded.add(name)
    return excluded, failed


def _read_archive(
    candidate: _Candidate, cancel: Event, limits: ArchiveLimits | None,
    issues: list[ScanIssue],
) -> ZipManifest | None:
    try:
        manifest = zip_manifest(candidate.path, candidate.fingerprint, cancel, limits)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as failure:
        validate_file(candidate.path, candidate.fingerprint)
        issues.append(ScanIssue(candidate.display, f"ZIP: {failure}"))
        return None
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
    return manifest


def _validate_inventory(
    candidates: list[_Candidate], cancel: Event, issues: list[ScanIssue],
) -> list[FileRecord]:
    stable: list[FileRecord] = []
    for parents, siblings in groupby(candidates, key=lambda candidate: candidate.parents):
        for batch in batched(siblings, 256):
            check_cancel(cancel)
            directory_path = batch[0].path.parent
            records = [candidate.record for candidate in batch if candidate.record is not None]
            if not records:
                continue
            checked: list[FileRecord] = []
            rejected: list[ScanIssue] = []
            try:
                with open_directory_chain(directory_path, parents, capture=False) as (directory, _):
                    for record in records:
                        check_cancel(cancel)
                        try:
                            if read_fingerprint_at(directory, record.path.name) != record.fingerprint:
                                raise FileChangedError("Файл изменился во время проверки")
                            checked.append(record)
                        except OSError as failure:
                            rejected.append(ScanIssue(record.file, str(failure)))
                with open_directory_chain(directory_path, parents, capture=False):
                    pass
            except OSError as failure:
                issues.extend(ScanIssue(record.file, str(failure)) for record in records)
            else:
                stable.extend(checked)
                issues.extend(rejected)
    return stable


def _verify_duplicates(
    groups: tuple[ExactDuplicateGroup, ...], records: dict[str, FileRecord],
    cancel: Event, issues: list[ScanIssue],
) -> tuple[ExactDuplicateGroup, ...]:
    verified: list[ExactDuplicateGroup] = []
    for group in groups:
        check_cancel(cancel)
        representative = records[group.files[0]]
        for index in range(1, len(group.files)):
            check_cancel(cancel)
            member = records[group.files[index]]
            try:
                if not files_equal(
                    representative.path, representative.fingerprint,
                    member.path, member.fingerprint, cancel,
                ):
                    raise FileChangedError("При одинаковом полном SHA-256 байты файлов различаются")
            except OSError as failure:
                issues.append(ScanIssue(member.file, f"Проверка группы дубликатов: {failure}"))
                break
        else:
            verified.append(group)
    return tuple(verified)


@macos_files.without_materialization()
def scan_folders(
    roots: Iterable[Path | str],
    cancel: Event,
    notify: ProgressCallback | None = None,
    archive_limits: ArchiveLimits | None = None,
    *,
    mode: ScanMode = ScanMode.FULL,
    analyze_zip: bool | None = None,
) -> ScanResult:
    check_cancel(cancel)
    mode = ScanMode(mode)
    if analyze_zip is None:
        analyze_zip = mode == ScanMode.FULL
    issues: list[ScanIssue] = []
    candidates, labels, scanned_roots = _collect_candidates(roots, cancel, issues)
    sizes: Counter[int] = Counter()
    excluded: set[str] = set()
    failed: set[str] = set()
    if mode == ScanMode.FAST:
        sizes = _count_sizes(candidates, cancel)
        excluded, failed = _select_hash_candidates(candidates, sizes, cancel, notify, issues)

    hardlinks: HardlinkDigests = {}
    total = len(candidates)
    for index, candidate in enumerate(candidates, 1):
        check_cancel(cancel)
        if notify is not None:
            notify(ScanProgress(index, total, candidate.display))
        check_cancel(cancel)
        if candidate.display in failed:
            continue
        try:
            is_zip = analyze_zip and candidate.path.suffix.casefold() == ".zip"
            fingerprint = candidate.fingerprint
            digest = None
            if is_zip or mode == ScanMode.FULL or (
                sizes[fingerprint.size] > 1 and candidate.display not in excluded
            ):
                if fingerprint.links > 1:
                    digest, fingerprint = hash_file(candidate.path, cancel, fingerprint, hardlinks=hardlinks)
                else:
                    digest, fingerprint = hash_file(candidate.path, cancel, fingerprint)
            manifest = _read_archive(candidate, cancel, archive_limits, issues) if is_zip else None
            candidate.record = FileRecord(
                candidate.path, candidate.display, digest, fingerprint, archive=manifest,
            )
        except (OSError, ValueError) as failure:
            issues.append(ScanIssue(candidate.display, str(failure)))

    records = _validate_inventory(candidates, cancel, issues)
    duplicates = find_exact_duplicates(records, cancel)
    if duplicates:
        names: set[str] = set()
        for group in duplicates:
            for name in group.files:
                check_cancel(cancel)
                names.add(name)
        lookup = {}
        for record in records:
            check_cancel(cancel)
            if record.file in names:
                lookup[record.file] = record
        duplicates = _verify_duplicates(duplicates, lookup, cancel, issues)
        if duplicates and sys.platform == "darwin":
            names.clear()
            for group in duplicates:
                for name in group.files:
                    check_cancel(cancel)
                    names.add(name)
            sources = {}
            for candidate in candidates:
                check_cancel(cancel)
                if candidate.display in names:
                    sources[candidate.display] = candidate
            for index, record in enumerate(records):
                check_cancel(cancel)
                if record.file not in names:
                    continue
                candidate = sources[record.file]
                try:
                    evidence = capture_evidence(record, candidate.root, candidate.parents)
                except (OSError, ValueError) as failure:
                    reason = failure.strerror if isinstance(failure, OSError) else None
                    records[index] = replace(record, cleanup_blocker=reason or str(failure))
                else:
                    records[index] = replace(record, cleanup=evidence)

    matches = find_zip_content_matches(records, cancel) if analyze_zip else ()
    check_cancel(cancel)
    return ScanResult(
        created_utc=datetime.now(timezone.utc),
        folders=labels,
        inventory=tuple(records),
        exact_duplicates=duplicates,
        zip_content_matches=matches,
        issues=tuple(issues),
        version="2.1" if mode == ScanMode.FAST else "2.0",
        scan_roots=scanned_roots,
        mode=mode,
        zip_analyzed=analyze_zip,
    )
