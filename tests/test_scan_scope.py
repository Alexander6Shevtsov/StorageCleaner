import errno
import os
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import macos_files, scan_scope
from core.errors import ScanCancelled
from core.hashing import open_directory_chain
from core.scan_scope import Mount, Volume, VolumeKind, automatic_volumes, describe_volumes
from core.scanner import scan_folders
from core.storage_analysis import analyze_folders
from models.scan_result import ScanMode, ScanScope, ScanStage, StorageCapacity
from services.cleanup_plan import CleanupSelection, validate_plan
from services.report_service import report_data
from tests.support import FilesystemTestCase, synthetic_mount


class VolumeTopologyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mounted = tuple(
            Mount(Path(path), f"/dev/{device}" if device else "remote", filesystem, flags, (index, 26))
            for index, (path, device, filesystem, flags) in enumerate((
                ("/", "disk3s1s1", "apfs", macos_files.MNT_LOCAL),
                ("/System/Volumes/Data", "disk3s5", "apfs", macos_files.MNT_LOCAL | macos_files.MNT_NOBROWSE),
                ("/Volumes/Internal", "disk3s7", "apfs", macos_files.MNT_LOCAL),
                ("/Volumes/Backup", "disk5s2", "apfs", macos_files.MNT_LOCAL),
                ("/Volumes/USB", "disk5s1", "apfs", macos_files.MNT_LOCAL),
                ("/Volumes/Hidden USB", "disk5s3", "apfs", macos_files.MNT_LOCAL | macos_files.MNT_NOBROWSE),
                ("/Volumes/USB snapshot", "disk5s1s1", "apfs", macos_files.MNT_LOCAL),
                ("/Volumes/FAT", "disk4s3", "msdos", macos_files.MNT_LOCAL),
                ("/Volumes/Image", "disk7s1", "apfs", macos_files.MNT_LOCAL),
                ("/Volumes/Network", "", "smbfs", 0),
                ("/home", "", "autofs", 0),
                ("/Volumes/Other Data", "disk3s8", "apfs", macos_files.MNT_LOCAL),
            ))
        )
        self.physical = {"AllDisksAndPartitions": [
            {"DeviceIdentifier": "disk0", "Partitions": [{"DeviceIdentifier": "disk0s2"}]},
            {"DeviceIdentifier": "disk4", "Partitions": [
                {"DeviceIdentifier": "disk4s2"}, {"DeviceIdentifier": "disk4s3"},
            ]},
        ]}
        self.internal = {"WholeDisks": ["disk0"]}
        self.apfs = {"Containers": [
            self.container("int", "disk0s2", {
                "disk3s1": ["System"], "disk3s5": ["Data"], "disk3s7": [], "disk3s8": ["Data"],
            }),
            self.container("ext", "disk4s2", {"disk5s1": [], "disk5s2": ["Backup"], "disk5s3": []}),
            self.container("image", "disk6s2", {"disk7s1": []}),
        ]}
        self.groups = {"Containers": [{"VolumeGroups": [
            {"APFSVolumeGroupUUID": "active", "Volumes": [
                {"DeviceIdentifier": "disk3s1"}, {"DeviceIdentifier": "disk3s5"},
            ]},
            {"APFSVolumeGroupUUID": "inactive", "Volumes": [{"DeviceIdentifier": "disk3s8"}]},
        ]}]}

    @staticmethod
    def container(uuid: str, store: str, volumes: dict[str, list[str]]) -> dict:
        return {
            "APFSContainerUUID": uuid, "CapacityCeiling": 1000, "CapacityFree": 750,
            "PhysicalStores": [{"DeviceIdentifier": store}],
            "Volumes": [{"DeviceIdentifier": device, "Roles": roles} for device, roles in volumes.items()],
        }

    def describe(self) -> tuple[Volume, ...]:
        return describe_volumes(self.mounted, self.physical, self.internal, self.apfs, self.groups)

    def test_select_boot_group_and_internal_data_and_share_container(self) -> None:
        boot, data, internal = automatic_volumes(ScanScope.MAC, self.describe())
        self.assertEqual(boot.mount.path, Path("/"))
        self.assertEqual(boot.roles, ("System",))
        self.assertEqual(data.roles, ("Data",))
        self.assertEqual(boot.group, data.group)
        self.assertEqual(boot.capacity, data.capacity)
        self.assertEqual(data.capacity, internal.capacity)

    def test_external_physical_excludes_backups_images_snapshots_and_network(self) -> None:
        volumes = self.describe()
        self.assertEqual(
            {volume.mount.path for volume in automatic_volumes(ScanScope.EXTERNAL, volumes)},
            {Path("/Volumes/USB"), Path("/Volumes/FAT")},
        )
        by_name = {volume.mount.path.name: volume for volume in volumes}
        self.assertEqual(by_name["Hidden USB"].kind, VolumeKind.EXTERNAL)
        self.assertFalse(by_name["Hidden USB"].browsable)
        self.assertEqual(by_name["Network"].kind, VolumeKind.NETWORK)
        self.assertEqual(by_name["home"].kind, VolumeKind.VIRTUAL)
        self.assertEqual(by_name["Image"].kind, VolumeKind.VIRTUAL)
        self.assertEqual(by_name["USB snapshot"].roles, ("Snapshot",))

    def test_unknown_boot_volume_group_does_not_guess_a_data_volume(self) -> None:
        self.groups = {"Containers": []}
        with self.assertRaisesRegex(OSError, "связанный том данных"):
            automatic_volumes(ScanScope.MAC, self.describe())


