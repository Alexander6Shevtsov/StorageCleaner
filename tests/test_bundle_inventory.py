import importlib.util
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
