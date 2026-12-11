import subprocess
import sys
import unittest
from pathlib import Path

from app_version import __version__


class AppVersionTests(unittest.TestCase):
    def test_version_has_stable_semver_format(self) -> None:
        self.assertRegex(
            __version__, r"\A(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}\Z"
        )

    def test_build_can_read_version_without_gui_dependencies(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-W", "error", "-m", "app_version"],
            cwd=project_root,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout, f"{__version__}\n")
        self.assertEqual(result.stderr, "")
