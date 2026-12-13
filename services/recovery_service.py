import errno
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from uuid import UUID

from core import macos_files
from core.cleanup_safety import (
    STAGING_PREFIX, VerifiedFile, _metadata, _open_regular, _stat_key,
    record_directory_volume, require_allowed_path, require_secure_directory,
)
from core.errors import FileChangedError, check_cancel
from core.hashing import open_directory_chain, stream_hash
from models.cleanup import CleanupStatus
from models.recovery import CleanupPhase, JournalRecord, RecoveryItem, RecoveryState
from models.scan_result import CleanupEvidence, DirectoryIdentity, FileFingerprint, FileRecord
from services.cleanup_journal import JournalSession

SUPERSEDED = "Для этого файла есть более новая запись восстановления."


def stage_path(record: JournalRecord) -> Path:
    return record.target.path.parent / (STAGING_PREFIX + record.id)


def legacy_destination(path: Path) -> tuple[str, Path]:
    folder = path.parent
    if not path.is_absolute() or ".." in path.parts or not folder.name.startswith(STAGING_PREFIX):
        raise FileChangedError("Выберите файл непосредственно из папки .storagecleaner-recovery-*")
    id = folder.name.removeprefix(STAGING_PREFIX)
    if len(id) != 32:
        raise FileChangedError("Имя папки восстановления не совпадает с форматом StorageCleaner")
    try:
        if UUID(hex=id).hex != id:
            raise ValueError(id)
    except ValueError as failure:
        raise FileChangedError("Имя папки восстановления не совпадает с форматом StorageCleaner") from failure
    target = folder.parent / path.name
    require_allowed_path(target, folder.parent)
    return id, target


@macos_files.without_materialization()
def register_legacy(session: JournalSession, path: Path, cancel: Event) -> str:
    id, target = legacy_destination(path)
    if session.contains(id):
        raise FileChangedError("Для этой папки уже есть запись журнала. Выберите её в списке.")
    volumes: list[str] = []
    with (
        open_directory_chain(
            path.parent, inspect=lambda path, fd, status: record_directory_volume(volumes, path, fd, status),
        ) as (directory, chain),
        _open_regular(directory, path.name) as (stream, status),
    ):
        folder = os.fstat(directory)
        if folder.st_uid != os.geteuid() or folder.st_mode & 0o077 or macos_files.acl_tags(directory):
            raise FileChangedError("Папка восстановления недоступна для безопасной проверки")
        descriptor = stream.fileno()
        identity = DirectoryIdentity.from_stat(status)
        volume = macos_files.volume_identity(descriptor)
        if macos_files.volume_uuid(descriptor) != volumes[-1] or volumes[-1] != volumes[-2]:
            raise FileChangedError("Папка восстановления находится на другом томе")
        metadata = _metadata(descriptor, status)
        digest, size = stream_hash(stream, cancel, status.st_size)
        named = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        if size != status.st_size or not _stat_key(os.fstat(descriptor)) == _stat_key(named) == _stat_key(status):
            raise FileChangedError("Файл изменился при проверке")
        evidence = CleanupEvidence(
            target.parent, chain[:-1], volume, identity.birth_ns, identity.generation,
            metadata, tuple(volumes[:-1]),
        )
        record = FileRecord(target, path.name, digest, FileFingerprint.from_stat(status), cleanup=evidence)
        session.adopt(id, record, chain[-1])
    return id


@contextmanager
def _open_stage(record: JournalRecord) -> Iterator[int]:
    evidence = record.target.cleanup
    if evidence is None or record.stage_identity is None:
        raise FileChangedError("В журнале отсутствует идентификатор промежуточного каталога")
    with open_directory_chain(
        stage_path(record), (*evidence.parents, record.stage_identity), require_secure_directory,
    ) as (directory, _):
        status = os.fstat(directory)
        if (
            status.st_uid != os.geteuid() or status.st_mode & 0o077
            or macos_files.acl_tags(directory)
            or macos_files.volume_identity(directory) != evidence.volume
            or (evidence.directory_volumes and macos_files.volume_uuid(directory) != evidence.directory_volumes[-1])
        ):
            raise FileChangedError("Проверка прав промежуточного каталога не прошла")
        yield directory


