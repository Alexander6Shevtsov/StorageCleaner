import errno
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
from typing import NoReturn

from core import macos_files, scan_scope
from core.archives import ArchiveLimits, zip_manifest
from core.cleanup_safety import STAGING_PREFIX, capture_evidence
from core.duplicates import find_exact_duplicates, find_zip_content_matches
from core.errors import FileChangedError, check_cancel
from core.hashing import (
    DIGEST_SAMPLE_MIN_SIZE, SF_DATALESS, HardlinkDigests, files_equal, hash_file, open_directory,
    open_directory_chain, partial_hash_file, read_fingerprint_at,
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
    ScanRoot,
    ScanScope,
    ScanStage,
    StorageCapacity,
    ZipManifest,
)

type ProgressCallback = Callable[[ScanProgress], None]

_AUTOMATIC_EXCLUSIONS = frozenset({
    ".vol", ".trashes", ".trash", ".spotlight-v100", ".fseventsd",
    ".temporaryitems", ".documentrevisions-v100", ".mobilebackups", "backups.backupdb",
})


@dataclass(frozen=True, slots=True)
class _Directory:
    root: Path
    parents: tuple[DirectoryIdentity, ...]


class _Issues:
    def __init__(self) -> None:
        self.items: list[ScanIssue] = []
        self.skipped = 0

    def add(
        self, name: str, reason: OSError | str, *, skip: bool = False, prefix: str = "",
    ) -> None:
        kind = "skip" if skip else "error"
        if isinstance(reason, OSError):
            if isinstance(reason, PermissionError) or reason.errno in (errno.EACCES, errno.EPERM):
                kind = "access"
            elif reason.errno == errno.EDEADLK:
                kind = "skip"
                reason = "Пропущен облачный placeholder"
        self.skipped += kind == "skip"
        self.items.append(ScanIssue(name, f"{prefix}{reason}", kind))


def _root_binding(
    path: Path, label: str, expected: ScanRoot | None, mount: scan_scope.Mount | None,
    *, verify_listing: bool = False,
) -> ScanRoot:
    if ".." in path.parts:
        raise ValueError("Укажите путь к папке без переходов ..")
    if sys.platform == "darwin" and path.parts[1:2] in (("tmp",), ("var",)):
        path = Path("/private", *path.parts[1:])
    chain = expected.chain if expected else None
    with open_directory_chain(path, chain) as (descriptor, opened):
        fsid = None
        volume_uuid = ""
        if sys.platform == "darwin":
            status = macos_files.filesystem_status(descriptor)
            fsid = tuple(status.fsid)
            if status.name == b"apfs":
                volume_uuid = macos_files.volume_uuid(descriptor)
            if (expected is not None and (fsid != expected.fsid or volume_uuid != expected.volume_uuid)) or (
                mount is not None and (fsid != mount.fsid or os.fsdecode(status.mount_from) != mount.source)
            ):
                raise FileChangedError("Исходный том отключён или заменён")
            canonical = macos_files.directory_path(descriptor)
            if canonical != path:
                with open_directory_chain(canonical) as (_, canonical_chain):
                    if canonical_chain[-1] != opened[-1]:
                        raise FileChangedError("Исходная папка изменилась")
                path, opened = canonical, canonical_chain
        if verify_listing:
            with os.scandir(descriptor) as entries:
                next(entries, None)
    return ScanRoot(path, label, opened, fsid, volume_uuid)


