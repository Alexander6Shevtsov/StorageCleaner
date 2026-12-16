import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

import main_qt


MODULE_PATH = Path(__file__).resolve().parents[1] / "packaging/macos/verify_runtime.py"
SPEC = importlib.util.spec_from_file_location("storagecleaner_verify_runtime", MODULE_PATH)
VERIFY_RUNTIME = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY_RUNTIME)


class RuntimeVerificationTests(unittest.TestCase):
    def test_exact_versions_are_accepted(self) -> None:
        VERIFY_RUNTIME.validate_runtime(dict(VERIFY_RUNTIME.EXPECTED_RUNTIME))

    def test_each_wrong_version_is_rejected(self) -> None:
        for name in VERIFY_RUNTIME.EXPECTED_RUNTIME:
            with self.subTest(component=name):
                observed = dict(VERIFY_RUNTIME.EXPECTED_RUNTIME)
                observed[name] = "unexpected"
                with self.assertRaisesRegex(ValueError, name):
                    VERIFY_RUNTIME.validate_runtime(observed)

    def test_missing_component_is_rejected(self) -> None:
        observed = dict(VERIFY_RUNTIME.EXPECTED_RUNTIME)
        del observed["openssl"]
        with self.assertRaisesRegex(ValueError, "openssl"):
            VERIFY_RUNTIME.validate_runtime(observed)

    def test_non_object_report_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "JSON object"):
            VERIFY_RUNTIME.validate_runtime([])

    def test_integer_does_not_pass_frozen_boolean_check(self) -> None:
        observed = dict(VERIFY_RUNTIME.EXPECTED_RUNTIME)
        observed["frozen"] = 1
        with self.assertRaisesRegex(ValueError, "frozen"):
            VERIFY_RUNTIME.validate_runtime(observed)

    def test_runtime_info_routes_before_normal_application(self) -> None:
        with patch("sys.argv", ["main_qt.py", "--runtime-info"]), patch(
            "qt_ui.runtime_info.print_runtime_info", return_value=0,
        ) as probe, patch("qt_ui.application.run_application") as launch:
            self.assertEqual(main_qt.main(), 0)
            probe.assert_called_once_with()
            launch.assert_not_called()
