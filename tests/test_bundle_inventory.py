import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "packaging/macos/verify_bundle.py"
SPEC = importlib.util.spec_from_file_location("storagecleaner_verify_bundle", MODULE_PATH)
VERIFY_BUNDLE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY_BUNDLE)


class BundleInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.reference = Path(self.workspace.name) / "reference"
        self.candidate = Path(self.workspace.name) / "candidate"
        for root in (self.reference, self.candidate):
            (root / "Contents").mkdir(parents=True)
            (root / "Contents/binary").write_bytes(b"identical payload")
            (root / "Contents/link").symlink_to("binary")
            (root / "Contents/folder-link").symlink_to(".")

    def test_equal_file_hashes_and_symlinks_match_without_following_directory_links(self) -> None:
        self.assertEqual(VERIFY_BUNDLE.verify_matching_inventory(self.reference, self.candidate), 3)

    def test_changed_file_is_rejected(self) -> None:
        (self.candidate / "Contents/binary").write_bytes(b"different payload")
        with self.assertRaisesRegex(ValueError, "changed=1: Contents/binary"):
            VERIFY_BUNDLE.verify_matching_inventory(self.reference, self.candidate)

    def test_changed_symlink_target_is_rejected_even_with_same_content(self) -> None:
        link = self.candidate / "Contents/link"
        link.unlink()
        link.symlink_to("./binary")
        with self.assertRaisesRegex(ValueError, "changed=1: Contents/link"):
            VERIFY_BUNDLE.verify_matching_inventory(self.reference, self.candidate)

    def test_missing_and_unexpected_files_are_reported(self) -> None:
        (self.candidate / "Contents/binary").unlink()
        (self.candidate / "Contents/new").write_bytes(b"identical payload")
        with self.assertRaisesRegex(ValueError, "missing=1: Contents/binary; unexpected=1: Contents/new"):
            VERIFY_BUNDLE.verify_matching_inventory(self.reference, self.candidate)

    def test_file_replaced_with_symlink_is_rejected(self) -> None:
        target = self.candidate / "Contents/binary"
        target.unlink()
        target.symlink_to(self.reference / "Contents/binary")
        with self.assertRaisesRegex(ValueError, "changed=1: Contents/binary"):
            VERIFY_BUNDLE.verify_matching_inventory(self.reference, self.candidate)

    def test_empty_inventory_is_rejected(self) -> None:
        empty = Path(self.workspace.name) / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "Empty bundle inventory"):
            VERIFY_BUNDLE.bundle_file_identities(empty)


class UserRelinkContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / "StorageCleaner-user.app"
        resources = self.app / "Contents/Resources"
        resources.mkdir(parents=True)
        licenses = resources / "Licenses"
        licenses.mkdir()
        for name in ("UPSTREAM_REFERENCE_THIRD_PARTY_NOTICES.md", "LGPL_USER_REBUILD.md", "LGPL_USER_REBUILD.en.md"):
            (licenses / name).write_text("fixture")
        self.marker = resources / VERIFY_BUNDLE.USER_RELINK_PROVENANCE
        self.expected = self.root / "provenance.json"
        self.plan = {"profile": "local-user-relink", "official_provenance": False,
                     "release_eligible": False, "installed_wheel_members_verified": True, "build_id": "a" * 64}
        paths = [
            *(f"PySide6/{name}.abi3.so" for name in ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtSvg", "QtWidgets")),
            *(f"PySide6/Qt/lib/{name}.framework/Versions/A/{name}"
              for name in ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtSvg", "QtWidgets")),
            "PySide6/libpyside6.abi3.6.12.dylib", "PySide6/Qt/plugins/platforms/libqcocoa.dylib",
            "PySide6/Qt/plugins/styles/libqmacstyle.dylib", "shiboken6/Shiboken.abi3.so",
            "shiboken6/libshiboken6.abi3.6.12.dylib",
        ]
        self.plan["wheels"] = [{"required_carriers": [{"path": path} for path in paths]}]
        for name in paths:
            carrier = self.app / "Contents/Frameworks" / name
            carrier.parent.mkdir(parents=True, exist_ok=True)
            carrier.write_bytes(bytes.fromhex("cffaedfe") + b"fixture")
        self.expected.write_text(json.dumps(self.plan))
        self.marker.write_bytes(self.expected.read_bytes())

    def test_user_marker_exact_and_official_verifier_rejects(self):
        self.assertEqual(VERIFY_BUNDLE.verify_user_context(self.app, self.expected), self.plan)
        with self.assertRaisesRegex(ValueError, "User-relink bundle"):
            VERIFY_BUNDLE.verify_bundle(self.app, "1.1.0")

    def test_user_context_rejects_spdx_anywhere_or_changed_marker(self):
        stale = self.app / "Contents/Resources/UPSTREAM.SPDX"
        stale.write_text("old")
        with self.assertRaisesRegex(SystemExit, "Unverified supplier SPDX"):
            VERIFY_BUNDLE.verify_user_context(self.app, self.expected)
        stale.unlink()
        self.marker.write_text("{}")
        with self.assertRaisesRegex(SystemExit, "Missing or differing"):
            VERIFY_BUNDLE.verify_user_context(self.app, self.expected)

    def test_user_context_flags_and_external_symlink_rejected(self):
        self.plan["official_provenance"] = True
        self.expected.write_text(json.dumps(self.plan))
        self.marker.write_bytes(self.expected.read_bytes())
        with self.assertRaisesRegex(SystemExit, "Invalid user-relink provenance flags"):
            VERIFY_BUNDLE.verify_user_context(self.app, self.expected)
        self.marker.unlink()
        self.marker.symlink_to(self.expected)
        with self.assertRaisesRegex(SystemExit, "Missing or differing"):
            VERIFY_BUNDLE.verify_user_context(self.app, self.expected)

    def test_missing_frozen_native_carrier_rejected(self):
        path = self.app / "Contents/Frameworks/PySide6/QtCore.abi3.so"
        path.unlink()
        with self.assertRaisesRegex(SystemExit, "Missing or unsafe user-relink carrier"):
            VERIFY_BUNDLE.verify_user_context(self.app, self.expected)
