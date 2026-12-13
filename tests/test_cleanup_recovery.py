import fcntl
import json
import mmap
import os
import signal
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

from core import macos_files
from core.cleanup_safety import STAGING_PREFIX, _metadata
from core.errors import FileChangedError
from core.macos_trash import move_reference_to_trash
from core.scanner import scan_folders
from models.cleanup import CleanupItem, CleanupPlan, CleanupStatus
from models.recovery import CleanupPhase, RecoveryState
from services.cleanup_journal import CleanupJournal, JournalError, JournalOperation, JournalSession
from services.cleanup_plan import CleanupSelection, validate_plan
from services.cleanup_service import run_cleanup
from services.recovery_service import inspect_operations, register_legacy, restore_operation
from services.trash_service import TrashMover

PAYLOAD = b"temporary duplicate contents"


def select_all(source: Path):
    report = scan_folders((source,), Event())
    selection = CleanupSelection(report)
    selection.select_extras()
    return report, selection.plan()


def attempt_fake_move(root: Path, path: Path) -> Path:
    destination = root / "fake-trash" / path.name
    path.rename(destination)
    return destination


def crash_worker(root: Path, point: str) -> None:
    def stop():
        os.kill(os.getpid(), signal.SIGKILL)

    raw_begin = JournalSession.begin
    raw_mark = JournalOperation.mark
    raw_rename = macos_files.rename_exclusive
    raw_mkdir = os.mkdir

    def begin(session, plan):
        operations = raw_begin(session, plan)
        if point == "planned":
            stop()
        return operations

    def mark(operation, phase, **kwargs):
        raw_mark(operation, phase, **kwargs)
        if phase == point or (point == "restore-intent" and phase == CleanupPhase.RESTORE):
            stop()

    def rename(source_fd, source, target_fd, target):
        raw_rename(source_fd, source, target_fd, target)
        if point in ("restore-renamed", "staging-renamed") or (
            point == "recall-renamed" and (root / "held-keeper").is_file()
            and macos_files.directory_path(target_fd).name.startswith(STAGING_PREFIX)
        ):
            stop()

    def trash(path):
        destination = attempt_fake_move(root, path)
        if point in ("recall", "recall-renamed"):
            (root / "source" / "a_keeper").rename(root / "held-keeper")
        if point == "trash-moved":
            stop()
        return destination

    def mkdir(path, *args, **kwargs):
        raw_mkdir(path, *args, **kwargs)
        if point == "mkdir" and os.fsdecode(path).startswith(STAGING_PREFIX):
            stop()

    with (
        patch.object(JournalSession, "begin", begin),
        patch.object(JournalOperation, "mark", mark),
        patch.object(macos_files, "rename_exclusive", rename),
        patch.object(os, "mkdir", mkdir),
        CleanupJournal(root / "journal").open() as session,
    ):
        if point.startswith("restore-"):
            item = inspect_operations(session, Event())[0]
            restore_operation(session, item.record.id, Event())
        else:
            report, plan = select_all(root / "source")
            run_cleanup(report, plan, TrashMover(trash), Event(), journal=session)
    raise RuntimeError(f"Crash hook did not run: {point}")