@contextmanager
def _open_origin(record: JournalRecord) -> Iterator[tuple[int, JournalRecord]]:
    target = record.target
    evidence = target.cleanup
    if evidence is None:
        raise FileChangedError("В журнале нет данных проверки")
    require_allowed_path(target.path, evidence.root)
    if not evidence.directory_volumes:
        with open_directory_chain(
            target.path.parent, evidence.parents, require_secure_directory,
        ) as (directory, _):
            yield directory, record
        return
    restored_volumes: list[str] = []
    with open_directory_chain(
        target.path.parent,
        inspect=lambda path, fd, status: record_directory_volume(restored_volumes, path, fd, status),
    ) as (directory, live):
        if (
            tuple(restored_volumes) != evidence.directory_volumes
            or len(live) != len(evidence.parents)
            or any(replace(old, device=new.device) != new for old, new in zip(evidence.parents, live))
        ):
            raise FileChangedError("Идентичность родительских папок или томов изменилась")
        evidence = replace(evidence, parents=live, volume=macos_files.volume_identity(directory))
        target = replace(target, fingerprint=replace(target.fingerprint, device=live[-1].device), cleanup=evidence)
        stage = record.stage_identity
        if stage is not None:
            stage = replace(stage, device=live[-1].device)
        yield directory, replace(record, target=target, stage_identity=stage)


