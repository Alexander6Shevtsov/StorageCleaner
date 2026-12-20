from pathlib import Path
from plistlib import dump
from tempfile import TemporaryDirectory
from unittest import TestCase

from qt_ui.dock_icon import bundled_dock_icon_available


class DockIconResourceTests(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.contents = self.directory / "StorageCleaner.app" / "Contents"
        (self.contents / "MacOS").mkdir(parents=True)
        (self.contents / "Resources").mkdir()
        self.executable = self.contents / "MacOS" / "StorageCleaner"
        self.icon = self.contents / "Resources" / "app_icon.icns"

    def write_plist(self, icon: str = "app_icon.icns") -> None:
        with (self.contents / "Info.plist").open("wb") as stream:
            dump({"CFBundlePackageType": "APPL", "CFBundleIconFile": icon}, stream)

    def test_only_the_expected_bundle_icon_is_used_for_the_fast_path(self) -> None:
        self.write_plist()
        self.icon.write_bytes(b"icns\x00\x00\x00\x10ic07\x00\x00\x00\x08")
        self.assertTrue(bundled_dock_icon_available(self.executable))
        self.assertFalse(bundled_dock_icon_available(self.directory / "python"))
        self.write_plist("Other.icns")
        self.assertFalse(bundled_dock_icon_available(self.executable))

    def test_unavailable_or_malformed_resource_preserves_the_fallback(self) -> None:
        self.write_plist()
        self.assertFalse(bundled_dock_icon_available(self.executable))
        for payload in (
            b"not an icon",
            b"icns\x00\x00\x01\x00ic07\x00\x00\x00\x08",
            b"icns\x00\x00\x00\x10ic07\x00\x00\x00\x02",
        ):
            self.icon.write_bytes(payload)
            self.assertFalse(bundled_dock_icon_available(self.executable))
        (self.contents / "Info.plist").write_bytes(b"<plist><invalid")
        self.assertFalse(bundled_dock_icon_available(self.executable))
