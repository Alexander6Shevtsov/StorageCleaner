import os
from collections.abc import Callable
from pathlib import Path
from threading import Event
from uuid import uuid4

from core import macos_files
from core.cleanup_safety import (
    STAGING_PREFIX, VerifiedFile, require_secure_directory, verify_staged_pair,
)
from core.errors import FileChangedError, check_cancel
from core.hashing import open_directory_chain
from models.recovery import CleanupPhase
from models.scan_result import DirectoryIdentity
from services.cleanup_journal import JournalOperation

type SystemTrash = Callable[[Path], Path | None]
type ReferenceTrash = Callable[[Path, int, Callable[[Path], None]], Path]


class RecoveryRequired(OSError):
    pass


class PairChanged(FileChangedError):
    pass


class TrashMover:
    def __init__(
        self, system_trash: SystemTrash, reference_trash: ReferenceTrash | None = None,
    ) -> None:
        self.system_trash = system_trash
        self.reference_trash = reference_trash

    def move(
        self, keeper: VerifiedFile, target: VerifiedFile, cancel: Event,
        journal: JournalOperation | None = None,
    ) -> Path | None:
        path = target.record.path
        evidence = target.record.cleanup
        if evidence is None:
            raise FileChangedError("Нет проверенных данных сканирования")
        parent = target.directory
        name = path.name
        stage_name = STAGING_PREFIX + (journal.id if journal else uuid4().hex)
        stage_path = path.parent / stage_name
        keeper.check_path()
        target.check_path()
        keeper.check_at(keeper.directory, keeper.record.path.name)
        target.check_at(parent, name)
        check_cancel(cancel)
        if journal:
            journal.mark(CleanupPhase.PREPARING)
        os.mkdir(stage_name, mode=0o700, dir_fd=parent)
        stage = None
        identity = None
        initial_attributes = ()
        try:
            stage = os.open(
                stage_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent,
            )
            status = os.fstat(stage)
            if (
                status.st_uid != os.geteuid() or status.st_mode & 0o077
                or macos_files.acl_tags(stage)
                or macos_files.volume_identity(stage) != evidence.volume
            ):
                raise FileChangedError("Промежуточный каталог недоступен для безопасной операции")
            identity = DirectoryIdentity.from_stat(status)
            if journal is None:
                initial_attributes = macos_files.attribute_hashes(stage)
            parents = (*evidence.parents, identity)
            if journal:
                macos_files.sync_directory(parent)
                journal.mark(CleanupPhase.STAGING, identity=identity)
            with open_directory_chain(stage_path, parents, require_secure_directory):
                pass
            keeper.check_path()
            retained = keeper.check_at(keeper.directory, keeper.record.path.name)
            source = target.check_at(parent, name)
            source_alias = macos_files.inode_path(target.stream.fileno()) if journal else None
            keeper.check_live_name(retained)
            target.check_live_name(source)
            if source_alias is not None and macos_files.directory_path(target.stream.fileno()) != path:
                raise FileChangedError("Проверенный файл перемещён из исходной папки")
            check_cancel(cancel)
            if source_alias is None:
                macos_files.rename_exclusive(parent, name, stage, name)
            else:
                macos_files.rename_exclusive(macos_files.AT_FDCWD, str(source_alias), stage, name)
            return self.trash_staged(keeper, target, stage, stage_path, parents, cancel, journal)
        finally:
            if stage is not None:
                try:
                    if journal is None and macos_files.attribute_hashes(stage) == initial_attributes:
                        named = os.stat(stage_name, dir_fd=parent, follow_symlinks=False)
                        if identity is not None and DirectoryIdentity.from_stat(named) == identity:
                            os.rmdir(stage_name, dir_fd=parent)
                except OSError:
                    pass
                finally:
                    os.close(stage)

    def trash_staged(
        self, keeper: VerifiedFile, target: VerifiedFile, stage: int, stage_path: Path,
        parents: tuple[DirectoryIdentity, ...], cancel: Event, journal: JournalOperation | None,
    ) -> Path | None:
        path = target.record.path
        name = path.name
        parent = target.directory
        captured = None
        try:
            captured = DirectoryIdentity.from_stat(os.stat(name, dir_fd=stage, follow_symlinks=False))
            if journal:
                macos_files.sync_directory(stage)
                macos_files.sync_directory(parent)
                journal.mark(CleanupPhase.STAGED)
                journal.mark(CleanupPhase.TRASH)
            with open_directory_chain(stage_path, parents, require_secure_directory):
                keeper.check_path()
            retained, staged = verify_staged_pair(keeper, target, stage, cancel)

            def verify_location(resolved: Path) -> None:
                if resolved != stage_path / name:
                    raise FileChangedError("Проверенный файл вышел за пределы промежуточного каталога")
                keeper.check_live_name(retained)
                with open_directory_chain(stage_path, parents) as (live_stage, _):
                    target.check_name(live_stage, name, staged)
                    if journal:
                        try:
                            os.stat(name, dir_fd=parent, follow_symlinks=False)
                        except FileNotFoundError:
                            pass
                        else:
                            raise FileChangedError("Исходный путь занят другим файлом")
                    check_cancel(cancel)

            if self.reference_trash is None:
                verify_location(stage_path / name)
                trash_path = self.system_trash(stage_path / name)
            else:
                trash_path = self.reference_trash(stage_path / name, target.stream.fileno(), verify_location)
            try:
                os.stat(name, dir_fd=stage, follow_symlinks=False)
            except FileNotFoundError:
                if journal:
                    if trash_path is None or macos_files.directory_path(target.stream.fileno()) != trash_path:
                        journal.mark(CleanupPhase.TRASH, trash_path=trash_path)
                        raise FileChangedError("Местоположение перемещённого inode не подтверждено")
                    journal.mark(CleanupPhase.RECEIPT, trash_path=trash_path)
                    macos_files.sync_directory(stage)
                    try:
                        alias = macos_files.inode_path(target.stream.fileno())
                        target.hash_at(macos_files.AT_FDCWD, str(alias), Event(), staged=True, after_trash=True)
                        keeper.hash_at(keeper.directory, keeper.record.path.name, Event())
                        retained_after = keeper.check_at(keeper.directory, keeper.record.path.name)
                        keeper.check_live_name(retained_after)
                    except (OSError, ValueError) as failure:
                        self.recall(target, stage, trash_path, journal)
                        raise PairChanged(
                            "Проверка обнаружила изменение копии во время переноса. "
                            f"Перемещённый inode возвращён из корзины. {str(failure)!r}"
                        ) from failure
                return trash_path
            raise OSError("Корзина не переместила файл")
        except Exception as failure:
            try:
                named = os.stat(name, dir_fd=stage, follow_symlinks=False)
                if captured is None or DirectoryIdentity.from_stat(named) != captured:
                    raise FileChangedError("Файл в промежуточной папке подменён")
                if journal:
                    journal.mark(CleanupPhase.RESTORE)
                    descriptor = target.stream.fileno()
                    if DirectoryIdentity.from_stat(os.fstat(descriptor)) != captured:
                        raise FileChangedError("Удерживаемый файл отличается от файла в папке восстановления")
                    source = macos_files.inode_path(descriptor)
                    if macos_files.directory_path(descriptor) != macos_files.directory_path(stage) / name:
                        raise FileChangedError("Удерживаемый файл покинул папку восстановления")
                    macos_files.rename_exclusive(macos_files.AT_FDCWD, str(source), parent, name)
                else:
                    macos_files.rename_exclusive(stage, name, parent, name)
                if journal:
                    macos_files.sync_directory(parent)
                    macos_files.sync_directory(stage)
            except OSError as restore_failure:
                try:
                    stage_path = macos_files.directory_path(stage)
                except (OSError, ValueError):
                    pass
                raise RecoveryRequired(
                    f"{str(failure)!r}. Не удалось подтвердить возврат без перезаписи. "
                    f"Проверьте промежуточный каталог {str(stage_path)!r} "
                    f"и корзину. Исходный путь: {str(path)!r}. {str(restore_failure)!r}"
                ) from restore_failure
            raise

    def recall(
        self, target: VerifiedFile, stage: int, trash_path: Path, journal: JournalOperation,
    ) -> None:
        if not trash_path.is_absolute() or ".." in trash_path.parts:
            raise FileChangedError("Невозможно проверить путь в корзине")
        journal.mark(CleanupPhase.RECALL)
        descriptor = target.stream.fileno()
        alias = macos_files.inode_path(descriptor)
        if macos_files.directory_path(descriptor) != trash_path:
            raise FileChangedError("Проверенный файл больше не находится в указанном месте корзины")
        macos_files.rename_exclusive(macos_files.AT_FDCWD, str(alias), stage, target.record.path.name)
        macos_files.sync_directory(stage)
