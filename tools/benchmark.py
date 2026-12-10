import argparse
import json
import math
import platform
import resource
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter
from typing import cast

from core.errors import ScanCancelled
from core.hashing import open_verified_file
from core.scanner import scan_folders
from models.scan_result import ScanProgress, ScanResult
from services.report_service import (
    JsonValue,
    export_report,
    markdown_report,
    report_data,
)
from tools.generate_test_data import (
    GENERATOR_ID,
    DatasetManifest,
    ExpectedDuplicate,
    GeneratedFile,
    new_output_directory,
)


def load_dataset(dataset: Path) -> tuple[Path, DatasetManifest]:
    if dataset.is_symlink():
        raise ValueError("Каталог набора не должен быть символической ссылкой")
    canonical = dataset.resolve(strict=True)
    with open_verified_file(canonical / "MANIFEST.json") as (stream, status):
        if status.size > 16 * 1024**2:
            raise ValueError("Манифест набора слишком велик")
        parsed: object = json.loads(stream.read(16 * 1024**2 + 1))
    if not isinstance(parsed, dict):
        raise ValueError("Некорректный манифест")
    if (
        parsed.get("generator") != GENERATOR_ID
        or parsed.get("scan_directory") != "data"
        or parsed.get("cancellation_file") != "large/cancellation.bin"
        or not isinstance(parsed.get("files"), list)
        or not isinstance(parsed.get("expected"), dict)
    ):
        raise ValueError("Требуется набор, созданный generate_test_data.py")
    data_root = canonical / "data"
    if data_root.is_symlink() or not data_root.is_dir():
        raise ValueError("Некорректная папка data")
    return data_root, cast(DatasetManifest, parsed)


def validate_report(
    report: ScanResult, data_root: Path, manifest: DatasetManifest,
) -> None:
    relative_paths = {
        record.file: record.path.relative_to(data_root).as_posix()
        for record in report.inventory
    }
    observed_files = sorted([
        GeneratedFile(
            path=relative_paths[record.file], size=record.size,
            sha256=record.sha256,
        )
        for record in report.inventory
    ], key=lambda record: record["path"])
    if observed_files != manifest["files"]:
        raise ValueError(
            "Файлы, размеры или SHA-256 не совпадают с манифестом"
        )
    expected = manifest["expected"]
    if (
        report.file_count, report.total_bytes, report.unique_file_bytes,
        report.possible_local_bytes,
    ) != (
        expected["file_count"], expected["total_bytes"],
        expected["unique_file_bytes"], expected["possible_local_bytes"],
    ):
        raise ValueError("Счётчики или экономия не совпадают с манифестом")
    duplicates = [ExpectedDuplicate(
        files=sorted(relative_paths[name] for name in group.files),
        size=group.size, sha256=group.sha256,
        possible_local_bytes=group.possible_local_bytes,
    ) for group in report.exact_duplicates]
    if sorted(duplicates, key=lambda duplicate: duplicate["files"]) != sorted(
        expected["exact_duplicates"], key=lambda duplicate: duplicate["files"]
    ):
        raise ValueError("Группы байтовых дубликатов не совпадают")
    zip_groups = sorted([
        sorted(record.path.relative_to(data_root).as_posix()
               for record in group.files)
        for group in report.zip_content_matches
    ])
    if zip_groups != sorted(expected["zip_content_matches"]):
        raise ValueError("Группы содержимого ZIP не совпадают")
    issue_files = sorted(
        relative_paths.get(issue.file, issue.file) for issue in report.issues
    )
    if issue_files != expected["issue_files"]:
        raise ValueError("Ошибки и пропуски не совпадают с манифестом")
    ambiguous_files = sorted(
        relative_paths[record.file] for record in report.inventory
        if record.archive is not None
        and not record.archive.content_comparison_safe
    )
    if ambiguous_files != expected["ambiguous_files"]:
        raise ValueError("Неоднозначные ZIP не совпадают с манифестом")


def peak_rss_bytes() -> int:
    native = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform == "darwin":
        return native
    if sys.platform.startswith("linux"):
        return native * 1024
    raise OSError("Единицы ru_maxrss определены только для macOS и Linux")


def environment_data() -> dict[str, JsonValue]:
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "rss_source": "resource.getrusage(RUSAGE_SELF).ru_maxrss",
        "rss_scope": "process high-water mark, includes interpreter",
        "throughput_scope": "logical file bytes, not physical disk I/O",
        "cache_policy": "OS caches were not flushed or controlled",
    }


