from unittest.mock import patch

from app_resources import app_icon_path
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
