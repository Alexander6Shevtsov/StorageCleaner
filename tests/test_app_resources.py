from unittest.mock import patch

from app_resources import app_icon_path, license_documents
from tests.support import FilesystemTestCase


class AppResourceTests(FilesystemTestCase):
    def test_bundle_resource_takes_precedence_over_source(self) -> None:
        bundled_icon = self.write_file("StorageCleaner.app/Contents/Resources/assets/app_icon.png")
        executable = self.root / "StorageCleaner.app/Contents/MacOS/StorageCleaner"
        source_icon = self.write_file("assets/app_icon.png")
        with (
            patch("app_resources.sys.executable", str(executable)),
            patch("app_resources.__file__", str(self.root / "app_resources.py")),
        ):
            self.assertEqual(app_icon_path(), bundled_icon)
            bundled_icon.unlink()
            self.assertEqual(app_icon_path(), source_icon)

    def test_missing_resource_returns_none(self) -> None:
        with patch("app_resources.__file__", str(self.root / "app_resources.py")):
            self.assertIsNone(app_icon_path())

    def test_license_documents_come_from_bundle_when_launched_as_app(self) -> None:
        executable = self.root / "StorageCleaner.app/Contents/MacOS/StorageCleaner"
        notice = self.write_file("StorageCleaner.app/Contents/Resources/Licenses/THIRD_PARTY_NOTICES.md")
        license_file = self.write_file("StorageCleaner.app/Contents/Resources/Licenses/LGPL-3.0.txt")
        self.write_file("StorageCleaner.app/Contents/Resources/Licenses/nested/ignored.txt")
        self.write_file("LICENSE")
        with (
            patch("app_resources.sys.executable", str(executable)),
            patch("app_resources.__file__", str(self.root / "app_resources.py")),
        ):
            self.assertEqual(license_documents(), [license_file, notice])
            notice.unlink()
            license_file.unlink()
            self.assertEqual(license_documents(), [])

    def test_license_documents_are_available_from_source(self) -> None:
        self.assertTrue({
            "LICENSE", "THIRD_PARTY_NOTICES.md", "LGPL-3.0.txt", "GPL-3.0.txt",
            "LGPL_RELINKING.md", "LGPL_SOURCES.md",
        }.issubset(path.name for path in license_documents()))
