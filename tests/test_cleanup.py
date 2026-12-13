import mmap
import os
import struct
import subprocess
import sys
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from core import macos_files
from core.cleanup_safety import STAGING_PREFIX, verify_staged_pair
from core.errors import FileChangedError
from core.hashing import SF_DATALESS, reject_dataless
from core.scanner import scan_folders
from models.cleanup import CleanupItem, CleanupMode, CleanupPlan, CleanupStatus
from models.scan_result import ScanResult
from services.cleanup_plan import CleanupSelection, validate_plan
from services.cleanup_service import run_cleanup
from services.trash_service import TrashMover


class PlaceholderTests(unittest.TestCase):
    def test_dataless_flag_refuses_file_before_opening(self) -> None:
        status = Mock(st_flags=SF_DATALESS)
        with self.assertRaises(FileChangedError):
            reject_dataless(status)


@unittest.skipUnless(sys.platform == "darwin", "Очистка использует macOS и локальный APFS")
class CleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="storagecleaner-cleanup-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.trash = self.root / "fake-trash"
        self.trash.mkdir()
        self.cancel = Event()
        self.backend = Mock(side_effect=self.fake_move)

    def write(self, name: str, data: bytes = b"identical", modified: int = 100) -> Path:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(modified * 10**9, modified * 10**9))
        return path

    def set_attribute(self, path: Path, name: str, value: bytes) -> None:
        subprocess.run(["/usr/bin/xattr", "-wx", name, value.hex(), str(path)], check=True)

    def fake_move(self, path: Path) -> Path:
        self.assertTrue(path.parent.name.startswith(STAGING_PREFIX))
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        destination = self.trash / path.name
        path.rename(destination)
        return destination

    def scan(self) -> ScanResult:
        return scan_folders((self.source,), self.cancel)

    def plan_all(self) -> tuple[ScanResult, CleanupPlan]:
        report = self.scan()
        selection = CleanupSelection(report)
        selection.select_extras()
        return report, selection.plan()

    def run_plan(self, report: ScanResult, plan: CleanupPlan):
        return run_cleanup(report, plan, TrashMover(self.backend), self.cancel)

    def test_select_individual_group_and_all_with_deterministic_keeper(self) -> None:
        first = self.write("aa", modified=600)
        keeper = self.write("bb", modified=100)
        third = self.write("cc", modified=100)
        self.write("dd", b"second", modified=400)
        second_copy = self.write("ee", b"second", modified=800)
        report = self.scan()
        selection = CleanupSelection(report)
        records = {record.path: record for record in report.inventory}
        self.assertFalse(selection.set_selected(records[keeper], True))
        self.assertTrue(selection.set_selected(records[first], True))
        self.assertEqual(selection.logical_bytes, len(b"identical"))
        key = records[third].size, records[third].sha256
        selection.select_extras(key)
        self.assertEqual(set(selection.selected), {first, third})
        selection.set_keeper(records[third])
        self.assertEqual(set(selection.selected), {first})
        selection.select_extras()
        self.assertEqual(set(selection.selected), {first, keeper, second_copy})
        selection.clear()
        self.assertEqual(selection.logical_bytes, 0)
        self.assertEqual(selection.plan().items, ())
        selection.set_selected(records[first], True)
        result = self.run_plan(report, selection.plan())
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.MOVED])
        self.assertEqual(result.logical_bytes, len(b"identical"))
        self.assertFalse(first.exists())
        self.assertTrue(keeper.exists())
        self.assertTrue(third.exists())
        self.assertTrue(second_copy.exists())

    def test_bulk_moves_only_one_copy_per_pair_and_logs_all(self) -> None:
        keeper = self.write("keep")
        copies = [self.write("one"), self.write("two")]
        other = self.write("a_other", b"other")
        other_copy = self.write("b_other", b"other")
        report, plan = self.plan_all()
        notifications = []
        result = run_cleanup(report, plan, TrashMover(self.backend), self.cancel, notifications.append)
        self.assertEqual(len(result.entries), 3)
        self.assertEqual([item.current for item in notifications], [1, 2, 3])
        self.assertEqual(result.logical_bytes, 23)
        self.assertTrue(all(entry.status == CleanupStatus.MOVED for entry in result.entries))
        self.assertEqual(set(self.source.iterdir()), {keeper, other})
        self.assertEqual({path.name for path in self.trash.iterdir()}, {p.name for p in [*copies, other_copy]})

    def test_rejects_reciprocal_plan_and_duplicate_operations(self) -> None:
        self.write("keep")
        self.write("remove")
        report, plan = self.plan_all()
        chosen, = plan.items
        for items in (
            (chosen, CleanupItem(chosen.target, chosen.keeper)),
            (chosen, chosen),
        ):
            with self.subTest(items=items), self.assertRaises(ValueError):
                self.run_plan(report, CleanupPlan(items))
        self.backend.assert_not_called()

    def test_plan_cannot_use_unscanned_root(self) -> None:
        self.write("keep")
        self.write("remove")
        report, plan = self.plan_all()
        with self.assertRaises(ValueError):
            validate_plan(replace(report, scan_roots=(self.trash,)), plan)
        self.backend.assert_not_called()

    def test_file_edited_after_scan_even_with_original_mtime_and_size(self) -> None:
        self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        status = target.stat()
        target.write_bytes(b"different")
        os.utime(target, ns=(status.st_atime_ns, status.st_mtime_ns))
        result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertEqual(target.read_bytes(), b"different")
        self.backend.assert_not_called()

    def test_sha256_is_required_even_when_stat_matches(self) -> None:
        self.write("keep")
        self.write("target")
        report, plan = self.plan_all()
        with patch("core.cleanup_safety.stream_hash", return_value=("0" * 64, len(b"identical"))):
            result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertIn("SHA-256", result.entries[0].detail)
        self.backend.assert_not_called()

    def test_disappearing_keeper_preserves_remaining_copy(self) -> None:
        keeper = self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        keeper.rename(self.root / "keeper-moved")
        result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertTrue(target.exists())
        self.backend.assert_not_called()

    def test_rejects_symlink_in_selected_root_ancestry(self) -> None:
        self.write("inside/keep")
        self.write("inside/target")
        alias = self.root / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        report = scan_folders((alias / "inside",), self.cancel)
        self.assertFalse(report.scan_roots)
        self.assertFalse(report.inventory)
        self.assertTrue(report.issues)

    def test_target_inode_replacement_and_symlinks_are_rejected(self) -> None:
        self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        held = self.root / "held"
        target.rename(held)
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                if symlink:
                    target.symlink_to(held)
                else:
                    self.write("target")
                result = self.run_plan(report, plan)
                self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
                self.backend.assert_not_called()
                target.unlink()
        self.assertEqual(held.read_bytes(), b"identical")

    def test_scan_excludes_links_from_plan_and_new_hard_link_disqualifies_target(self) -> None:
        keeper = self.write("a_keep")
        target = self.write("b_target")
        hardlinked = self.write("c_linked")
        os.link(hardlinked, self.root / "hardlink")
        (self.source / "symlink").symlink_to(keeper)
        report, plan = self.plan_all()
        self.assertEqual([item.target.path for item in plan.items], [target])
        os.link(target, self.root / "new-link")
        self.assertEqual(self.run_plan(report, plan).entries[0].status, CleanupStatus.SKIPPED)
        self.backend.assert_not_called()

    def test_parent_replacement_while_staging_cannot_redirect_qfile(self) -> None:
        self.write("keep")
        target = self.write("part/target")
        report, plan = self.plan_all()
        original_parent = target.parent
        replacement = self.source / "moved"

        def rename_parent(keeper, candidate, directory, cancel):
            answer = verify_staged_pair(keeper, candidate, directory, cancel)
            original_parent.rename(replacement)
            self.write("part/target", b"unrelated")
            return answer

        with patch("services.trash_service.verify_staged_pair", rename_parent):
            result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertEqual((replacement / target.name).read_bytes(), b"identical")
        self.backend.assert_not_called()

    def test_candidate_swap_at_rename_is_restored_and_never_trashed(self) -> None:
        self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        rename = macos_files.rename_exclusive
        held = self.root / "held"

        def swap(source_fd, source, target_fd, destination):
            if not held.exists():
                target.rename(held)
                self.write("target", b"unrelated")
            return rename(source_fd, source, target_fd, destination)

        with patch("services.trash_service.macos_files.rename_exclusive", side_effect=swap):
            result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertEqual(held.read_bytes(), b"identical")
        self.backend.assert_not_called()

    def test_extended_attributes_resource_forks_and_permissions_affect_selection(self) -> None:
        keep = self.write("a_keep")
        same = self.write("b_same")
        different_attribute = self.write("c_attribute")
        different_fork = self.write("d_fork")
        different_mode = self.write("e_mode")
        for path in [keep, same, different_attribute, different_fork, different_mode]:
            self.set_attribute(path, "org.storagecleaner.test", b"value")
            self.set_attribute(path, "com.apple.ResourceFork", b"resource")
        self.set_attribute(different_attribute, "org.storagecleaner.test", b"different")
        self.set_attribute(different_fork, "com.apple.ResourceFork", b"other")
        different_mode.chmod(0o600 if keep.stat().st_mode & 0o777 != 0o600 else 0o644)
        report, plan = self.plan_all()
        self.assertEqual([item.target.path for item in plan.items], [same])
        self.set_attribute(same, "org.storagecleaner.test", b"changed after scan")
        self.assertEqual(self.run_plan(report, plan).entries[0].status, CleanupStatus.SKIPPED)
        self.backend.assert_not_called()

    def test_incompatible_oldest_copy_does_not_disable_equivalent_pair(self) -> None:
        different = self.write("oldest", modified=100)
        keeper = self.write("eligible-first", modified=200)
        copy = self.write("eligible-second", modified=300)
        self.set_attribute(different, "org.storagecleaner.test", b"distinct")
        report, plan = self.plan_all()
        item, = plan.items
        self.assertEqual((item.keeper.path, item.target.path), (keeper, copy))
        selection = CleanupSelection(report)
        self.assertEqual(selection.blockers[different], "Отличаются расширенные атрибуты")

    def test_strict_auto_selects_each_independent_variant_and_keeps_each_keeper(self) -> None:
        paths = [self.write(f"copy-{index}", modified=100 + index) for index in range(6)]
        for index, path in enumerate(paths):
            self.set_attribute(path, "org.storagecleaner.test", bytes([index // 2]))
        report, plan = self.plan_all()
        self.assertEqual({(item.keeper.path, item.target.path) for item in plan.items}, set(zip(paths[::2], paths[1::2])))
        validate_plan(report, plan)
        first = plan.items[0]
        unsafe = CleanupPlan((*plan.items, CleanupItem(first.target, first.keeper)))
        with self.assertRaises(ValueError):
            validate_plan(report, unsafe)
        selection = CleanupSelection(report)
        selection.select_extras()
        selection.set_keeper(first.target)
        selection.select_extras()
        self.assertEqual(set(selection.selected), {paths[0], paths[3], paths[5]})
        self.assertEqual(selection.logical_bytes, 3 * paths[0].stat().st_size)

    def test_content_only_relaxes_verified_last_used_metadata(self) -> None:
        plain, dated, other, fork, tagged, custom = [self.write(name, modified=100 + index) for index, name in enumerate(
            ("plain", "dated", "other", "fork", "tagged", "custom")
        )]
        self.set_attribute(dated, "com.apple.lastuseddate#PS", struct.pack("<qq", 1700000000, 0))
        self.set_attribute(other, "com.apple.lastuseddate#PS", struct.pack("<qq", 1700000001, 0))
        self.set_attribute(fork, "com.apple.ResourceFork", b"resource")
        self.set_attribute(tagged, "com.apple.metadata:_kMDItemUserTags", b"tag")
        self.set_attribute(custom, "org.storagecleaner.lastuseddate#PS", b"unknown")
        report = scan_folders((self.source,), self.cancel)
        strict = CleanupSelection(report)
        strict.select_extras()
        self.assertFalse(strict.plan().items)
        content = CleanupSelection(report, CleanupMode.CONTENT)
        content.select_extras()
        plan = content.plan()
        self.assertEqual({item.target.path for item in plan.items}, {dated, other})
        self.assertEqual({item.keeper.path for item in plan.items}, {plain})
        self.assertIn("org.storagecleaner.lastuseddate#PS", content.blocker_details[custom])
        self.assertIn("com.apple.metadata:_kMDItemUserTags", content.blocker_details[tagged])
        validate_plan(report, plan)
        with self.assertRaises(ValueError):
            validate_plan(report, replace(plan, mode=CleanupMode.STRICT))
        self.set_attribute(dated, "com.apple.lastuseddate#PS", struct.pack("<qq", 1700000002, 0))
        result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertNotIn(dated, {entry.item.target.path for entry in result.entries if entry.status == CleanupStatus.MOVED})

    def test_cleanup_rejection_keeps_concrete_cause_for_display(self) -> None:
        first = self.write("oldest", modified=100)
        keeper = self.write("eligible-first", modified=200)
        copy = self.write("eligible-second", modified=300)
        os.link(first, self.root / "hardlink")
        report, plan = self.plan_all()
        item, = plan.items
        self.assertEqual((item.keeper.path, item.target.path), (keeper, copy))
        blocked = next(record for record in report.inventory if record.path == first)
        self.assertIn("ссылка", blocked.cleanup_blocker)
        self.assertEqual(CleanupSelection(report).blockers[first], "Жёсткая ссылка")

    def test_package_system_and_cloud_paths_are_excluded(self) -> None:
        self.write("a_keep", modified=50)
        target = self.write("b_target")
        for name in (
            "Example.app/Contents/target", "Library/target", "CloudStorage/target",
            "X.pages/target", ".placeholder.icloud",
        ):
            self.write(name)
        _, plan = self.plan_all()
        self.assertEqual([item.target.path for item in plan.items], [target])

    def test_finder_bundle_bit_excludes_packages_without_known_extension(self) -> None:
        self.write("a_keep")
        target = self.write("b_target")
        package = self.write("unusual/target").parent
        finder_info = bytearray(32)
        finder_info[8:10] = (0x2000).to_bytes(2, "big")
        self.set_attribute(package, "com.apple.FinderInfo", bytes(finder_info))
        _, plan = self.plan_all()
        self.assertEqual([item.target.path for item in plan.items], [target])

    def test_extended_acl_disqualifies_candidate(self) -> None:
        self.write("a_keep")
        annotated = self.write("b_acl")
        target = self.write("c_target")
        subprocess.run(["/bin/chmod", "+a", "everyone deny write", str(annotated)], check=True)
        _, plan = self.plan_all()
        self.assertEqual([item.target.path for item in plan.items], [target])

    def test_content_equivalent_zips_with_different_bytes_are_not_eligible(self) -> None:
        for name, comment in (("one.zip", b"first"), ("two.zip", b"second")):
            with zipfile.ZipFile(self.source / name, "x") as archive:
                archive.comment = comment
                archive.writestr("payload", "example")
        report, plan = self.plan_all()
        self.assertEqual(len(report.zip_content_matches), 1)
        self.assertFalse(plan.items)
        self.backend.assert_not_called()

    def test_trash_error_and_unexpected_failure_both_restore_file(self) -> None:
        self.write("keep")
        target = self.write("target")
        for failure in (OSError("Корзина недоступна"), RuntimeError("unexpected")):
            with self.subTest(failure=failure):
                report, plan = self.plan_all()
                self.backend.side_effect = failure
                result = self.run_plan(report, plan)
                self.assertEqual(result.entries[0].status, CleanupStatus.FAILED)
                self.assertIn(str(failure), result.entries[0].detail)
                self.assertEqual(target.read_bytes(), b"identical")
                self.assertFalse(list(self.source.glob(STAGING_PREFIX + "*")))

    def test_parent_permissions_fail_before_trash(self) -> None:
        self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        self.source.chmod(0o500)
        self.addCleanup(self.source.chmod, 0o700)
        result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.FAILED)
        self.assertTrue(target.exists())
        self.backend.assert_not_called()

    def test_existing_replacement_is_never_overwritten_during_recovery(self) -> None:
        self.write("keep")
        target = self.write("target")
        remaining = self.write("z_target")
        report, plan = self.plan_all()

        def occupied(path: Path) -> Path:
            self.write(target.name, b"unrelated")
            raise PermissionError("Backend refused")

        self.backend.side_effect = occupied
        result = self.run_plan(report, plan)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.FAILED, CleanupStatus.SKIPPED])
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertTrue(remaining.exists())
        staged, = self.source.glob(STAGING_PREFIX + "*/target")
        self.assertEqual(staged.read_bytes(), b"identical")
        self.assertIn(str(staged.parent), result.entries[0].detail)
        self.assertTrue(any(STAGING_PREFIX in issue.error for issue in self.scan().issues))

    def test_cancel_after_staging_restores_pending_file(self) -> None:
        self.write("keep")
        target = self.write("target")
        report, plan = self.plan_all()
        def cancel_staged(keeper, candidate, directory, cancel):
            cancel.set()
            return verify_staged_pair(keeper, candidate, directory, cancel)

        with patch("services.trash_service.verify_staged_pair", cancel_staged):
            result = self.run_plan(report, plan)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertTrue(target.exists())
        self.backend.assert_not_called()

    def test_rehashes_keeper_during_staging_to_detect_dirty_mmap_edits(self) -> None:
        keeper = self.write("keep", modified=20)
        target = self.write("target", modified=100)
        with keeper.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapped:
            mapped[0:1] = b"i"
            os.utime(target, (2000000000, 2000000000))
            report, plan = self.plan_all()
            self.assertEqual(len(plan.items), 1)
            self.assertEqual(plan.items[0].keeper.path, keeper)

            def edit_keeper(retained, candidate, directory, cancel):
                mapped[0:1] = b"I"
                return verify_staged_pair(retained, candidate, directory, cancel)

            with patch("services.trash_service.verify_staged_pair", edit_keeper):
                result = self.run_plan(report, plan)
        self.assertEqual(result.entries[0].status, CleanupStatus.SKIPPED)
        self.assertEqual(keeper.read_bytes(), b"Identical")
        self.assertEqual(target.read_bytes(), b"identical")
        self.backend.assert_not_called()

    def test_cancellation_after_one_transfer_preserves_partial_journal(self) -> None:
        self.write("keep")
        target = self.write("target")
        remaining = self.write("z_target")
        report, plan = self.plan_all()

        def stop_after_move(path: Path) -> Path:
            destination = self.fake_move(path)
            self.cancel.set()
            return destination

        self.backend.side_effect = stop_after_move
        result = self.run_plan(report, plan)
        self.assertTrue(result.cancelled)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.MOVED, CleanupStatus.SKIPPED])
        self.assertFalse(target.exists())
        self.assertTrue(remaining.exists())
        self.assertEqual(self.backend.call_count, 1)

    def test_keeper_removed_inside_system_call_stops_remaining_moves(self) -> None:
        keeper = self.write("keep")
        self.write("target")
        remaining = self.write("z_target")
        report, plan = self.plan_all()

        def lose_keeper(path: Path) -> Path:
            keeper.rename(self.root / "renamed-keeper")
            return self.fake_move(path)

        self.backend.side_effect = lose_keeper
        result = self.run_plan(report, plan)
        self.assertEqual([entry.status for entry in result.entries], [CleanupStatus.MOVED, CleanupStatus.SKIPPED])
        self.assertIn("Восстановите", result.entries[0].detail)
        self.assertTrue(remaining.exists())
        self.assertEqual(self.backend.call_count, 1)
