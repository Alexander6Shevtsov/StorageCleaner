import fcntl
import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from core import macos_files
from core.cleanup_safety import require_secure_directory
from core.hashing import open_directory_chain
from core.errors import FileChangedError
from models.cleanup import CleanupEntry, CleanupPlan, CleanupStatus
from models.recovery import CleanupPhase, JournalRecord
from models.scan_result import CleanupEvidence, CleanupMetadata, DirectoryIdentity, FileFingerprint, FileRecord

DATABASE = "operations.sqlite3"


class JournalError(OSError):
    pass


def _encode(record: FileRecord) -> str:
    evidence = record.cleanup
    if evidence is None:
        raise JournalError("В плане нет результатов проверки файла")
    data = asdict(evidence)
    data["root"] = str(evidence.root)
    data["metadata"]["attributes"] = [(name.hex(), sha) for name, sha in evidence.metadata.attributes]
    return json.dumps({
        "path": str(record.path), "file": record.file, "sha256": record.sha256,
        "fingerprint": asdict(record.fingerprint), "cleanup": data,
    })


def _decode(payload: str) -> FileRecord:
    data = json.loads(payload)
    evidence = data.pop("cleanup")
    metadata = evidence.pop("metadata")
    metadata["attributes"] = tuple((bytes.fromhex(name), sha) for name, sha in metadata["attributes"])
    evidence["metadata"] = CleanupMetadata(**metadata)
    evidence["root"] = Path(evidence["root"])
    evidence["parents"] = tuple(DirectoryIdentity(**value) for value in evidence["parents"])
    evidence["volume"] = tuple(evidence["volume"])
    evidence["directory_volumes"] = tuple(evidence.get("directory_volumes", ()))
    return FileRecord(
        Path(data["path"]), data["file"], data["sha256"],
        FileFingerprint(**data["fingerprint"]), cleanup=CleanupEvidence(**evidence),
    )


def _require_private_file(status: os.stat_result) -> None:
    if (
        not stat.S_ISREG(status.st_mode) or status.st_uid != os.geteuid()
        or status.st_nlink != 1 or status.st_mode & 0o077
    ):
        raise JournalError("Файл журнала недоступен для безопасной записи")


