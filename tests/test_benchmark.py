import io
import threading
from collections.abc import Sequence
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.errors import ScanCancelled
from core.scanner import ProgressCallback, scan_folders
from models.scan_result import ScanProgress, ScanResult
from tests.support import FilesystemTestCase
from tools.benchmark import (
    cancellation_trial,
    load_dataset,
    main,
    peak_rss_bytes,
    validate_report,
)
from tools.generate_test_data import Profile, generate_dataset
from tools.gui_probe import delay_summary


class BenchmarkTests(FilesystemTestCase):
    def test_invalid_cancel_delay_never_starts_a_scan(self) -> None:
        for delay in (-1.0, float("nan"), float("inf")):
            with self.subTest(delay=delay):
                with patch("tools.benchmark.scan_folders") as scanner:
                    with self.assertRaises(ValueError):
                        cancellation_trial(self.root, "target", delay)
                scanner.assert_not_called()

    def test_memory_units_with_mocked_resource_values(self) -> None:
        with patch("tools.benchmark.resource.getrusage") as get_usage:
            get_usage.return_value = SimpleNamespace(ru_maxrss=1234)
            with patch("tools.benchmark.sys.platform", "darwin"):
                self.assertEqual(peak_rss_bytes(), 1234)
            with patch("tools.benchmark.sys.platform", "linux"):
                self.assertEqual(peak_rss_bytes(), 1234 * 1024)
            with patch("tools.benchmark.sys.platform", "unknown"):
                with self.assertRaises(OSError):
                    peak_rss_bytes()

    def test_empty_heartbeat_has_no_invented_zero_latency(self) -> None:
        self.assertEqual(delay_summary([]), {
            "samples": 0, "median_ms": None, "p95_ms": None, "max_ms": None,
        })

    def test_heartbeat_uses_nearest_rank_percentile(self) -> None:
        values = [float(index) for index in range(1, 21)]
        self.assertEqual(delay_summary(values), {
            "samples": 20, "median_ms": 10.5, "p95_ms": 19.0, "max_ms": 20.0,
        })

    def test_validation_detects_changed_data(self) -> None:
        destination = self.root / "dataset"
        manifest = generate_dataset(
            destination, Profile("unit", 128, 0, 100_000)
        )
        data_root, _ = load_dataset(destination)
        (data_root / "same-size/first.bin").write_bytes(b"changed")
        report = scan_folders([data_root], self.cancel)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            validate_report(report, data_root, manifest)

    def test_dataset_marker_and_manifest_are_required(self) -> None:
        self.write_file("MANIFEST.json", b'{}')
        with self.assertRaisesRegex(ValueError, "generate_test_data"):
            load_dataset(self.root)

    def test_symbolic_dataset_is_rejected(self) -> None:
        symbolic = self.root / "symbolic"
        symbolic.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            load_dataset(symbolic)

    def test_output_inside_data_is_rejected_before_measurements(self) -> None:
        destination = self.root / "dataset"
        generate_dataset(destination, Profile("unit", 128, 0, 100_000))
        output = destination / "data/results"
        with patch("tools.benchmark.run_headless") as runner:
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main([
                        "--dataset", str(destination),
                        "--destination", str(output),
                    ])
        runner.assert_not_called()
        self.assertFalse(output.exists())

    def test_cancellation_metrics_use_a_mock_scan_without_load(self) -> None:
        def fake_scan(
            roots: Sequence[Path],
            cancel: threading.Event,
            notify: ProgressCallback | None = None,
        ) -> ScanResult:
            self.assertEqual(list(roots), [self.root])
            if notify is not None:
                notify(ScanProgress(1, 1, "Folder/large/cancellation.bin"))
            if cancel.wait(1):
                raise ScanCancelled()
            self.fail("Cancellation timer did not signal")

        with patch("tools.benchmark.scan_folders", side_effect=fake_scan):
            result = cancellation_trial(self.root, "large/cancellation.bin", 0)
        self.assertEqual(result["status"], "cancelled")
        self.assertIsInstance(result["signal_to_scan_exit_seconds"], float)
        self.assertFalse(result["partial_report_exported"])

    def test_completion_without_cancel_has_no_invented_latency(self) -> None:
        with patch("tools.benchmark.scan_folders", return_value=None):
            result = cancellation_trial(self.root, "large/cancellation.bin", 1)
        self.assertEqual(result["status"], "completed_before_cancellation")
        self.assertIsNone(result["signal_to_scan_exit_seconds"])