def _exists(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _has_trash_receipt(record: JournalRecord) -> bool:
    return record.status == CleanupStatus.MOVED and record.phase in (
        CleanupPhase.FINISHED, CleanupPhase.RESTORE, CleanupPhase.REVIEW,
    )


def _can_check_unfinished_receipt(record: JournalRecord) -> bool:
    return record.trash_path is not None and record.phase in (
        CleanupPhase.TRASH, CleanupPhase.RECEIPT, CleanupPhase.RECALL, CleanupPhase.REVIEW,
    )


def _trash_path(record: JournalRecord, parent: int) -> Path:
    path = record.trash_path
    evidence = record.target.cleanup
    if path is None:
        raise FileChangedError("В журнале отсутствует путь, возвращённый системной корзиной.")
    if evidence is None or not evidence.directory_volumes:
        raise FileChangedError("В журнале отсутствует UUID исходного тома.")
    mount = macos_files.volume_mount_point(parent)
    trash_folders = (Path.home() / ".Trash", mount / ".Trashes" / str(os.geteuid()))
    if not path.is_absolute() or ".." in path.parts or path.parent not in trash_folders:
        raise FileChangedError("Путь из журнала не относится к корзине текущего пользователя на исходном томе.")
    return path


@contextmanager
def _open_trash(record: JournalRecord, parent: int) -> Iterator[tuple[VerifiedFile, Path]]:
    path = _trash_path(record, parent)
    flags = os.O_RDONLY | os.O_NONBLOCK | macos_files.O_NOFOLLOW_ANY
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as failure:
        raise FileChangedError("Файл отсутствует по записанному пути в корзине.") from failure
    except PermissionError as failure:
        raise FileChangedError("macOS не разрешила открыть этот файл в системной корзине.") from failure
    except OSError as failure:
        if failure.errno == errno.ELOOP:
            raise FileChangedError("Путь в корзине или сам файл заменён символической ссылкой.") from failure
        raise
    with os.fdopen(descriptor, "rb") as stream:
        evidence = record.target.cleanup
        identity = DirectoryIdentity.from_stat(os.fstat(descriptor))
        if (
            evidence is None
            or (identity.device, identity.inode) != record.target.fingerprint.identity
            or (identity.birth_ns, identity.generation) != (evidence.birth_ns, evidence.generation)
            or macos_files.directory_path(descriptor) != path
        ):
            raise FileChangedError("В корзине находится другой файл или изменилось его расположение.")
        if macos_files.volume_uuid(descriptor) != evidence.directory_volumes[-1]:
            raise FileChangedError("UUID тома файла в корзине отличается от исходного.")
        verified = VerifiedFile(record.target, parent, stream)
        yield verified, path


def _inspect_trash(record: JournalRecord, stage: Path, cancel: Event) -> RecoveryItem:
    try:
        with _open_origin(record) as (parent, live):
            name = live.target.path.name
            occupied = _exists(parent, name)
            if occupied:
                try:
                    with _open_regular(parent, name) as (stream, _):
                        VerifiedFile(live.target, parent, stream).hash_at(
                            parent, name, cancel, staged=True, after_trash=True,
                        )
                    return RecoveryItem(record, stage, RecoveryState.ORIGINAL, from_trash=True)
                except (OSError, ValueError):
                    pass
                return RecoveryItem(
                    record, stage, RecoveryState.OCCUPIED, "Освободите исходный путь вручную.", from_trash=True,
                )
            with _open_trash(live, parent) as (verified, path):
                verified.check_at(macos_files.AT_FDCWD, str(path), staged=True, after_trash=True)
            return RecoveryItem(record, stage, RecoveryState.READY, from_trash=True)
    except FileNotFoundError:
        return RecoveryItem(
            record, stage, RecoveryState.COMPLETED, "Исходная папка или том недоступны.", from_trash=True,
        )
    except (OSError, ValueError) as failure:
        return RecoveryItem(record, stage, RecoveryState.COMPLETED, str(failure), from_trash=True)


def _inspect(record: JournalRecord, cancel: Event) -> RecoveryItem:
    stage = stage_path(record)
    receipt = _inspect_trash(record, stage, cancel) if _has_trash_receipt(record) else None
    if receipt is not None and (receipt.state != RecoveryState.COMPLETED or record.stage_identity is None):
        return receipt
    if record.phase == CleanupPhase.FINISHED and receipt is None:
        return RecoveryItem(record, stage, RecoveryState.COMPLETED)
    if record.phase == CleanupPhase.PLANNED:
        return RecoveryItem(record, stage, RecoveryState.NOT_STARTED)
    target = record.target
    evidence = target.cleanup
    if evidence is None:
        return RecoveryItem(record, stage, RecoveryState.UNKNOWN, "В журнале нет данных проверки")
    try:
        with _open_origin(record) as (parent, live):
            target = live.target
            at_origin = _exists(parent, target.path.name)
            stage_exists = _exists(parent, stage.name)
            if stage_exists and record.stage_identity is None:
                return RecoveryItem(record, stage, RecoveryState.UNKNOWN, "Папка создана до фиксации её идентификатора")
            if stage_exists and record.stage_identity is not None:
                with _open_stage(live) as directory:
                    if _exists(directory, target.path.name):
                        with _open_regular(directory, target.path.name) as (stream, _):
                            verified = VerifiedFile(target, directory, stream)
                            verified.check_at(
                                directory, target.path.name, staged=True, after_trash=record.trash_path is not None,
                            )
                        state = RecoveryState.OCCUPIED if at_origin else RecoveryState.READY
                        detail = "Освободите исходный путь вручную." if at_origin else ""
                        return RecoveryItem(record, stage, state, detail)
                    if os.listdir(directory):
                        return RecoveryItem(record, stage, RecoveryState.UNKNOWN, "В папке остались другие файлы")
            if receipt is not None:
                return receipt
            if at_origin:
                with _open_regular(parent, target.path.name) as (stream, _):
                    VerifiedFile(target, parent, stream).hash_at(
                        parent, target.path.name, cancel, staged=True, after_trash=record.trash_path is not None,
                    )
                return RecoveryItem(record, stage, RecoveryState.ORIGINAL)
            if _can_check_unfinished_receipt(record):
                receipt = _inspect_trash(record, stage, cancel)
                if receipt.state == RecoveryState.READY:
                    return receipt
                return replace(receipt, state=RecoveryState.UNKNOWN)
            detail = "Исходный и промежуточный файлы недоступны. Проверьте корзину."
            return RecoveryItem(record, stage, RecoveryState.UNKNOWN, detail)
    except (OSError, ValueError) as failure:
        return receipt or RecoveryItem(record, stage, RecoveryState.UNKNOWN, repr(str(failure)))


def _recovery_source(record: JournalRecord) -> tuple[str | tuple[int, int], int, int, int] | None:
    target = record.target
    evidence = target.cleanup
    if evidence is None or (
        record.stage_identity is None and record.trash_path is None
        and record.status not in (CleanupStatus.MOVED, CleanupStatus.RESTORED)
    ):
        return None
    volume = evidence.directory_volumes[-1] if evidence.directory_volumes else evidence.volume
    return volume, target.fingerprint.inode, evidence.birth_ns, evidence.generation


@macos_files.without_materialization()
def inspect_operations(session: JournalSession, cancel: Event) -> tuple[RecoveryItem, ...]:
    items = []
    seen_sources = set()
    for record in session.records():
        check_cancel(cancel)
        source = _recovery_source(record)
        if source is not None:
            if source in seen_sources:
                items.append(RecoveryItem(record, stage_path(record), RecoveryState.SHADOWED, SUPERSEDED))
                continue
            seen_sources.add(source)
        item = _inspect(record, cancel)
        if item.state == RecoveryState.NOT_STARTED:
            session.operation(record.id).mark(
                CleanupPhase.FINISHED, status=CleanupStatus.SKIPPED,
                detail="Приложение завершилось до начала переноса.",
            )
        elif item.state == RecoveryState.ORIGINAL:
            if item.from_trash and _has_trash_receipt(record):
                detail = "Подтверждён возврат файла из корзины на исходный путь."
                status = CleanupStatus.RESTORED
            elif record.phase in (CleanupPhase.RESTORE, CleanupPhase.RECALL, CleanupPhase.REVIEW):
                detail = "После перезапуска подтверждено восстановление файла."
                status = CleanupStatus.RESTORED
            else:
                detail = "После перезапуска файл проверен на исходном месте."
                status = CleanupStatus.SKIPPED
            session.operation(record.id).mark(CleanupPhase.FINISHED, status=status, detail=detail)
        if item.state in (RecoveryState.ORIGINAL, RecoveryState.NOT_STARTED):
            item = replace(item, record=session.get(record.id))
        items.append(item)
    return tuple(items)


@macos_files.without_materialization()
def restore_operation(session: JournalSession, id: str, cancel: Event) -> Path:
    check_cancel(cancel)
    record = session.get(id)
    source = _recovery_source(record)
    if source is not None:
        for newer in session.newer_records_for_inode(id, record.target.fingerprint.inode):
            check_cancel(cancel)
            if _recovery_source(newer) == source:
                raise FileChangedError(SUPERSEDED)
    has_receipt = _has_trash_receipt(record)
    if has_receipt or _can_check_unfinished_receipt(record):
        item = _inspect(record, cancel)
        if item.from_trash and (has_receipt or item.state == RecoveryState.READY):
            return _restore_from_trash(session, record, cancel)
    target = record.target
    evidence = target.cleanup
    if evidence is None or record.stage_identity is None or (record.phase == CleanupPhase.FINISHED and not has_receipt):
        raise FileChangedError("Запись не содержит подтверждённого файла для восстановления")
    name = target.path.name
    operation = session.operation(id)
    with (
        _open_origin(record) as (parent, live),
        _open_stage(live) as directory,
        _open_regular(directory, name) as (stream, _),
    ):
        target = live.target
        evidence = target.cleanup
        if evidence is None or live.stage_identity is None:
            raise FileChangedError("Папка восстановления не подтверждена")
        if _exists(parent, name):
            raise FileExistsError("Исходный путь занят. Освободите его вручную перед восстановлением.")
        verified = VerifiedFile(target, parent, stream)
        after_trash = record.trash_path is not None
        checked = verified.hash_at(directory, name, cancel, staged=True, after_trash=after_trash)
        operation.mark(CleanupPhase.RESTORE)
        with open_directory_chain(
            stage_path(record), (*evidence.parents, live.stage_identity),
        ) as (live_stage, _):
            alias = macos_files.inode_path(stream.fileno())
            verified.check_name(live_stage, name, checked)
            if macos_files.directory_path(stream.fileno()) != stage_path(record) / name:
                raise FileChangedError("Файл перемещён из проверенной папки восстановления")
            check_cancel(cancel)
            macos_files.rename_exclusive(macos_files.AT_FDCWD, str(alias), parent, name)
        macos_files.sync_directory(parent)
        macos_files.sync_directory(directory)
        _finish_restore(session, live, verified, checked, after_trash=after_trash)
    return target.path


def _restore_from_trash(session: JournalSession, record: JournalRecord, cancel: Event) -> Path:
    target = record.target.path
    with _open_origin(record) as (parent, live):
        if _exists(parent, target.name):
            raise FileExistsError("Исходный путь занят. Файл в корзине сохранён.")
        evidence = live.target.cleanup
        if evidence is None:
            raise FileChangedError("Исходная папка не подтверждена.")
        with _open_trash(live, parent) as (verified, path):
            descriptor = verified.stream.fileno()
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as failure:
                raise FileChangedError("Файл в корзине заблокирован другим процессом.") from failure
            checked = verified.hash_at(macos_files.AT_FDCWD, str(path), cancel, staged=True, after_trash=True)
            session.operation(record.id).mark(CleanupPhase.RESTORE, status=CleanupStatus.MOVED)
            with open_directory_chain(target.parent, evidence.parents, require_secure_directory) as (destination, _):
                if macos_files.volume_uuid(destination) != evidence.directory_volumes[-1]:
                    raise FileChangedError("UUID тома назначения изменился.")
                alias = macos_files.inode_path(descriptor)
                verified.check_name(macos_files.AT_FDCWD, str(path), checked)
                if macos_files.directory_path(descriptor) != path:
                    raise FileChangedError("Файл переместился из записанного места в корзине.")
                check_cancel(cancel)
                try:
                    macos_files.rename_exclusive(macos_files.AT_FDCWD, str(alias), destination, target.name)
                except FileExistsError as failure:
                    raise FileExistsError("Исходный путь занят. Файл в корзине сохранён.") from failure
                except PermissionError as failure:
                    raise FileChangedError("macOS не разрешила перенос из корзины на исходный путь.") from failure
                macos_files.sync_directory(destination)
            _finish_restore(session, live, verified, checked, after_trash=True)
    return target


def _finish_restore(
    session: JournalSession, record: JournalRecord, verified: VerifiedFile, checked: os.stat_result,
    *, after_trash: bool,
) -> None:
    target = record.target
    evidence = target.cleanup
    if evidence is None:
        raise FileChangedError("Исходная папка не подтверждена.")
    name = target.path.name
    with open_directory_chain(target.path.parent, evidence.parents) as (live_parent, _):
        named = os.stat(name, dir_fd=live_parent, follow_symlinks=False)
        if DirectoryIdentity.from_stat(named) != DirectoryIdentity.from_stat(checked):
            raise FileChangedError("Исходный путь изменился при восстановлении")
        verified.hash_at(live_parent, name, Event(), staged=True, after_trash=after_trash)
    session.operation(record.id).mark(
        CleanupPhase.FINISHED, status=CleanupStatus.RESTORED,
        detail="Файл восстановлен на исходный путь.",
    )