class CleanupJournal:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def open(self) -> Iterator["JournalSession"]:
        entered = False
        try:
            with open_directory_chain(self.path.parent, inspect=require_secure_directory) as (parent, parents):
                try:
                    os.mkdir(self.path.name, mode=0o700, dir_fd=parent)
                    macos_files.sync_directory(parent)
                except FileExistsError:
                    pass
                named = os.stat(self.path.name, dir_fd=parent, follow_symlinks=False)
            identity = DirectoryIdentity.from_stat(named)
            with open_directory_chain(self.path, (*parents, identity)) as (directory, _):
                status = os.fstat(directory)
                if status.st_uid != os.geteuid() or status.st_mode & 0o077 or macos_files.acl_tags(directory):
                    raise JournalError("Для журнала требуется закрытая папка владельца")
                lock = os.open(".lock", os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
                try:
                    _require_private_file(os.fstat(lock))
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as failure:
                        raise JournalError("Журнал занят другим экземпляром StorageCleaner") from failure
                    for name in (DATABASE, DATABASE + "-journal", DATABASE + "-wal", DATABASE + "-shm"):
                        try:
                            _require_private_file(os.stat(name, dir_fd=directory, follow_symlinks=False))
                        except FileNotFoundError:
                            continue
                    with ExitStack() as storage:
                        database = os.open(
                            DATABASE, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory,
                        )
                        storage.callback(os.close, database)
                        initial = os.fstat(database)
                        _require_private_file(initial)
                        if macos_files.directory_path(directory) != self.path:
                            raise FileChangedError("Путь к журналу изменился")
                        location = macos_files.inode_path(directory) / DATABASE
                        connection = storage.enter_context(closing(sqlite3.connect(location.as_uri() + "?mode=rw", uri=True)))
                        connected = connection.execute("PRAGMA database_list").fetchone()
                        named = os.stat(DATABASE, dir_fd=directory, follow_symlinks=False)
                        _require_private_file(named)
                        if (
                            connected is None or connected[2] != str(location)
                            or DirectoryIdentity.from_stat(named) != DirectoryIdentity.from_stat(initial)
                        ):
                            raise JournalError("SQLite открыла файл с другой идентичностью")
                        connection.row_factory = sqlite3.Row
                        connection.execute("PRAGMA journal_mode=DELETE")
                        connection.execute("PRAGMA synchronous=EXTRA")
                        connection.execute("PRAGMA fullfsync=ON")
                        with connection:
                            connection.execute("""
                                CREATE TABLE IF NOT EXISTS operations (
                                    id TEXT PRIMARY KEY, batch TEXT NOT NULL, position INTEGER NOT NULL,
                                    created TEXT NOT NULL, target TEXT NOT NULL, keeper TEXT NOT NULL,
                                    phase TEXT NOT NULL, stage_identity TEXT, status TEXT,
                                    detail TEXT NOT NULL DEFAULT '', trash_path TEXT
                                )
                            """)
                        macos_files.sync_directory(directory)
                        entered = True
                        yield JournalSession(connection)
                finally:
                    os.close(lock)
        except (sqlite3.Error, OSError) as failure:
            if isinstance(failure, JournalError) or (entered and not isinstance(failure, sqlite3.Error)):
                raise
            raise JournalError(f"Журнал недоступен. {failure}") from failure


class JournalSession:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def begin(self, plan: CleanupPlan) -> tuple["JournalOperation", ...]:
        for row in self.connection.execute("SELECT * FROM operations"):
            _row(row)
        batch = uuid4().hex
        created = datetime.now(timezone.utc).isoformat()
        ids = tuple(uuid4().hex for _ in plan.items)
        with self.connection:
            self.connection.executemany(
                "INSERT INTO operations (id, batch, position, created, target, keeper, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (id, batch, index, created, _encode(item.target),
                     json.dumps(str(item.keeper.path)), CleanupPhase.PLANNED)
                    for index, (id, item) in enumerate(zip(ids, plan.items, strict=True))
                ),
            )
        return tuple(self.operation(id) for id in ids)

    def operation(self, id: str) -> "JournalOperation":
        return JournalOperation(self.connection, id)

    def records(self) -> tuple[JournalRecord, ...]:
        return tuple(_row(row) for row in self.connection.execute(
            "SELECT * FROM operations ORDER BY max(rowid) OVER (PARTITION BY batch) DESC, position, rowid DESC"
        ))

    def newer_records_for_inode(self, id: str, inode: int) -> Iterator[JournalRecord]:
        for row in self.connection.execute(
            "SELECT * FROM operations WHERE rowid > (SELECT rowid FROM operations WHERE id = ?) "
            "AND target -> '$.fingerprint.inode' = ?",
            (id, str(inode)),
        ):
            yield _row(row)

    def get(self, id: str) -> JournalRecord:
        row = self.connection.execute("SELECT * FROM operations WHERE id = ?", (id,)).fetchone()
        if row is None:
            raise JournalError("Запись восстановления отсутствует")
        return _row(row)

    def contains(self, id: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM operations WHERE id = ?", (id,),
        ).fetchone() is not None

    def adopt(self, id: str, target: FileRecord, identity: DirectoryIdentity) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO operations (id, batch, position, created, target, keeper, phase, stage_identity) "
                "VALUES (?, ?, 0, ?, ?, 'null', ?, ?)",
                (
                    id, uuid4().hex, datetime.now(timezone.utc).isoformat(),
                    _encode(target), CleanupPhase.STAGED, json.dumps(asdict(identity)),
                ),
            )


def _row(row: sqlite3.Row) -> JournalRecord:
    try:
        id = row["id"]
        if len(id) != 32 or UUID(hex=id).hex != id:
            raise ValueError("Недопустимый идентификатор операции")
        identity = row["stage_identity"]
        keeper = json.loads(row["keeper"])
        return JournalRecord(
            id, row["batch"], _decode(row["target"]), Path(keeper) if keeper else None,
            row["created"], CleanupPhase(row["phase"]),
            DirectoryIdentity(**json.loads(identity)) if identity else None,
            CleanupStatus(row["status"]) if row["status"] else None, row["detail"],
            Path(json.loads(row["trash_path"])) if row["trash_path"] else None,
        )
    except (ValueError, KeyError, TypeError, SyntaxError) as failure:
        raise JournalError("Обнаружена нечитаемая запись журнала") from failure


@dataclass(frozen=True, slots=True)
class JournalOperation:
    connection: sqlite3.Connection
    id: str

    def mark(
        self, phase: CleanupPhase, *, identity: DirectoryIdentity | None = None,
        trash_path: Path | None = None, detail: str | None = None,
        status: CleanupStatus | None = None,
    ) -> None:
        try:
            with self.connection:
                cursor = self.connection.execute(
                    "UPDATE operations SET phase = ?, stage_identity = coalesce(?, stage_identity), "
                    "trash_path = coalesce(?, trash_path), detail = coalesce(?, detail), "
                    "status = coalesce(?, status) WHERE id = ?",
                    (
                        phase, json.dumps(asdict(identity)) if identity else None,
                        json.dumps(str(trash_path)) if trash_path is not None else None, detail, status, self.id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise JournalError("Запись журнала исчезла")
        except sqlite3.Error as failure:
            raise JournalError(f"Запись журнала не сохранена. {failure}") from failure

    def finish(self, entry: CleanupEntry, *, review: bool = False) -> None:
        self.mark(
            CleanupPhase.REVIEW if review else CleanupPhase.FINISHED,
            status=entry.status, detail=entry.detail, trash_path=entry.trash_path,
        )