class ScanScopeTests(FilesystemTestCase):
    def test_overlapping_roots_and_hardlinks_are_counted_once_by_identity(self) -> None:
        source = self.write_file("nested/a.bin", b"equal")
        os.link(source, self.root / "b.bin")
        self.write_file("elsewhere/c.bin", b"equal")
        source.with_name("cycle").symlink_to(self.root, target_is_directory=True)
        for roots in ((source.parent, self.root), (self.root, source.parent)):
            with self.subTest(roots=roots):
                report = scan_folders(roots, self.cancel, mode=ScanMode.FAST)
                self.assertEqual(report.file_count, 3)
                self.assertEqual(report.total_bytes, 15)
                self.assertEqual(report.unique_file_bytes, 10)
                self.assertEqual(report.exact_duplicates[0].distinct_file_identities, 2)
                self.assertEqual(report.issues[0].kind, "skip")

    @unittest.skipUnless(sys.platform == "darwin", "Нужны firmlinks загрузочной группы APFS")
    def test_native_data_firmlink_alias_of_synthetic_directory(self) -> None:
        data = Path("/System/Volumes/Data")
        if not (data / "private/tmp").exists():
            self.skipTest("У стартового тома нет ожидаемого пути к тестовой папке")
        with TemporaryDirectory(dir="/private/tmp") as directory:
            canonical = Path(directory)
            alias = data / canonical.relative_to("/")
            if not alias.is_dir():
                self.skipTest("Путь к тестовой папке через том данных недоступен")
            (canonical / "only.bin").write_bytes(b"synthetic")
            result = scan_folders((alias, canonical), self.cancel, mode=ScanMode.FAST)
            self.assertEqual(result.file_count, 1)
            self.assertEqual(result.unique_file_bytes, 9)
            self.assertEqual(result.issues, ())
        analysis = analyze_folders(replace(result, root_bindings=()), self.cancel)
        self.assertEqual(analysis.total.files, 1)
        self.assertEqual(len(analysis.total.children), 1)

    @unittest.skipUnless(sys.platform == "darwin", "Точки монтирования читаются через macOS")
    def test_known_mount_is_skipped_until_explicitly_selected(self) -> None:
        child = self.write_file("mount/hidden.bin", b"mounted")
        self.write_file("visible.bin")
        with patch("core.scan_scope.mounts", return_value=(synthetic_mount(child.parent),)):
            outer = scan_folders((self.root,), self.cancel)
            both = scan_folders((self.root, child.parent), self.cancel)
        self.assertEqual(outer.file_count, 1)
        self.assertIn("точка монтирования", outer.issues[0].error)
        self.assertEqual(both.file_count, 2)
        analysis = analyze_folders(replace(both, root_bindings=()), self.cancel)
        self.assertEqual({folder.path for folder in analysis.total.children}, {str(self.root), str(child.parent)})
        self.assertEqual(analysis.total.logical_bytes, both.unique_file_bytes)

    @unittest.skipUnless(sys.platform == "darwin", "Нативная проверка fsid")
    def test_firmlink_with_same_device_and_different_filesystem_is_not_descended(self) -> None:
        child = self.write_file("firmlink/hidden.bin")
        visible = self.write_file("visible.bin")
        original = macos_files.filesystem_status

        def status(descriptor: int) -> macos_files.StatFS:
            value = original(descriptor)
            if macos_files.directory_path(descriptor) == child.parent:
                value.fsid[0] += 1
            return value

        self.assertEqual(visible.stat().st_dev, child.stat().st_dev)
        with patch("core.macos_files.filesystem_status", side_effect=status):
            result = scan_folders((self.root,), self.cancel)
        self.assertEqual(tuple(record.path for record in result.inventory), (visible,))
        self.assertIn("firmlink", result.issues[0].error)
        analysis = analyze_folders(replace(result, root_bindings=()), self.cancel)
        self.assertTrue(analysis.incomplete)
        self.assertEqual(analysis.total.files, 1)

    def test_permission_failure_reports_path_and_continues(self) -> None:
        self.write_file("blocked/secret.bin")
        allowed = self.write_file("allowed.bin")

        @contextmanager
        def open_chain(path, *args, **kwargs):
            if path.name == "blocked":
                raise PermissionError(errno.EACCES, "Отказано в доступе")
            with open_directory_chain(path, *args, **kwargs) as result:
                yield result

        with patch("core.scanner.open_directory_chain", open_chain):
            result = scan_folders((self.root,), self.cancel, detailed_progress=True)
        self.assertEqual(result.inventory[0].path, allowed)
        issue, = result.issues
        self.assertTrue(issue.file.endswith("/blocked"))
        self.assertEqual(issue.kind, "access")

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_external_root_removed_mid_scan_fails_and_new_scan_can_rediscover_it(self) -> None:
        source = self.write_file("external/only.bin", b"original")
        volume = source.parent
        offline = self.root / "offline"

        def unplug(update) -> None:
            if update.stage == ScanStage.ANALYSIS and update.current == 1:
                volume.rename(offline)
                self.write_file("external/only.bin", b"replaced")

        mounted = (Volume(synthetic_mount(volume), VolumeKind.EXTERNAL),)
        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            with self.assertRaisesRegex(OSError, "исходная точка"):
                scan_folders((), self.cancel, unplug, scope=ScanScope.EXTERNAL, detailed_progress=True)
            self.assertEqual(source.read_bytes(), b"replaced")
            volume.rename(self.root / "replacement")
            offline.rename(volume)
            report = scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)

        self.assertEqual(report.mode, ScanMode.FAST)
        self.assertFalse(report.zip_analyzed)
        self.assertEqual(report.file_count, 1)
        self.assertEqual(report.inventory[0].size, len(b"original"))
        self.assertEqual(report.issues, ())

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_late_external_disconnect_keeps_verified_files_and_groups_from_other_volume(self) -> None:
        self.write_file("lost/a.bin", b"equal")
        first = self.write_file("available/b.bin", b"equal")
        second = self.write_file("available/c.bin", b"equal")
        lost = self.root / "lost"
        mounted = tuple(
            Volume(synthetic_mount(path), VolumeKind.EXTERNAL) for path in (lost, first.parent)
        )
        verifications = 0

        def unplug(update) -> None:
            nonlocal verifications
            if update.stage == ScanStage.VERIFICATION:
                verifications += 1
                if verifications == 2:
                    lost.rename(self.root / "offline")

        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            report = scan_folders((), self.cancel, unplug, scope=ScanScope.EXTERNAL, detailed_progress=True)

        self.assertEqual(report.scan_roots, (first.parent,))
        self.assertEqual(tuple(record.path for record in report.inventory), (first, second))
        group, = report.exact_duplicates
        self.assertEqual(group.files, tuple(record.file for record in report.inventory))
        self.assertTrue(any(issue.file == str(lost) for issue in report.issues))

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_empty_external_root_differs_from_root_enumeration_denial(self) -> None:
        volume = self.root / "empty"
        volume.mkdir()
        original_scandir = os.scandir

        def denied(descriptor: int):
            if macos_files.directory_path(descriptor) == volume:
                raise PermissionError(errno.EACCES, "Отказано при чтении корня")
            return original_scandir(descriptor)

        mounted = (Volume(synthetic_mount(volume), VolumeKind.EXTERNAL),)
        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            report = scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)
            self.assertEqual(report.file_count, 0)
            self.assertEqual(report.scan_roots, (volume,))
            self.assertEqual(report.issues, ())
            with patch("core.scanner.os.scandir", side_effect=denied):
                with self.assertRaisesRegex(PermissionError, "Отказано при чтении корня"):
                    scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)

            listing_started = False

            def deny_after_inventory(descriptor: int):
                nonlocal listing_started
                if macos_files.directory_path(descriptor) == volume:
                    if listing_started:
                        return denied(descriptor)
                    listing_started = True
                return original_scandir(descriptor)

            with patch("core.scanner.os.scandir", side_effect=deny_after_inventory):
                with self.assertRaisesRegex(PermissionError, "Отказано при чтении корня"):
                    scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_disconnect_and_cancel_still_cancel_the_automatic_scan(self) -> None:
        volume = self.write_file("external/only.bin").parent
        mounted = (Volume(synthetic_mount(volume), VolumeKind.EXTERNAL),)

        def stop(update) -> None:
            if update.stage == ScanStage.ANALYSIS and update.current == 1:
                volume.rename(self.root / "offline")
                self.cancel.set()

        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            with self.assertRaises(ScanCancelled):
                scan_folders((), self.cancel, stop, scope=ScanScope.EXTERNAL, detailed_progress=True)

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_automatic_scan_has_no_cleanup_evidence_even_in_previously_eligible_folder(self) -> None:
        self.write_file("a.bin", b"equal")
        self.write_file("b.bin", b"equal")
        explicit = scan_folders((self.root,), self.cancel)
        selection = CleanupSelection(explicit)
        target = next(record for record in explicit.inventory if selection.can_select(record))
        self.assertTrue(selection.set_selected(target, True))
        mounted = (Volume(synthetic_mount(self.root), VolumeKind.EXTERNAL),)
        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            report = scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertTrue(all(record.cleanup is None for record in report.inventory))
        with self.assertRaisesRegex(ValueError, "явно выбранные"):
            validate_plan(replace(explicit, scope=ScanScope.EXTERNAL), selection.plan())

    @unittest.skipUnless(sys.platform == "darwin", "Автоматические области требуют macOS")
    def test_report_lists_capacity_once_for_two_volumes_in_same_container(self) -> None:
        primary = self.write_file("primary/a.bin").parent
        secondary = self.write_file("secondary/b.bin").parent
        capacity = StorageCapacity("container", 10_000, 6_000)
        mounted = tuple(
            Volume(synthetic_mount(folder), VolumeKind.EXTERNAL, capacity=capacity)
            for folder in (primary, secondary)
        )
        with patch("core.scan_scope.discover_volumes", return_value=mounted):
            report = scan_folders((), self.cancel, scope=ScanScope.EXTERNAL)
        self.assertEqual(report.file_count, 2)
        self.assertEqual(report.storage_capacities, (capacity,))
        self.assertEqual(report_data(report)["apfs_containers"], [
            {"uuid": "container", "total_bytes": 10_000, "free_bytes": 6_000},
        ])

    @unittest.skipUnless(sys.platform == "darwin", "Доказательства очистки проверяются в macOS")
    def test_protected_directories_remain_read_only_in_explicit_selection(self) -> None:
        self.write_file("Library/a.bin", b"equal")
        self.write_file("Library/b.bin", b"equal")
        report = scan_folders((self.root / "Library",), self.cancel)
        self.assertEqual(len(report.exact_duplicates), 1)
        self.assertTrue(all(record.cleanup is None and record.cleanup_blocker for record in report.inventory))

    def test_bound_refresh_preserves_roots_policy_and_rejects_replaced_root(self) -> None:
        original = self.write_file("original/a.bin", b"original").parent
        other = self.write_file("other/a.bin", b"other").parent
        initial = scan_folders((original,), self.cancel, mode=ScanMode.FAST, analyze_zip=True)
        refreshed = scan_folders(
            (other,), self.cancel, mode=initial.mode, analyze_zip=initial.zip_analyzed,
            scope=initial.scope, root_bindings=initial.root_bindings,
        )
        self.assertEqual(refreshed.scan_roots, initial.scan_roots)
        self.assertTrue(refreshed.zip_analyzed)
        self.assertEqual(report_data(refreshed)["scope"], "folders")
        original.rename(self.root / "gone")
        self.write_file("original/a.bin", b"replacement")
        with self.assertRaisesRegex(OSError, "исходная точка"):
            scan_folders((), self.cancel, root_bindings=initial.root_bindings)

    def test_detailed_progress_cancels_during_inventory_without_total(self) -> None:
        self.write_file("only.bin")

        def stop(update) -> None:
            self.assertEqual(update.stage, ScanStage.INVENTORY)
            self.assertEqual(update.total, 0)
            self.cancel.set()

        with self.assertRaises(ScanCancelled):
            scan_folders((self.root,), self.cancel, stop, detailed_progress=True)
