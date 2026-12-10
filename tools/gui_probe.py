import argparse
import json
import math
import statistics
import tkinter
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter

from models.scan_result import ScanResult
from services.report_service import JsonValue
from tools.benchmark import (
    environment_data,
    load_dataset,
    peak_rss_bytes,
    validate_report,
)
from tools.generate_test_data import new_output_directory
from ui.main_window import StorageCleanerApp


def delay_summary(delays: Sequence[float]) -> dict[str, JsonValue]:
    ordered = sorted(delays)
    return {
        "samples": len(ordered),
        "median_ms": float(statistics.median(ordered)) if ordered else None,
        "p95_ms": ordered[math.ceil(0.95 * len(ordered)) - 1]
        if ordered else None,
        "max_ms": ordered[-1] if ordered else None,
    }


class GuiProbe:
    def __init__(
        self,
        window: tkinter.Tk,
        data_root: Path,
        cancel_delay_ms: int,
        timeout_seconds: int,
    ) -> None:
        self.window = window
        self.application = StorageCleanerApp(window)
        self.application.roots = [data_root]
        self.application.folder_list.insert("end", str(data_root))
        self.cancel_delay_ms = cancel_delay_ms
        self.stage = "full"
        self.started_at = 0.0
        self.last_tick = perf_counter()
        self.cancel_requested_at: float | None = None
        self.worker_active_at_request = False
        self.scan_report: ScanResult | None = None
        self.delays: list[float] = []
        self.metrics: dict[str, JsonValue] = {
            "status": "window_closed_before_completion",
            "heartbeat_interval_ms": 20,
            "observation_interval_ms": 20,
            "gui_scope": "event-loop delay proxy; not human perception",
        }
        self.callbacks: dict[str, str] = {
            "timeout": window.after(timeout_seconds * 1000, self.timeout),
            "start": window.after(0, self.start),
        }

    def start(self) -> None:
        self.callbacks.pop("start", None)
        self.started_at = perf_counter()
        self.last_tick = self.started_at
        self.application.start_scan()
        self.callbacks["heartbeat"] = self.window.after(20, self.heartbeat)
        self.callbacks["observe"] = self.window.after(20, self.observe)

    def heartbeat(self) -> None:
        self.callbacks.pop("heartbeat", None)
        if self.application.closed:
            return
        current = perf_counter()
        self.delays.append(max((current - self.last_tick) * 1000 - 20, 0.0))
        self.last_tick = current
        self.callbacks["heartbeat"] = self.window.after(20, self.heartbeat)

    def request_cancel(self) -> None:
        self.callbacks.pop("cancel", None)
        if self.application.closed or not self.application.running:
            return
        worker = self.application.worker
        self.worker_active_at_request = (
            worker is not None and worker.is_alive()
        )
        self.cancel_requested_at = perf_counter()
        self.application.cancel_scan()

    def observe(self) -> None:
        self.callbacks.pop("observe", None)
        if self.application.closed:
            return
        if not self.application.running:
            if self.stage == "full":
                if self.application.report is None:
                    self.finish("scan_failed")
                    return
                if "scan_and_preview_seconds" not in self.metrics:
                    self.metrics["scan_and_preview_seconds"] = (
                        perf_counter() - self.started_at
                    )
                if self.application.render_identifier is None:
                    self.scan_report = self.application.report
                    self.metrics["preview_ready_from_start_seconds"] = (
                        perf_counter() - self.started_at
                    )
                    self.metrics["full_scan_heartbeat_delay"] = delay_summary(
                        self.delays
                    )
                    self.delays.clear()
                    self.stage = "cancel"
                    self.application.start_scan()
                    self.callbacks["cancel"] = self.window.after(
                        self.cancel_delay_ms, self.request_cancel
                    )
            else:
                observed_at = perf_counter()
                self.metrics["cancel_signal_to_ui_observed_seconds"] = (
                    observed_at - self.cancel_requested_at
                    if self.cancel_requested_at is not None else None
                )
                self.metrics["worker_active_at_cancel_request"] = (
                    self.worker_active_at_request
                )
                self.metrics["cancel_status"] = (
                    "cancelled_while_worker_active"
                    if self.cancel_requested_at is not None
                    and self.worker_active_at_request
                    and self.application.report is None
                    else "completed_before_cancel_or_late_cancel"
                )
                self.metrics["cancel_heartbeat_delay"] = delay_summary(
                    self.delays
                )
                self.finish("completed")
                return
        self.callbacks["observe"] = self.window.after(20, self.observe)

    def timeout(self) -> None:
        self.callbacks.pop("timeout", None)
        self.finish("timeout")

    def finish(self, status: str) -> None:
        self.metrics["status"] = status
        for identifier in self.callbacks.values():
            self.window.after_cancel(identifier)
        self.callbacks.clear()
        self.application.close_window()


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Нативное окно: задержки event loop и реакция на отмену."
    )
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--cancel-delay-ms", type=int, default=25)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    options = parser.parse_args(arguments)
    if options.cancel_delay_ms < 0 or options.timeout_seconds < 1:
        parser.error("Недопустимая задержка отмены или тайм-аут")
    try:
        data_root, manifest = load_dataset(options.dataset)
        proposed = options.destination.parent.resolve(strict=True)
        proposed /= options.destination.name
        if proposed == data_root or proposed.is_relative_to(data_root):
            raise ValueError("Результаты нельзя сохранять внутрь папки data")
        with new_output_directory(options.destination) as (output, _):
            with (output / ".gitignore").open("x", encoding="utf-8") as stream:
                stream.write("*\n")
            window = tkinter.Tk()
            probe = GuiProbe(
                window, data_root, options.cancel_delay_ms,
                options.timeout_seconds,
            )
            window.mainloop()
            metrics = probe.metrics
            metrics["environment"] = environment_data()
            metrics["profile"] = manifest["profile"]
            metrics["process_peak_rss_bytes"] = peak_rss_bytes()
            if probe.scan_report is not None:
                validate_report(probe.scan_report, data_root, manifest)
                metrics["expected_results_verified"] = True
            metrics_path = output / "metrics.json"
            with metrics_path.open("x", encoding="utf-8") as stream:
                json.dump(metrics, stream, ensure_ascii=False, indent=2)
    except (OSError, ValueError, RuntimeError, tkinter.TclError) as failure:
        parser.exit(1, f"Ошибка: {failure}. Созданные файлы не удалялись.\n")
    print(f"Измерения GUI сохранены: {options.destination / 'metrics.json'}")
    if metrics["status"] != "completed":
        parser.exit(1, f"Проверка GUI не завершена: {metrics['status']}\n")


if __name__ == "__main__":
    main()