def cancellation_trial(
    data_root: Path, target: str, delay_seconds: float,
) -> dict[str, JsonValue]:
    if not math.isfinite(delay_seconds) or delay_seconds < 0:
        raise ValueError(
            "Задержка отмены должна быть конечной и неотрицательной"
        )
    cancel = threading.Event()
    lock = threading.Lock()
    requested_at: float | None = None
    timer: threading.Timer | None = None

    def request_cancel() -> None:
        nonlocal requested_at
        with lock:
            requested_at = perf_counter()
            cancel.set()

    def notify(update: ScanProgress) -> None:
        nonlocal timer
        if timer is None and update.file.endswith(f"/{target}"):
            scheduled = threading.Timer(delay_seconds, request_cancel)
            timer = scheduled
            scheduled.start()

    started = perf_counter()
    outcome = "completed_before_cancellation"
    try:
        scan_folders([data_root], cancel, notify)
    except ScanCancelled:
        outcome = "cancelled"
    finally:
        observed_at = perf_counter()
        if timer is not None:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
    with lock:
        latency = (
            observed_at - requested_at
            if requested_at is not None and outcome == "cancelled" else None
        )
    return {
        "status": outcome,
        "trigger": "timer after progress announced the large file",
        "requested_delay_seconds": delay_seconds,
        "signal_to_scan_exit_seconds": latency,
        "trial_seconds": observed_at - started,
        "partial_report_exported": False,
    }


def run_headless(
    data_root: Path,
    manifest: DatasetManifest,
    output: Path,
    cancel_delay_seconds: float,
) -> dict[str, JsonValue]:
    baseline_rss = peak_rss_bytes()
    started = perf_counter()
    report = scan_folders([data_root], threading.Event())
    scan_seconds = perf_counter() - started
    scan_peak_rss = peak_rss_bytes()
    validate_report(report, data_root, manifest)
    started = perf_counter()
    markdown = markdown_report(report)
    markdown_seconds = perf_counter() - started
    markdown_characters = len(markdown)
    del markdown
    started = perf_counter()
    rendered_json = report_data(report)
    json_characters = sum(
        len(fragment) for fragment in
        json.JSONEncoder(ensure_ascii=True, indent=2).iterencode(rendered_json)
    )
    json_render_seconds = perf_counter() - started
    del rendered_json
    export_seconds: dict[str, JsonValue] = {}
    for extension in ("json", "md"):
        started = perf_counter()
        export_report(report, output / f"report.{extension}")
        export_seconds[extension] = perf_counter() - started
    return {
        "status": "completed",
        "environment": environment_data(),
        "profile": manifest["profile"],
        "expected_results_verified": True,
        "file_count": report.file_count,
        "logical_bytes": report.total_bytes,
        "scan_seconds": scan_seconds,
        "logical_mib_per_second": (
            report.total_bytes / 1024**2 / scan_seconds
            if scan_seconds > 0 else None
        ),
        "baseline_process_peak_rss_bytes": baseline_rss,
        "after_scan_process_peak_rss_bytes": scan_peak_rss,
        "markdown_render_seconds": markdown_seconds,
        "markdown_characters": markdown_characters,
        "json_render_no_io_seconds": json_render_seconds,
        "json_characters": json_characters,
        "export_including_render_seconds": export_seconds,
        "after_exports_process_peak_rss_bytes": peak_rss_bytes(),
        "cancellation": cancellation_trial(
            data_root, manifest["cancellation_file"], cancel_delay_seconds
        ),
    }


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Один измерительный прогон на синтетическом наборе."
    )
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--cancel-delay-ms", type=float, default=10.0)
    options = parser.parse_args(arguments)
    if (
        not math.isfinite(options.cancel_delay_ms)
        or options.cancel_delay_ms < 0
    ):
        parser.error(
            "--cancel-delay-ms должен быть конечным и неотрицательным"
        )
    try:
        data_root, manifest = load_dataset(options.dataset)
        proposed = options.destination.parent.resolve(strict=True)
        proposed /= options.destination.name
        if proposed == data_root or proposed.is_relative_to(data_root):
            raise ValueError("Результаты нельзя сохранять внутрь папки data")
        with new_output_directory(options.destination) as (output, _):
            with (output / ".gitignore").open("x", encoding="utf-8") as stream:
                stream.write("*\n")
            metrics = run_headless(
                data_root, manifest, output, options.cancel_delay_ms / 1000
            )
            metrics_path = output / "metrics.json"
            with metrics_path.open("x", encoding="utf-8") as stream:
                json.dump(metrics, stream, ensure_ascii=False, indent=2)
    except (OSError, ValueError, RuntimeError) as failure:
        parser.exit(1, f"Ошибка: {failure}. Созданные файлы не удалялись.\n")
    print(f"Измерения сохранены: {options.destination / 'metrics.json'}")


if __name__ == "__main__":
    main()