def _collect_candidates(
    roots: Iterable[Path | str],
    cancel: Event,
    issues: _Issues,
    scope: ScanScope,
    bindings: tuple[ScanRoot, ...],
    notify: ProgressCallback | None,
) -> tuple[list[FileRecord], dict[str, _Directory], tuple[str, ...],
           tuple[ScanRoot, ...], tuple[StorageCapacity, ...]]:
    candidates: list[FileRecord] = []
    directories: dict[str, _Directory] = {}
    scanned_roots: list[ScanRoot] = []
    seen_directories: set[tuple[tuple[int, int] | None, int, int]] = set()
    mounted = scan_scope.mounts() if sys.platform == "darwin" else ()
    mount_names: dict[Path, set[str]] = {}
    for mount in mounted:
        mount_names.setdefault(mount.path.parent, set()).add(mount.path.name)
    capacities: dict[str, StorageCapacity] = {}
    if bindings:
        requested = [(item.path, item.label, item, None) for item in bindings]
    elif scope == ScanScope.FOLDERS:
        requested = [
            (path, f"Folder {index}: {path.name or path.anchor}", None, None)
            for index, selected in enumerate(roots, 1)
            for path in (Path(selected).absolute(),)
        ]
    else:
        if sys.platform != "darwin":
            raise OSError("Автоматический выбор накопителей доступен в macOS.")
        volumes = scan_scope.automatic_volumes(scope, scan_scope.discover_volumes(cancel, mounted))
        if not volumes:
            raise OSError("Подходящие подключённые накопители не найдены.")
        requested = []
        for volume in volumes:
            path = volume.mount.path
            label = "Системный том (/)" if path == Path("/") else str(path)
            requested.append((path, label, None, volume.mount))
            if volume.capacity is not None:
                capacities[volume.capacity.container_uuid] = volume.capacity

    labels = tuple(label for _, label, _, _ in requested)
    prepared = []
    for path, label, expected, mount in requested:
        check_cancel(cancel)
        try:
            binding = _root_binding(path, label, expected, mount)
            if mount is not None and mount.filesystem == "hfs":
                with open_directory_chain(binding.path, binding.chain, capture=False) as (descriptor, _):
                    try:
                        os.stat("Backups.backupdb", dir_fd=descriptor, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        issues.add(label, "Пропущен том резервных копий Time Machine", skip=True)
                        continue
            prepared.append(binding)
        except (OSError, ValueError, RuntimeError) as failure:
            issues.add(label, failure if isinstance(failure, OSError) else str(failure))
    # Ancestors take precedence over explicitly selected descendants on the same filesystem.
    prepared.sort(key=lambda binding: len(binding.path.parts))
    next_update = 0
    for binding in prepared:
        root, label, chain = binding.path, binding.label, binding.chain
        root_device = chain[-1].device
        pending = [(root, chain, label)]
        while pending:
            check_cancel(cancel)
            directory, parents, display_directory = pending.pop()
            if notify is not None and len(candidates) >= next_update:
                notify(ScanProgress(
                    0, 0, display_directory, stage=ScanStage.INVENTORY, found=len(candidates),
                    errors=len(issues.items) - issues.skipped, skipped=issues.skipped,
                ))
                next_update = len(candidates) + 256
            first_candidate = len(candidates)
            try:
                with open_directory_chain(directory, parents, capture=False) as (descriptor, _):
                    if binding.fsid is not None and tuple(macos_files.filesystem_status(descriptor).fsid) != binding.fsid:
                        issues.add(display_directory, "Пропущен переход на другой том или firmlink", skip=True)
                        continue
                    identity = binding.fsid, parents[-1].device, parents[-1].inode
                    if identity in seen_directories:
                        if directory == root:
                            scanned_roots.append(binding)
                        continue
                    children: list[tuple[Path, tuple[DirectoryIdentity, ...], str]] = []
                    location = _Directory(root, parents)
                    mounted_children = mount_names.get(directory, ())
                    with os.scandir(descriptor) as entries:
                        for entry in entries:
                            check_cancel(cancel)
                            name = entry.name
                            display = f"{display_directory}/{name}"
                            try:
                                if name in mounted_children:
                                    issues.add(display, "Пропущена отдельная точка монтирования", skip=True)
                                    continue
                                folded = name.casefold()
                                if scope != ScanScope.FOLDERS and folded in _AUTOMATIC_EXCLUSIONS:
                                    issues.add(display, "Пропущены служебные данные или резервные копии", skip=True)
                                    continue
                                status = entry.stat(follow_symlinks=False)
                                if status.st_dev != root_device:
                                    issues.add(display, "Пропущен переход на другой том", skip=True)
                                elif getattr(status, "st_flags", 0) & SF_DATALESS or folded.endswith(".icloud"):
                                    issues.add(display, "Пропущен облачный placeholder", skip=True)
                                elif stat.S_ISDIR(status.st_mode):
                                    path = directory / name
                                    if folded.startswith(STAGING_PREFIX):
                                        with open_directory(path) as recovery, os.scandir(recovery) as contents:
                                            if next(contents, None) is not None:
                                                issues.add(display, f"Проверьте папку восстановления {str(path)!r}", skip=True)
                                    else:
                                        children.append((path, (*parents, DirectoryIdentity.from_stat(status)), display))
                                elif stat.S_ISREG(status.st_mode):
                                    if display_directory not in directories:
                                        directories[display_directory] = location
                                    blocks = getattr(status, "st_blocks", -1)
                                    candidates.append(FileRecord(
                                        file=display, fingerprint=FileFingerprint.from_stat(status),
                                        directory=directory, name=name,
                                        allocated_blocks=blocks if blocks >= 0 else None, scan_root=root,
                                    ))
                                    if notify is not None and len(candidates) >= next_update:
                                        notify(ScanProgress(
                                            0, 0, display_directory, stage=ScanStage.INVENTORY,
                                            found=len(candidates), errors=len(issues.items) - issues.skipped,
                                            skipped=issues.skipped,
                                        ))
                                        next_update = len(candidates) + 256
                                else:
                                    issues.add(display, "Пропущена ссылка или специальный файл", skip=True)
                            except OSError as failure:
                                issues.add(display, failure)
                    seen_directories.add(identity)
                    pending.extend(sorted(children, key=lambda child: child[2], reverse=True))
                    if directory == root:
                        scanned_roots.append(binding)
            except OSError as failure:
                del candidates[first_candidate:]
                directories.pop(display_directory, None)
                issues.add(display_directory, failure)
    check_cancel(cancel)
    candidates.sort(key=lambda record: record.file)
    return candidates, directories, labels, tuple(scanned_roots), tuple(capacities.values())


def _count_sizes(candidates: list[FileRecord], cancel: Event) -> Counter[int]:
    sizes: Counter[int] = Counter()
    for candidate in candidates:
        check_cancel(cancel)
        sizes[candidate.size] += 1
    return sizes


def _select_hash_candidates(
    candidates: list[FileRecord], sizes: Counter[int], cancel: Event,
    notify: ProgressCallback | None, issues: _Issues,
) -> tuple[set[str], set[str]]:
    first_by_sample: dict[tuple[int, bytes], str | None] = {}
    failed: set[str] = set()
    total = len(candidates)
    for index, candidate in enumerate(candidates, 1):
        check_cancel(cancel)
        size = candidate.fingerprint.size
        if size < DIGEST_SAMPLE_MIN_SIZE or sizes[size] < 2:
            continue
        if notify is not None:
            notify(ScanProgress(
                index, total, candidate.file, sampling=True, stage=ScanStage.SAMPLING,
            ))
        try:
            sample = partial_hash_file(candidate.path, candidate.fingerprint, cancel)
        except (OSError, ValueError) as failure:
            issues.add(candidate.file, failure if isinstance(failure, OSError) else str(failure))
            failed.add(candidate.file)
            continue
        key = size, sample
        first_by_sample[key] = None if key in first_by_sample else candidate.file
    excluded: set[str] = set()
    for name in first_by_sample.values():
        check_cancel(cancel)
        if name is not None:
            excluded.add(name)
    return excluded, failed


def _read_archive(
    candidate: FileRecord, cancel: Event, limits: ArchiveLimits | None,
    issues: _Issues,
) -> ZipManifest | None:
    try:
        manifest = zip_manifest(candidate.path, candidate.fingerprint, cancel, limits)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as failure:
        validate_file(candidate.path, candidate.fingerprint)
        reason = failure if isinstance(failure, OSError) else str(failure)
        skip = isinstance(reason, str) and reason.casefold().startswith((
            "превышен лимит", "zip64 не поддерживается", "многотомные zip не поддерживаются",
            "поддерживаются только", "зашифрованный zip не поддерживается",
        ))
        issues.add(candidate.file, reason, skip=skip, prefix="ZIP: ")
        return None
    if manifest.name_ambiguities:
        ambiguity = manifest.name_ambiguities[0]
        issues.add(
            candidate.file,
            "ZIP: неоднозначная кодировка имён "
            f"({len(manifest.name_ambiguities)}). "
            f"CP437: {ambiguity.cp437_filename[:200]!r}; "
            f"UTF-8: {ambiguity.utf8_filename[:200]!r}. "
            "Сравнение содержимого исключено; "
            "полные варианты сохранены в JSON.", skip=True,
        )
    return manifest


def _validate_inventory(
    candidates: list[FileRecord], directories: dict[str, _Directory],
    failed: set[str], cancel: Event, issues: _Issues,
) -> list[FileRecord]:
    stable_count = 0
    present = (record for record in candidates if record.file not in failed) if failed else iter(candidates)
    for name, siblings in groupby(present, key=lambda record: record.file.rpartition("/")[0]):
        parents = directories[name].parents
        for batch in batched(siblings, 256):
            check_cancel(cancel)
            directory_path = batch[0].directory
            checked: list[FileRecord] = []
            try:
                with open_directory_chain(directory_path, parents, capture=False) as (directory, _):
                    for record in batch:
                        check_cancel(cancel)
                        try:
                            if read_fingerprint_at(directory, record.name) != record.fingerprint:
                                raise FileChangedError("Файл изменился во время проверки")
                            checked.append(record)
                        except OSError as failure:
                            issues.add(record.file, failure)
                with open_directory_chain(directory_path, parents, capture=False):
                    pass
            except OSError as failure:
                issues.add(name, failure)
            else:
                next_count = stable_count + len(checked)
                candidates[stable_count:next_count] = checked
                stable_count = next_count
    del candidates[stable_count:]
    return candidates


def _verify_duplicates(
    groups: tuple[ExactDuplicateGroup, ...], records: dict[str, FileRecord],
    cancel: Event, issues: _Issues,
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
                issues.add(member.file, f"Проверка группы дубликатов: {failure}")
                break
        else:
            verified.append(group)
    return tuple(verified)


def _raise_unavailable(issues: list[ScanIssue]) -> NoReturn:
    access = next((issue for issue in issues if issue.kind == "access"), None)
    if access is not None:
        raise PermissionError(f"Исходные точки сканирования недоступны. {access.file} — {access.error}")
    detail = f"{issues[0].file} — {issues[0].error}" if issues else "Том недоступен."
    raise OSError(f"Ни одна исходная точка сканирования недоступна. {detail}")


def _analyze_duplicates(
    records: list[FileRecord], directories: dict[str, _Directory],
    scope: ScanScope, cancel: Event, issues: _Issues,
) -> tuple[ExactDuplicateGroup, ...]:
    duplicates = find_exact_duplicates(records, cancel)
    if duplicates:
        members: set[str] = set()
        for group in duplicates:
            for name in group.files:
                check_cancel(cancel)
                members.add(name)
        lookup = {}
        for record in records:
            check_cancel(cancel)
            if record.file in members:
                lookup[record.file] = record
        duplicates = _verify_duplicates(duplicates, lookup, cancel, issues)
        if duplicates and sys.platform == "darwin" and scope == ScanScope.FOLDERS:
            members.clear()
            for group in duplicates:
                for name in group.files:
                    check_cancel(cancel)
                    members.add(name)
            for index, record in enumerate(records):
                check_cancel(cancel)
                if record.file not in members:
                    continue
                location = directories[record.file.rpartition("/")[0]]
                try:
                    evidence = capture_evidence(record, location.root, location.parents)
                except (OSError, ValueError) as failure:
                    reason = failure.strerror if isinstance(failure, OSError) else None
                    records[index] = replace(record, cleanup_blocker=reason or str(failure))
                else:
                    records[index] = replace(record, cleanup=evidence)
    return duplicates


@macos_files.without_materialization()
def scan_folders(
    roots: Iterable[Path | str],
    cancel: Event,
    notify: ProgressCallback | None = None,
    archive_limits: ArchiveLimits | None = None,
    *,
    mode: ScanMode | None = None,
    analyze_zip: bool | None = None,
    scope: ScanScope = ScanScope.FOLDERS,
    detailed_progress: bool = False,
    root_bindings: tuple[ScanRoot, ...] = (),
    storage_capacities: tuple[StorageCapacity, ...] = (),
) -> ScanResult:
    check_cancel(cancel)
    scope = ScanScope(scope)
    mode = ScanMode(mode) if mode is not None else (
        ScanMode.FULL if scope == ScanScope.FOLDERS else ScanMode.FAST
    )
    if analyze_zip is None:
        analyze_zip = mode == ScanMode.FULL and scope == ScanScope.FOLDERS
    issues = _Issues()
    candidates, directories, labels, scanned_roots, capacities = _collect_candidates(
        roots, cancel, issues, scope, root_bindings, notify if detailed_progress else None,
    )
    verify_roots = scope != ScanScope.FOLDERS or bool(root_bindings)
    if verify_roots and not scanned_roots:
        _raise_unavailable(issues.items)
    total = len(candidates)
    analyzed_bytes = 0
    aliases: set[tuple[int, int]] = set()

    def publish(update: ScanProgress) -> None:
        if notify is None:
            return
        if detailed_progress:
            update = replace(
                update, found=total, analyzed_bytes=analyzed_bytes,
                errors=len(issues.items) - issues.skipped, skipped=issues.skipped,
            )
        notify(update)

    sizes: Counter[int] = Counter()
    excluded: set[str] = set()
    failed: set[str] = set()
    if detailed_progress:
        publish(ScanProgress(0, total, "", stage=ScanStage.SAMPLING if mode == ScanMode.FAST else ScanStage.ANALYSIS))
    if mode == ScanMode.FAST:
        sizes = _count_sizes(candidates, cancel)
        excluded, failed = _select_hash_candidates(
            candidates, sizes, cancel, publish if notify is not None else None, issues,
        )

    hardlinks: HardlinkDigests = {}
    for index, record in enumerate(candidates, 1):
        check_cancel(cancel)
        if notify is not None and (not detailed_progress or index % 256 == 1):
            publish(ScanProgress(index, total, record.file))
        check_cancel(cancel)
        if failed and record.file in failed:
            continue
        try:
            is_zip = analyze_zip and record.suffix.casefold() == ".zip"
            fingerprint = record.fingerprint
            if is_zip or mode == ScanMode.FULL or (
                sizes[fingerprint.size] > 1 and record.file not in excluded
            ):
                path = record.path
                if fingerprint.links > 1:
                    digest, fingerprint = hash_file(path, cancel, fingerprint, hardlinks=hardlinks)
                else:
                    digest, fingerprint = hash_file(path, cancel, fingerprint)
                manifest = _read_archive(record, cancel, archive_limits, issues) if is_zip else None
                candidates[index - 1] = replace(record, sha256=digest, fingerprint=fingerprint, archive=manifest)
            if detailed_progress and (fingerprint.links == 1 or fingerprint.identity not in aliases):
                analyzed_bytes += fingerprint.size
                if fingerprint.links > 1:
                    aliases.add(fingerprint.identity)
        except (OSError, ValueError) as failure:
            issues.add(record.file, failure if isinstance(failure, OSError) else str(failure))
            failed.add(record.file)

    sizes.clear()
    excluded.clear()
    hardlinks.clear()
    if detailed_progress:
        publish(ScanProgress(total, total, "", stage=ScanStage.VERIFICATION))
    records = _validate_inventory(candidates, directories, failed, cancel, issues)
    del candidates
    failed.clear()
    available_roots = scanned_roots
    while True:
        duplicates = _analyze_duplicates(records, directories, scope, cancel, issues)
        matches = find_zip_content_matches(records, cancel) if analyze_zip else ()
        if detailed_progress:
            publish(ScanProgress(total, total, "", stage=ScanStage.VERIFICATION))
        check_cancel(cancel)
        if not verify_roots:
            break

        remaining: list[ScanRoot] = []
        first_issue = len(issues.items)
        for binding in available_roots:
            check_cancel(cancel)
            try:
                _root_binding(binding.path, binding.label, binding, None, verify_listing=True)
            except OSError as failure:
                issues.add(binding.label, failure)
            else:
                remaining.append(binding)
        check_cancel(cancel)
        if not remaining:
            _raise_unavailable(issues.items[first_issue:])
        if len(remaining) == len(available_roots):
            break

        available_roots = tuple(remaining)
        available_paths = {binding.path for binding in available_roots}
        records = [
            record for record in records
            if directories[record.file.rpartition("/")[0]].root in available_paths
        ]

    return ScanResult(
        created_utc=datetime.now(timezone.utc),
        folders=labels,
        inventory=tuple(records),
        exact_duplicates=duplicates,
        zip_content_matches=matches,
        issues=tuple(issues.items),
        version="2.1" if mode == ScanMode.FAST else "2.0",
        scan_roots=tuple(binding.path for binding in available_roots),
        mode=mode,
        zip_analyzed=analyze_zip,
        scope=scope,
        root_bindings=root_bindings or scanned_roots,
        storage_capacities=capacities or storage_capacities,
        found_count=total,
    )
