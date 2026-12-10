import hashlib
import io
import json
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from core.scanner import scan_folders
from tests.support import FilesystemTestCase
from tools.benchmark import load_dataset, validate_report
from tools.generate_test_data import (
    PROFILES,
    Profile,
    _ByteBudget,
    _pattern_chunks,
    _write_stream,
    generate_dataset,
    main,
    new_output_directory,
)


class GeneratorTests(FilesystemTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.profile = Profile("unit", 1536, 3, 200_000)

    def test_manifest_matches_scan_and_all_checksums(self) -> None:
        destination = self.root / "dataset"
        manifest = generate_dataset(destination, self.profile)
        data_root, loaded = load_dataset(destination)
        self.assertEqual(loaded, manifest)
        report = scan_folders([data_root], self.cancel)
        validate_report(report, data_root, manifest)
        self.assertEqual(report.file_count, 24)
        self.assertEqual(len(report.exact_duplicates), 4)
        self.assertEqual(len(report.zip_content_matches), 2)
        self.assertEqual(len(report.issues), 2)
        for record in manifest["files"]:
            content = (data_root / record["path"]).read_bytes()
            self.assertEqual(len(content), record["size"])
            self.assertEqual(
                hashlib.sha256(content).hexdigest(), record["sha256"]
            )
        generated_bytes = sum(
            source.stat().st_size
            for source in destination.rglob("*") if source.is_file()
        )
        self.assertLessEqual(generated_bytes, self.profile.max_total_bytes)
        self.assertEqual((destination / ".gitignore").read_text(), "*\n")

    def test_generation_is_reproducible_in_two_new_directories(self) -> None:
        first = self.root / "first"
        second = self.root / "second"
        self.assertEqual(
            generate_dataset(first, self.profile),
            generate_dataset(second, self.profile),
        )
        for source in first.rglob("*"):
            if source.is_file():
                self.assertEqual(
                    source.read_bytes(),
                    (second / source.relative_to(first)).read_bytes(),
                )

    def test_existing_directory_and_files_are_not_changed(self) -> None:
        existing = self.write_file("dataset/sentinel.bin", b"keep")
        with self.assertRaises(FileExistsError):
            generate_dataset(existing.parent, self.profile)
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertEqual(list(existing.parent.iterdir()), [existing])

    def test_existing_file_is_not_overwritten(self) -> None:
        existing = self.write_file("dataset", b"keep")
        with self.assertRaises(FileExistsError):
            generate_dataset(existing, self.profile)
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_symbolic_destination_is_not_followed(self) -> None:
        target = self.root / "target"
        target.mkdir()
        symbolic = self.root / "dataset"
        symbolic.symlink_to(target, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            generate_dataset(symbolic, self.profile)
        self.assertEqual(list(target.iterdir()), [])

    def test_nested_symlink_cannot_redirect_a_new_file(self) -> None:
        target = self.root / "target"
        target.mkdir()
        with new_output_directory(self.root / "dataset") as (folder, rootfd):
            (folder / "data").symlink_to(target, target_is_directory=True)
            with self.assertRaises(OSError):
                _write_stream(
                    rootfd, Path("data/file.bin"), (b"data",),
                    _ByteBudget(100),
                )
        self.assertEqual(list(target.iterdir()), [])

    def test_leaf_file_is_created_exclusively(self) -> None:
        with new_output_directory(self.root / "dataset") as (folder, rootfd):
            _write_stream(
                rootfd, Path("first.bin"), (b"keep",), _ByteBudget(20)
            )
            with self.assertRaises(FileExistsError):
                _write_stream(
                    rootfd, Path("first.bin"), (b"replace",), _ByteBudget(20)
                )
            self.assertEqual((folder / "first.bin").read_bytes(), b"keep")

    def test_path_escape_is_rejected(self) -> None:
        with new_output_directory(self.root / "dataset") as (_, rootfd):
            for relative in (Path("../escape.bin"), self.root / "escape.bin"):
                with self.subTest(relative=relative):
                    with self.assertRaises(ValueError):
                        _write_stream(
                            rootfd, relative, (b"data",), _ByteBudget(100)
                        )
        self.assertFalse((self.root / "escape.bin").exists())

    def test_budget_failure_keeps_partial_data(self) -> None:
        destination = self.root / "dataset"
        with self.assertRaisesRegex(ValueError, "лимит"):
            generate_dataset(destination, Profile("unit", 1, 0, 10))
        self.assertTrue(destination.is_dir())
        self.assertTrue((destination / ".gitignore").exists())
        self.assertFalse((destination / "MANIFEST.json").exists())
        self.assertLessEqual(sum(
            source.stat().st_size for source in destination.rglob("*")
            if source.is_file()
        ), 10)

    def test_pattern_stream_is_bounded_and_seeded(self) -> None:
        with patch("tools.generate_test_data.CHUNK_SIZE", 64):
            chunks = list(_pattern_chunks("seed", 1027))
            self.assertTrue(all(0 < len(chunk) <= 64 for chunk in chunks))
            self.assertEqual(sum(map(len, chunks)), 1027)
            self.assertEqual(chunks, list(_pattern_chunks("seed", 1027)))
            self.assertNotEqual(chunks, list(_pattern_chunks("other", 1027)))

    def test_profiles_have_requested_decimal_limits(self) -> None:
        self.assertEqual(
            [profile.max_total_bytes for profile in PROFILES],
            [10_000_000, 100_000_000, 1_000_000_000],
        )
        for profile in PROFILES:
            self.assertLess(profile.large_file_bytes, profile.max_total_bytes)

    def test_cli_requires_explicit_destination(self) -> None:
        with patch("tools.generate_test_data.generate_dataset") as generate:
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    main([])
        self.assertEqual(failure.exception.code, 2)
        generate.assert_not_called()

    def test_manifest_carries_both_ambiguous_names(self) -> None:
        destination = self.root / "dataset"
        generate_dataset(destination, self.profile)
        report = scan_folders([destination / "data"], self.cancel)
        record = next(
            item for item in report.inventory
            if item.path.name == "ambiguous.zip"
        )
        self.assertIsNotNone(record.archive)
        if record.archive is not None:
            self.assertFalse(record.archive.content_comparison_safe)
            self.assertEqual(
                record.archive.name_ambiguities[0].utf8_filename,
                "ауауццуампа.jpg",
            )
        loaded = json.loads((destination / "MANIFEST.json").read_text())
        self.assertEqual(
            loaded["expected"]["ambiguous_files"], ["archives/ambiguous.zip"]
        )