@unittest.skipUnless(sys.platform == "darwin", "Требуется macOS")
class CleanupRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="storagecleaner-recovery-tests-", dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.journal = CleanupJournal(self.root / "journal")
        self.source = self.root / "source"
        self.source.mkdir()
        (self.root / "fake-trash").mkdir()
        self.keeper = self.source / "a_keeper"
        self.target = self.source / "b_target"
        for path in (self.keeper, self.target):
            path.write_bytes(PAYLOAD)
        os.utime(self.keeper, (100, 100))

    def kill_at(self, point: str) -> None:
        process = subprocess.run(
            [sys.executable, "-B", "-W", "error", "-m", "tests.test_cleanup_recovery", str(self.root), point],
            capture_output=True, timeout=15,
        )
        self.assertEqual(process.returncode, -signal.SIGKILL, process.stderr.decode())

    def inspect(self):
        with self.journal.open() as session:
            return inspect_operations(session, Event())

    def restore(self, id: str):
        with self.journal.open() as session:
            return restore_operation(session, id, Event())

    def fake_move(self, path: Path) -> Path:
        return attempt_fake_move(self.root, path)

    @contextmanager
    def trash_record(self):
        trash = self.root / ".Trashes" / str(os.geteuid())
        trash.mkdir(parents=True, mode=0o700)

        def move(path):
            receipt = trash / path.name
            path.rename(receipt)
            return receipt

        report, plan = select_all(self.source)
        with (
            patch.object(macos_files, "volume_mount_point", return_value=self.root),
            self.journal.open() as session,
        ):
            result = run_cleanup(report, plan, TrashMover(move), Event(), journal=session)
            entry, = result.entries
            self.assertEqual(entry.status, CleanupStatus.MOVED)
            record, = session.records()
            yield session, record, entry.trash_path

    def test_confirmed_receipt_can_restore_directly_and_update_history(self) -> None:
        original = self.target.stat()
        with self.trash_record() as (session, record, receipt):
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.READY)
            self.assertTrue(item.from_trash)
            self.assertEqual(restore_operation(session, record.id, Event()), self.target)
            finished = session.get(record.id)
            self.assertEqual(finished.status, CleanupStatus.RESTORED)
            self.assertEqual(finished.trash_path, receipt)
            self.assertFalse(receipt.exists())
            self.assertEqual(self.target.stat().st_ino, original.st_ino)
            self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_manually_returned_inode_is_reconciled_without_a_second_move(self) -> None:
        with self.trash_record() as (session, record, receipt):
            receipt.rename(self.target)
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.ORIGINAL)
            self.assertEqual(item.record.status, CleanupStatus.RESTORED)
            self.assertEqual(session.get(record.id).status, CleanupStatus.RESTORED)
            with self.assertRaises(FileChangedError):
                restore_operation(session, record.id, Event())
            self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_file_returned_to_its_staging_directory_is_available_again(self) -> None:
        with self.trash_record() as (session, record, receipt):
            stage = self.target.parent / (STAGING_PREFIX + record.id)
            receipt.rename(stage / self.target.name)
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.READY)
            self.assertFalse(item.from_trash)
            self.assertEqual(restore_operation(session, record.id, Event()), self.target)
            self.assertEqual(session.get(record.id).status, CleanupStatus.RESTORED)
            self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_cleanup_refuses_to_mutate_files_when_an_existing_journal_row_is_corrupt(self) -> None:
        report, plan = select_all(self.source)
        move = Mock()
        with self.journal.open() as session:
            existing, = session.begin(plan)
            with session.connection:
                session.connection.execute("UPDATE operations SET target = ? WHERE id = ?", ("{", existing.id))
            with self.assertRaisesRegex(JournalError, "нечитаемая запись"):
                run_cleanup(report, plan, TrashMover(move), Event(), journal=session)
            self.assertEqual(session.connection.execute("SELECT count(*) FROM operations").fetchone()[0], 1)
        self.assertEqual(self.keeper.read_bytes(), PAYLOAD)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertFalse(list(self.source.glob(STAGING_PREFIX + "*")))
        move.assert_not_called()

    def test_trash_restore_reports_missing_receipt_and_refuses_symlink_ancestor(self) -> None:
        with self.trash_record() as (session, record, receipt):
            actual = receipt.parent.with_name("hold")
            receipt.parent.rename(actual)
            item, = inspect_operations(session, Event())
            self.assertIn("отсутствует", item.detail)
            receipt.parent.symlink_to(actual, target_is_directory=True)
            item, = inspect_operations(session, Event())
            self.assertIn("символической ссылкой", item.detail)
            with self.assertRaises(FileChangedError):
                restore_operation(session, record.id, Event())
            self.assertEqual((actual / receipt.name).read_bytes(), PAYLOAD)
            self.assertFalse(self.target.exists())

    def test_trash_restore_rejects_replaced_inode_and_changed_bytes(self) -> None:
        with self.trash_record() as (session, record, receipt):
            held = receipt.with_name("original-held")
            receipt.rename(held)
            receipt.write_bytes(PAYLOAD)
            with self.assertRaisesRegex(FileChangedError, "другой файл"):
                restore_operation(session, record.id, Event())
            receipt.rename(self.root / "replacement")
            held.rename(receipt)
            before = receipt.stat()
            receipt.write_bytes(b"X" + PAYLOAD[1:])
            os.utime(receipt, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaisesRegex(FileChangedError, "SHA-256"):
                restore_operation(session, record.id, Event())
            self.assertFalse(self.target.exists())
            self.assertEqual(receipt.read_bytes(), b"X" + PAYLOAD[1:])

    def test_trash_restore_exclusive_rename_protects_late_destination(self) -> None:
        with self.trash_record() as (session, record, receipt):
            rename = macos_files.rename_exclusive

            def occupy(*args):
                self.target.write_bytes(b"replacement")
                rename(*args)

            with patch.object(macos_files, "rename_exclusive", occupy), self.assertRaisesRegex(FileExistsError, "занят"):
                restore_operation(session, record.id, Event())
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.OCCUPIED)
            self.assertEqual(self.target.read_bytes(), b"replacement")
            self.assertEqual(receipt.read_bytes(), PAYLOAD)

    def test_trash_restore_reconciles_after_rename_before_journal_commit(self) -> None:
        with self.trash_record() as (session, record, receipt):
            sync = macos_files.sync_directory

            def interrupt(directory):
                sync(directory)
                raise OSError("Искусственное прерывание после rename")

            with patch.object(macos_files, "sync_directory", interrupt), self.assertRaises(OSError):
                restore_operation(session, record.id, Event())
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.ORIGINAL)
            self.assertEqual(session.get(record.id).status, CleanupStatus.RESTORED)
            self.assertFalse(receipt.exists())
            self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_crash_after_batch_plan_writes_every_row_before_mutation(self) -> None:
        other = self.source / "c_target"
        other.write_bytes(PAYLOAD)
        self.kill_at("planned")
        self.assertEqual([item.state for item in self.inspect()], [RecoveryState.NOT_STARTED] * 2)
        self.assertTrue(other.is_file())
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertFalse(list(self.source.glob(STAGING_PREFIX + "*")))

    def test_crash_before_mkdir_keeps_original(self) -> None:
        self.kill_at("preparing")
        with self.journal.open() as session:
            self.assertEqual(session.records()[0].phase, CleanupPhase.PREPARING)
        item, = self.inspect()
        self.assertEqual(item.state, RecoveryState.ORIGINAL)
        self.assertEqual(item.record.phase, CleanupPhase.FINISHED)
        self.assertEqual(item.record.status, CleanupStatus.SKIPPED)
        self.assertFalse(item.stage_path.exists())

    def test_crash_after_durable_stage_identity_before_rename(self) -> None:
        self.kill_at("staging")
        with self.journal.open() as session:
            self.assertEqual(session.records()[0].phase, CleanupPhase.STAGING)
        item, = self.inspect()
        self.assertEqual(item.state, RecoveryState.ORIGINAL)
        self.assertEqual(item.record.phase, CleanupPhase.FINISHED)
        self.assertEqual(item.record.status, CleanupStatus.SKIPPED)
        self.assertTrue(item.stage_path.is_dir())
        self.assertEqual(list(item.stage_path.iterdir()), [])

    def test_crash_after_mkdir_before_recording_directory_identity(self) -> None:
        self.kill_at("mkdir")
        item, = self.inspect()
        self.assertEqual(item.record.phase, CleanupPhase.PREPARING)
        self.assertEqual(item.state, RecoveryState.UNKNOWN)
        self.assertIsNone(item.record.stage_identity)
        self.assertEqual(list(item.stage_path.iterdir()), [])
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_crash_immediately_after_stage_rename_is_recoverable(self) -> None:
        self.kill_at("staging-renamed")
        item, = self.inspect()
        self.assertEqual(item.record.phase, CleanupPhase.STAGING)
        self.assertEqual(item.state, RecoveryState.READY)
        self.assertFalse(self.target.exists())
        inode = (item.stage_path / self.target.name).stat().st_ino
        self.assertEqual(self.restore(item.record.id), self.target)
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_crash_after_staged_checkpoint_leaves_verified_copy(self) -> None:
        self.kill_at("staged")
        item, = self.inspect()
        self.assertEqual(item.record.phase, CleanupPhase.STAGED)
        self.assertEqual(item.state, RecoveryState.READY)
        self.assertFalse(self.target.exists())

    def test_crash_before_trash_keeps_staged_file(self) -> None:
        self.kill_at("trash")
        item, = self.inspect()
        self.assertEqual(item.record.phase, CleanupPhase.TRASH)
        self.assertEqual(item.state, RecoveryState.READY)
        self.assertFalse(list((self.root / "fake-trash").iterdir()))

    def test_crash_after_trash_before_receipt_is_not_counted_as_moved(self) -> None:
        self.kill_at("trash-moved")
        item, = self.inspect()
        self.assertEqual(item.state, RecoveryState.UNKNOWN)
        self.assertEqual(item.record.phase, CleanupPhase.TRASH)
        self.assertIsNone(item.record.status)
        self.assertIsNone(item.record.trash_path)
        self.assertEqual((self.root / "fake-trash" / self.target.name).read_bytes(), PAYLOAD)

    def test_crash_after_receipt_does_not_repeat_trash(self) -> None:
        self.kill_at("receipt")
        for _ in range(2):
            item, = self.inspect()
            self.assertEqual(item.state, RecoveryState.UNKNOWN)
            self.assertEqual(item.record.phase, CleanupPhase.RECEIPT)
            self.assertEqual(item.record.trash_path, self.root / "fake-trash" / self.target.name)
            self.assertIsNone(item.record.status)
        self.assertFalse(self.target.exists())

    def test_crash_between_two_transfers_keeps_commit_and_pending_row(self) -> None:
        remaining = self.source / "c_target"
        remaining.write_bytes(PAYLOAD)
        self.kill_at("finished")
        moved, later = self.inspect()
        self.assertEqual(moved.state, RecoveryState.COMPLETED)
        self.assertEqual(moved.record.status, CleanupStatus.MOVED)
        self.assertEqual(later.state, RecoveryState.NOT_STARTED)
        self.assertTrue(remaining.exists())
        self.assertTrue(self.keeper.exists())

    def test_crash_after_restore_rename_is_not_replayed(self) -> None:
        self.kill_at("staging-renamed")
        self.kill_at("restore-renamed")
        with self.journal.open() as session:
            self.assertEqual(session.records()[0].phase, CleanupPhase.RESTORE)
        recovered, = self.inspect()
        self.assertEqual(recovered.record.phase, CleanupPhase.FINISHED)
        self.assertEqual(recovered.record.status, CleanupStatus.RESTORED)
        self.assertEqual(recovered.state, RecoveryState.ORIGINAL)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        with self.assertRaises(FileChangedError):
            self.restore(recovered.record.id)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_receipt_reused_after_manual_restore_is_ready_once(self) -> None:
        with self.trash_record() as (session, old, receipt):
            receipt.rename(self.target)
            report, plan = select_all(self.source)

            def reuse(path):
                path.rename(receipt)
                return receipt

            run_cleanup(report, plan, TrashMover(reuse), Event(), journal=session)
            fresh, stale = inspect_operations(session, Event())
            self.assertNotEqual(fresh.record.id, old.id)
            self.assertEqual(fresh.state, RecoveryState.READY)
            self.assertEqual(stale.record.id, old.id)
            self.assertEqual(stale.state, RecoveryState.SHADOWED)
            self.assertEqual(restore_operation(session, fresh.record.id, Event()), self.target)
            self.assertEqual(self.target.read_bytes(), PAYLOAD)
            self.assertFalse(any(item.state == RecoveryState.READY for item in inspect_operations(session, Event())))

    @contextmanager
    def receipt_reused_across_directories(self):
        destination = self.root / "second"
        destination.mkdir()
        current = destination / self.target.name
        retained = destination / self.keeper.name
        retained.write_bytes(PAYLOAD)
        os.utime(retained, (100, 100))
        with self.trash_record() as (session, old, receipt):
            receipt.rename(current)
            report, plan = select_all(destination)

            def reuse(path):
                path.rename(receipt)
                return receipt

            entry, = run_cleanup(report, plan, TrashMover(reuse), Event(), journal=session).entries
            self.assertEqual(entry.status, CleanupStatus.MOVED)
            fresh, stale = session.records()
            self.assertEqual(stale.id, old.id)
            self.assertEqual(fresh.target.path, current)
            self.assertEqual(fresh.target.fingerprint.identity, stale.target.fingerprint.identity)
            self.assertEqual(fresh.trash_path, stale.trash_path)
            current.write_bytes(b"occupied")
            yield session, fresh, stale, current, receipt

    def test_occupied_latest_destination_never_exposes_previous_receipt(self) -> None:
        with self.receipt_reused_across_directories() as (session, fresh, stale, current, receipt):
            items = {item.record.id: item for item in inspect_operations(session, Event())}
            self.assertEqual(items[fresh.id].state, RecoveryState.OCCUPIED)
            self.assertEqual(items[stale.id].state, RecoveryState.SHADOWED)
            self.assertEqual(current.read_bytes(), b"occupied")
            self.assertEqual(receipt.read_bytes(), PAYLOAD)
            self.assertFalse(self.target.exists())

    def test_direct_restore_refuses_stale_receipt_even_with_latest_destination_occupied(self) -> None:
        with self.receipt_reused_across_directories() as (session, fresh, stale, current, receipt):
            identity = receipt.stat().st_ino
            with self.assertRaisesRegex(FileChangedError, "более новая запись"):
                restore_operation(session, stale.id, Event())
            with self.assertRaises(FileExistsError):
                restore_operation(session, fresh.id, Event())
            self.assertEqual(current.read_bytes(), b"occupied")
            self.assertEqual(receipt.stat().st_ino, identity)
            self.assertFalse(self.target.exists())
            current.unlink()
            with self.assertRaises(FileChangedError):
                restore_operation(session, stale.id, Event())
            self.assertEqual(restore_operation(session, fresh.id, Event()), current)
            self.assertEqual(current.stat().st_ino, identity)
            self.assertEqual(current.read_bytes(), PAYLOAD)
            self.assertFalse(self.target.exists())

    def test_receipt_priority_survives_wall_clock_moving_backwards(self) -> None:
        with self.receipt_reused_across_directories() as (session, fresh, stale, _, receipt):
            with session.connection:
                session.connection.execute("UPDATE operations SET created = ? WHERE id = ?", ("2000-01-01", fresh.id))
            items = inspect_operations(session, Event())
            self.assertEqual([(item.record.id, item.state) for item in items], [
                (fresh.id, RecoveryState.OCCUPIED), (stale.id, RecoveryState.SHADOWED),
            ])
            with self.assertRaises(FileChangedError):
                restore_operation(session, stale.id, Event())
            self.assertTrue(receipt.is_file())

    def test_interrupted_latest_transfer_without_receipt_still_blocks_stale_restore(self) -> None:
        with self.receipt_reused_across_directories() as (session, fresh, stale, current, receipt):
            with session.connection:
                session.connection.execute(
                    "UPDATE operations SET phase = ?, status = NULL, trash_path = NULL WHERE id = ?",
                    (CleanupPhase.TRASH, fresh.id),
                )
            current.unlink()
            items = {item.record.id: item for item in inspect_operations(session, Event())}
            self.assertEqual(items[fresh.id].state, RecoveryState.UNKNOWN)
            self.assertEqual(items[stale.id].state, RecoveryState.SHADOWED)
            with self.assertRaises(FileChangedError):
                restore_operation(session, stale.id, Event())
            self.assertEqual(receipt.read_bytes(), PAYLOAD)
            self.assertFalse(self.target.exists())

    def test_distinct_files_with_the_same_destination_remain_available(self) -> None:
        with self.trash_record() as (session, old, receipt):
            other_receipt = receipt.with_name("another")
            self.target.write_bytes(PAYLOAD)
            report, plan = select_all(self.source)

            def move(path):
                path.rename(other_receipt)
                return other_receipt

            entry, = run_cleanup(report, plan, TrashMover(move), Event(), journal=session).entries
            self.assertEqual(entry.status, CleanupStatus.MOVED)
            fresh, previous = inspect_operations(session, Event())
            self.assertEqual(previous.record.id, old.id)
            self.assertNotEqual(fresh.record.target.fingerprint.identity, previous.record.target.fingerprint.identity)
            self.assertEqual((fresh.state, previous.state), (RecoveryState.READY, RecoveryState.READY))
            self.assertEqual(restore_operation(session, fresh.record.id, Event()), self.target)
            with self.assertRaises(FileExistsError):
                restore_operation(session, old.id, Event())
            self.assertEqual(receipt.stat().st_ino, old.target.fingerprint.inode)
            self.assertEqual(self.target.stat().st_ino, fresh.record.target.fingerprint.inode)

    def test_verified_trash_receipt_is_recoverable_before_final_commit(self) -> None:
        with self.trash_record() as (session, record, receipt):
            with session.connection:
                session.connection.execute(
                    "UPDATE operations SET phase = ?, status = NULL WHERE id = ?",
                    (CleanupPhase.RECEIPT, record.id),
                )
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.READY)
            self.assertTrue(item.from_trash)
            self.assertEqual(restore_operation(session, record.id, Event()), self.target)
            self.assertEqual(session.get(record.id).status, CleanupStatus.RESTORED)
            self.assertFalse(receipt.exists())

    def test_crash_before_restore_rename_leaves_copy_available(self) -> None:
        self.kill_at("staging-renamed")
        self.kill_at("restore-intent")
        recovered, = self.inspect()
        self.assertEqual(recovered.record.phase, CleanupPhase.RESTORE)
        self.assertEqual(recovered.state, RecoveryState.READY)
        self.restore(recovered.record.id)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_crash_before_return_from_trash_preserves_receipt(self) -> None:
        self.kill_at("recall")
        reviewed, = self.inspect()
        self.assertEqual(reviewed.record.phase, CleanupPhase.RECALL)
        self.assertEqual(reviewed.state, RecoveryState.UNKNOWN)
        self.assertEqual(reviewed.record.trash_path.read_bytes(), PAYLOAD)

    def test_crash_after_return_from_trash_can_restore_stage(self) -> None:
        self.kill_at("recall-renamed")
        reviewed, = self.inspect()
        self.assertEqual(reviewed.record.phase, CleanupPhase.RECALL)
        self.assertEqual(reviewed.state, RecoveryState.READY)
        self.restore(reviewed.record.id)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_existing_destination_or_symlink_is_never_overwritten(self) -> None:
        self.kill_at("staging-renamed")
        pending, = self.inspect()
        safety = self.root / "existing-bystander"
        safety.write_bytes(b"untouched")
        self.target.symlink_to(safety)
        collision, = self.inspect()
        self.assertEqual(collision.state, RecoveryState.OCCUPIED)
        with self.assertRaises(FileExistsError):
            self.restore(pending.record.id)
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(safety.read_bytes(), b"untouched")
        self.assertEqual((pending.stage_path / self.target.name).read_bytes(), PAYLOAD)

    def test_destination_created_between_check_and_rename_wins(self) -> None:
        self.kill_at("staging-renamed")
        item, = self.inspect()
        raw_rename = macos_files.rename_exclusive

        def create_then_rename(*args):
            self.target.write_bytes(b"concurrent")
            raw_rename(*args)

        with patch.object(macos_files, "rename_exclusive", create_then_rename), self.assertRaises(FileExistsError):
            self.restore(item.record.id)
        self.assertEqual(self.target.read_bytes(), b"concurrent")
        self.assertEqual((item.stage_path / self.target.name).read_bytes(), PAYLOAD)

    def test_restore_keeps_recovery_folder_with_unrelated_contents(self) -> None:
        self.kill_at("staging-renamed")
        item, = self.inspect()
        personal = item.stage_path / "unrelated-sample"
        personal.write_bytes(b"must remain")
        self.restore(item.record.id)
        self.assertTrue(item.stage_path.is_dir())
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertEqual(personal.read_bytes(), b"must remain")

    def test_legacy_orphan_can_be_imported_without_removing_adjacent_files(self) -> None:
        folder = self.source / (STAGING_PREFIX + uuid4().hex)
        folder.mkdir(mode=0o700)
        saved = folder / "old-copy"
        saved.write_bytes(PAYLOAD)
        personal = folder / "unrelated"
        personal.write_bytes(b"untouched")
        with self.journal.open() as session:
            id = register_legacy(session, saved, Event())
            self.assertEqual(restore_operation(session, id, Event()), self.source / saved.name)
        self.assertEqual((self.source / saved.name).read_bytes(), PAYLOAD)
        self.assertEqual(personal.read_bytes(), b"untouched")
        self.assertEqual(self.inspect()[0].record.status, CleanupStatus.RESTORED)

    def test_remapped_device_number_recovery_uses_the_volume_uuid(self) -> None:
        self.kill_at("staging-renamed")
        with self.journal.open() as session:
            row = session.connection.execute("SELECT id, target, stage_identity FROM operations").fetchone()
            payload = json.loads(row["target"])
            fingerprint = payload["fingerprint"]
            fingerprint["device"] += 5000
            for identity in payload["cleanup"]["parents"]:
                identity["device"] += 5000
            identity = json.loads(row["stage_identity"])
            identity["device"] += 5000
            with session.connection:
                session.connection.execute(
                    "UPDATE operations SET target = ?, stage_identity = ? WHERE id = ?",
                    (json.dumps(payload), json.dumps(identity), row["id"]),
                )
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.READY)
            restore_operation(session, item.record.id, Event())
        self.assertEqual(self.target.read_bytes(), PAYLOAD)

    def test_different_volume_uuid_refuses_recovery(self) -> None:
        self.kill_at("staging-renamed")
        with self.journal.open() as session:
            row = session.connection.execute("SELECT id, target FROM operations").fetchone()
            payload = json.loads(row["target"])
            payload["cleanup"]["directory_volumes"][-1] = uuid4().hex
            with session.connection:
                session.connection.execute(
                    "UPDATE operations SET target = ? WHERE id = ?", (json.dumps(payload), row["id"]),
                )
            item, = inspect_operations(session, Event())
            self.assertEqual(item.state, RecoveryState.UNKNOWN)
            with self.assertRaises(FileChangedError):
                restore_operation(session, item.record.id, Event())
        self.assertFalse(self.target.exists())
        self.assertEqual((item.stage_path / self.target.name).read_bytes(), PAYLOAD)

    def test_restore_refuses_staged_replacement_and_stage_symlink(self) -> None:
        self.kill_at("staging-renamed")
        item, = self.inspect()
        moved_stage = item.stage_path.with_name("old-stage")
        item.stage_path.rename(moved_stage)
        item.stage_path.symlink_to(moved_stage, target_is_directory=True)
        changed, = self.inspect()
        self.assertEqual(changed.state, RecoveryState.UNKNOWN)
        with self.assertRaises(OSError):
            self.restore(item.record.id)
        self.assertFalse(self.target.exists())
        self.assertEqual((moved_stage / self.target.name).read_bytes(), PAYLOAD)

    def test_second_cleanup_or_recovery_process_cannot_take_active_lease(self) -> None:
        with self.journal.open():
            command = (
                "from pathlib import Path; import sys; "
                "from services.cleanup_journal import CleanupJournal; "
                "CleanupJournal(Path(sys.argv[1])).open().__enter__()"
            )
            process = subprocess.run(
                [sys.executable, "-B", "-c", command, str(self.journal.path)],
                capture_output=True, timeout=10,
            )
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Журнал занят", process.stderr.decode())
        self.assertEqual(self.inspect(), ())

    def test_unavailable_journal_blocks_before_rename_and_stops_batch(self) -> None:
        other = self.source / "c_other"
        other.write_bytes(PAYLOAD)
        report, plan = select_all(self.source)
        marker = JournalOperation.mark
        backend = Mock()

        def fail_stage_write(operation, phase, **kwargs):
            if phase == CleanupPhase.STAGING:
                raise JournalError("disk full")
            return marker(operation, phase, **kwargs)

        with self.journal.open() as session, patch.object(JournalOperation, "mark", fail_stage_write):
            result = run_cleanup(report, plan, TrashMover(backend), Event(), journal=session)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.FAILED, CleanupStatus.SKIPPED])
        self.assertTrue(self.target.exists())
        self.assertTrue(other.exists())
        backend.assert_not_called()

    def test_replacing_journal_ancestor_cannot_redirect_sqlite(self) -> None:
        placeholder = self.root / "other.sqlite"
        with closing(sqlite3.connect(placeholder)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (marker TEXT)")
        raw_connect = sqlite3.connect
        retained = self.root / "original-journal"

        def redirected(path, **options):
            self.journal.path.rename(retained)
            self.journal.path.mkdir(mode=0o700)
            (self.journal.path / "operations.sqlite3").symlink_to(placeholder)
            return raw_connect(path, **options)

        with patch("services.cleanup_journal.sqlite3.connect", redirected):
            with self.journal.open() as session:
                self.assertEqual(session.records(), ())
        with closing(raw_connect(placeholder)) as connection:
            tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        self.assertEqual(tables, [("unrelated",)])

    def test_journal_basename_symlink_is_rejected_before_updating_database(self) -> None:
        placeholder = self.root / "other.sqlite"
        with closing(sqlite3.connect(placeholder)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (marker TEXT)")
        raw_connect = sqlite3.connect

        def redirected(path, **options):
            name = self.journal.path / "operations.sqlite3"
            name.rename(self.journal.path / "held.sqlite")
            name.symlink_to(placeholder)
            return raw_connect(path, **options)

        with patch("services.cleanup_journal.sqlite3.connect", redirected), self.assertRaises(JournalError):
            with self.journal.open():
                self.fail("Подменённая база не может открыть сеанс")
        with closing(raw_connect(placeholder)) as connection:
            tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        self.assertEqual(tables, [("unrelated",)])

    def test_cancellation_records_moved_and_skipped_exactly_once(self) -> None:
        other = self.source / "c_target"
        other.write_bytes(PAYLOAD)
        report, plan = select_all(self.source)
        cancel = Event()

        def move(path):
            result = self.fake_move(path)
            cancel.set()
            return result

        with self.journal.open() as session:
            result = run_cleanup(report, plan, TrashMover(move), cancel, journal=session)
        self.assertEqual(result.logical_bytes, len(PAYLOAD))
        self.assertEqual(plan.logical_bytes, 2 * len(PAYLOAD))
        self.assertEqual([item.record.status for item in self.inspect()], [CleanupStatus.MOVED, CleanupStatus.SKIPPED])
        self.assertTrue(other.exists())

    def test_native_reference_rejects_replaced_stage_name_before_system_call(self) -> None:
        sibling = self.source / "held"
        original_status = self.target.lstat()
        with self.target.open("rb") as stream:
            self.target.rename(sibling)
            self.target.write_bytes(b"unrelated")
            guard = Mock(side_effect=AssertionError("The native call must not get past the identity check"))
            with self.assertRaises(FileChangedError):
                move_reference_to_trash(self.target, stream.fileno(), guard)
            guard.assert_not_called()
        self.assertEqual(sibling.stat().st_ino, original_status.st_ino)
        self.assertEqual(self.target.read_bytes(), b"unrelated")

    def test_post_move_mmap_change_recalls_only_the_verified_file(self) -> None:
        later = self.source / "c_target"
        later.write_bytes(PAYLOAD)
        with self.keeper.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapped:
            mapped[0:1] = PAYLOAD[0:1]
            os.utime(self.target, (2000000000, 2000000000))
            os.utime(later, (2000000000, 2000000000))
            report, plan = select_all(self.source)

            def move(path):
                destination = self.fake_move(path)
                mapped[0:1] = b"!"
                return destination

            with self.journal.open() as session:
                result = run_cleanup(report, plan, TrashMover(move), Event(), journal=session)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.SKIPPED, CleanupStatus.SKIPPED])
        self.assertEqual(result.logical_bytes, 0)
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertTrue(later.exists())
        self.assertEqual(list((self.root / "fake-trash").iterdir()), [])

    def test_post_move_target_edit_is_returned_and_stops_the_batch(self) -> None:
        later = self.source / "c_target"
        later.write_bytes(PAYLOAD)
        with self.target.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapped:
            mapped[0:1] = PAYLOAD[0:1]
            report, plan = select_all(self.source)

            def move(path):
                destination = self.fake_move(path)
                mapped[0:1] = b"!"
                return destination

            with self.journal.open() as session:
                result = run_cleanup(report, plan, TrashMover(move), Event(), journal=session)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.SKIPPED, CleanupStatus.SKIPPED])
        self.assertEqual(self.target.read_bytes(), b"!" + PAYLOAD[1:])
        self.assertEqual(self.keeper.read_bytes(), PAYLOAD)
        self.assertTrue(later.exists())

    def test_successful_transfer_preserves_recovery_directory_metadata(self) -> None:
        report, plan = select_all(self.source)
        def move(path):
            subprocess.run(
                ["/usr/bin/xattr", "-w", "org.storagecleaner.test", "preserve", str(path.parent)],
                check=True,
            )
            return self.fake_move(path)
        with self.journal.open() as session:
            result = run_cleanup(report, plan, TrashMover(move), Event(), journal=session)
        self.assertEqual(result.entries[0].status, CleanupStatus.MOVED)
        item, = self.inspect()
        value = subprocess.check_output(
            ["/usr/bin/xattr", "-p", "org.storagecleaner.test", str(item.stage_path)],
        )
        self.assertEqual(value.strip(), b"preserve")

    def test_post_move_accepts_only_the_new_macos_access_attribute(self) -> None:
        for attribute, expected in (
            (b"com.apple.ResourceFork", CleanupStatus.SKIPPED),
            (b"com.apple.macl", CleanupStatus.MOVED),
        ):
            with self.subTest(attribute=attribute):
                report, plan = select_all(self.source)
                def metadata(fd, status):
                    original = _metadata(fd, status)
                    if macos_files.directory_path(fd).parent == self.root / "fake-trash":
                        return replace(original, attributes=(*original.attributes, (attribute, "example")))
                    return original
                with (
                    self.journal.open() as session,
                    patch("core.cleanup_safety._metadata", metadata),
                ):
                    result = run_cleanup(report, plan, TrashMover(self.fake_move), Event(), journal=session)
                self.assertEqual(result.entries[0].status, expected)

    def test_active_keeper_advisory_lock_blocks_transfer(self) -> None:
        report, plan = select_all(self.source)
        backend = Mock()
        with self.keeper.open("rb") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.journal.open() as session:
                result = run_cleanup(report, plan, TrashMover(backend), Event(), journal=session)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertTrue(self.target.exists())
        backend.assert_not_called()

    def test_repeated_selection_and_inode_alias_do_not_double_count(self) -> None:
        report, plan = select_all(self.source)
        item, = plan.items
        alias = replace(item.target, path=self.source / "alias", file="alias")
        original, = report.exact_duplicates
        augmented = replace(
            report, inventory=(*report.inventory, alias),
            exact_duplicates=(replace(original, files=(*original.files, alias.file)),),
        )
        selection = CleanupSelection(augmented)
        for _ in range(3):
            selection.select_extras()
            selection.select_extras((item.target.size, item.target.sha256))
        self.assertEqual(len(selection.selected), 1)
        self.assertEqual(selection.logical_bytes, len(PAYLOAD))
        self.assertEqual(selection.logical_bytes, selection.plan().logical_bytes)
        with self.assertRaises(ValueError):
            validate_plan(augmented, CleanupPlan((item, CleanupItem(item.keeper, alias))))


if __name__ == "__main__":
    crash_worker(Path(sys.argv[1]), sys.argv[2])
