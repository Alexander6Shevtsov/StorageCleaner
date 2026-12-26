import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "packaging/macos/user_relink_entry.py"
SPEC = importlib.util.spec_from_file_location("user_relink_entry", MODULE)
entry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(entry)


class UserRelinkStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        os.chmod(self.root, 0o700)
        self.home = self.root / "home"
        self.support = self.home / "Library/Application Support"
        self.support.mkdir(parents=True, mode=0o700)
        self.contents = self.root / "synthetic.app/Contents"
        resources = self.contents / "Resources"
        resources.mkdir(parents=True)
        self.provenance = resources / entry.PROVENANCE_NAME
        self.build_id = "a" * 64
        self.write_build(self.build_id)
        self.state_root = self.support / entry.ROOT_NAME
        self.official = self.support / "StorageCleaner"
        self.official.mkdir()
        (self.official / "sentinel").write_bytes(b"untouched")
        self.launch = Mock(return_value=0)
        self.setup_qt = Mock()
        self.addCleanup(os.chdir, Path.cwd())
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.enterContext(patch.object(entry.macos_files, "acl_tags", return_value=()))
        self.enterContext(patch.object(entry.macos_files, "volume_identity", return_value=(1, 2)))

    def write_build(self, identifier):
        self.provenance.write_text(json.dumps({
            "profile": "local-user-relink", "official_provenance": False, "release_eligible": False,
            "installed_wheel_members_verified": True, "build_id": identifier,
        }))

    def run_entry(self, arguments=()):
        # Repeated simulated launches each get their own initial process environment/cwd.
        with patch.dict(os.environ, {"HOME": str(self.home)}, clear=True):
            old = Path.cwd()
            try:
                return entry.run_user(list(arguments), self.home, self.contents,
                                      launch=self.launch, setup_qt=self.setup_qt)
            finally:
                os.chdir(old)

    def test_empty_and_finder_argv_repeat_same_private_state(self):
        self.assertEqual(self.run_entry(), 0)
        state = self.state_root / self.build_id
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
        self.launch.assert_called_with(["--state-dir", str(state)])
        (state / "appearance.ini").write_bytes(b"fixture")
        (state / "appearance.ini").chmod(0o600)
        self.assertEqual(self.run_entry(["-psn_0_12345"]), 0)
        self.launch.assert_called_with(["--state-dir", str(state)])
        self.assertEqual((state / "appearance.ini").read_bytes(), b"fixture")
        self.assertEqual((self.official / "sentinel").read_bytes(), b"untouched")

    def test_different_builds_are_isolated(self):
        self.run_entry()
        first = self.state_root / self.build_id
        self.write_build("b" * 64)
        self.run_entry()
        self.assertTrue(first.is_dir())
        self.assertTrue((self.state_root / ("b" * 64)).is_dir())
        self.launch.assert_called_with(["--state-dir", str(self.state_root / ("b" * 64))])

    def test_runtime_info_neither_initializes_state_nor_configures_qt(self):
        self.assertEqual(self.run_entry(["--runtime-info"]), 0)
        self.assertFalse(self.state_root.exists())
        self.launch.assert_called_once_with(["--runtime-info"])
        self.setup_qt.assert_not_called()

    def test_arbitrary_cli_refused_before_state(self):
        for arguments in (["--state-dir", str(self.official)], ["--state-dir=" + str(self.official)],
                          ["--state", str(self.official)], ["-platform", "cocoa"],
                          ["-psn_0_123", "--runtime-info"], ["-psn_0_no"]):
            with self.subTest(arguments=arguments), self.assertRaises(OSError):
                self.run_entry(arguments)
        self.assertFalse(self.state_root.exists())
        self.launch.assert_not_called()

    def test_environment_overrides_fail_before_state(self):
        for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM", "PYTHONPATH",
                    "DYLD_LIBRARY_PATH", "XDG_CONFIG_HOME", "STORAGECLEANER_EXTERNAL_ROOT", "CFFIXED_USER_HOME", "HOME"):
            with self.subTest(key=key), patch.dict(os.environ, {key: str(self.official)}):
                with self.assertRaises(OSError):
                    entry.run_user([], self.home, self.contents, launch=self.launch, setup_qt=self.setup_qt)
        self.assertFalse(self.state_root.exists())
        self.launch.assert_not_called()

    def test_expected_pyinstaller_paths_allowed(self):
        qt = self.contents / "Frameworks/PySide6/Qt"
        qml = self.contents / "Resources/PySide6/Qt/qml"
        entry.safe_env({"HOME": str(self.home), "QT_PLUGIN_PATH": str(qt / "plugins"),
                        "QML2_IMPORT_PATH": os.pathsep.join((str(qml), str(qt / "qml")))},
                       self.home, self.contents, builtin_hook=True)

    def test_private_environment_and_qt_setup_precede_handoff(self):
        def fake_setup(state):
            self.assertEqual(os.environ["HOME"], str(self.home))
            self.assertEqual(os.environ["XDG_CACHE_HOME"], str(state / "cache"))
            self.assertEqual(os.environ["TMPDIR"], str(state / "tmp"))
            self.assertEqual(Path.cwd(), state)
        self.setup_qt.side_effect = fake_setup
        self.run_entry()
        self.setup_qt.assert_called_once()

    def test_state_root_symlink_to_official_refused(self):
        self.state_root.symlink_to(self.official, target_is_directory=True)
        with self.assertRaises(OSError):
            self.run_entry()
        self.launch.assert_not_called()
        self.assertEqual(list(self.official.iterdir()), [self.official / "sentinel"])

    def test_missing_or_changed_marker_rejected(self):
        self.run_entry()
        self.launch.reset_mock()
        marker = self.state_root / self.build_id / entry.MARKER_NAME
        content = marker.read_bytes()
        marker.write_bytes(content + b"bad")
        with self.assertRaises(OSError):
            self.run_entry()
        marker.unlink()
        with self.assertRaises(OSError):
            self.run_entry()
        self.launch.assert_not_called()

    def test_changed_provenance_for_same_build_rejected(self):
        self.run_entry()
        self.launch.reset_mock()
        self.provenance.write_text(self.provenance.read_text() + "\n")
        with self.assertRaises(OSError):
            self.run_entry()
        self.launch.assert_not_called()

    def test_insecure_permissions_and_hardlink_rejected(self):
        self.run_entry()
        self.launch.reset_mock()
        state = self.state_root / self.build_id
        state.chmod(0o755)
        with self.assertRaises(OSError):
            self.run_entry()
        state.chmod(0o700)
        (state / "appearance.ini").hardlink_to(self.official / "sentinel")
        with self.assertRaises(OSError):
            self.run_entry()
        self.launch.assert_not_called()

    def test_parent_allow_acl_and_wrong_owner_rejected(self):
        support_inode = self.support.stat().st_ino
        def acl(descriptor):
            return (1,) if os.fstat(descriptor).st_ino == support_inode else ()
        with patch.object(entry.macos_files, "acl_tags", side_effect=acl), self.assertRaises(OSError):
            self.run_entry()
        self.assertFalse(self.state_root.exists())
        descriptor = os.open(self.support, entry.DIR_FLAGS)
        try:
            status = os.fstat(descriptor)
            wrong = Mock(st_mode=status.st_mode, st_uid=os.geteuid() + 1)
            with patch.object(entry.os, "fstat", return_value=wrong), self.assertRaises(OSError):
                entry.private_directory(descriptor, strict=True)
        finally:
            os.close(descriptor)

    def test_creation_error_fails_before_qt(self):
        with patch.object(entry.os, "mkdir", side_effect=PermissionError("fixture")), self.assertRaises(OSError):
            self.run_entry()
        self.setup_qt.assert_not_called()
        self.launch.assert_not_called()

    def test_state_replaced_during_setup_fails_before_application_handoff(self):
        def swap(state):
            state.rename(state.with_name("moved-fixture"))
            state.symlink_to(self.official, target_is_directory=True)
        self.setup_qt.side_effect = swap
        with self.assertRaises(OSError):
            self.run_entry()
        self.launch.assert_not_called()
        self.assertEqual((self.official / "sentinel").read_bytes(), b"untouched")

    def test_lease_prevents_second_cooperative_launch(self):
        build_id, digest = entry.read_provenance(self.contents)
        with entry.isolated_state(self.home, build_id, digest):
            with self.assertRaises(OSError):
                self.run_entry()
        self.launch.assert_not_called()

    def test_custom_hook_prepares_state_before_stock_qt_hook_and_handoff(self):
        old = Path.cwd()
        with patch.object(entry, "frozen_context", return_value=(self.home, self.contents)), \
                patch.object(entry.sys, "argv", ["fixture", "-psn_0_123"]), \
                patch.object(entry.sys, "modules", {}):
            try:
                entry.establish_before_qt()
                state = self.state_root / self.build_id
                self.assertTrue(state.is_dir())
                self.assertEqual(os.environ["TMPDIR"], str(state / "tmp"))
                self.launch.assert_not_called()
                # Model the exact built-in hook paths before entry executes.
                qt = self.contents / "Frameworks/PySide6/Qt"
                qml = self.contents / "Resources/PySide6/Qt/qml"
                os.environ["QT_PLUGIN_PATH"] = str(qt / "plugins")
                os.environ["QML2_IMPORT_PATH"] = os.pathsep.join((str(qml), str(qt / "qml")))
                _, prepared = entry._bootstrap
                self.assertEqual(entry.complete_launch(prepared, ["-psn_0_123"], launch=self.launch,
                                                       setup_qt=self.setup_qt), 0)
                self.launch.assert_called_once_with(["--state-dir", str(state)])
            finally:
                entry.close_bootstrap()
                os.chdir(old)

    def test_bootstrap_refuses_preimported_qt_and_missing_bootstrap(self):
        with patch.object(entry.sys, "modules", {"PySide6.QtCore": object()}), self.assertRaises(OSError):
            entry.establish_before_qt()
        with patch.object(entry, "frozen_context", return_value=(self.home, self.contents)), \
                patch.object(entry, "launch_application") as launch:
            self.assertEqual(entry.main(), 2)
            launch.assert_not_called()
        self.assertFalse(self.state_root.exists())

    def test_spec_exclusive_early_hook_and_official_entry_unchanged(self):
        user = MODULE.with_name("StorageCleaner-user.spec").read_text()
        official = MODULE.with_name("StorageCleaner.spec").read_text()
        self.assertIn('runtime_hooks=[str(macos_dir / "user_relink_bootstrap.py")]', user)
        self.assertIn('[str(macos_dir / "user_relink_entry.py")]', user)
        self.assertIn('[str(project_dir / "main_qt.py")]', official)
        self.assertNotIn("user_relink_bootstrap", official)

    def test_invalid_build_id_refused_before_state(self):
        self.write_build("../StorageCleaner")
        with self.assertRaises(OSError):
            self.run_entry()
        self.assertFalse(self.state_root.exists())


if __name__ == "__main__":
    unittest.main()
