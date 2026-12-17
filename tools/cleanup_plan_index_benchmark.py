"""Compare full and selection-limited cleanup plan indexes without file operations."""
import argparse
import gc
import json
import resource
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from models.cleanup import CleanupItem, CleanupPlan
from models.scan_result import CleanupEvidence, CleanupMetadata, ExactDuplicateGroup, FileFingerprint, FileRecord, ScanResult
from services.cleanup_plan import GroupKey


def _plan_indexes(
    report: ScanResult, plan: CleanupPlan, targets: set[Path],
) -> tuple[dict[GroupKey, set[str]], dict[Path, FileRecord]]:
    if len(plan.items) * 4 < len(report.inventory):
        required_paths = targets | {item.keeper.path for item in plan.items}
        required_names = {record.file for item in plan.items for record in (item.keeper, item.target)}
        required_groups = {(item.target.size, item.target.sha256) for item in plan.items}
        groups = {
            (group.size, group.sha256): required_names.intersection(group.files)
            for group in report.exact_duplicates
            if (group.size, group.sha256) in required_groups
        }
        records = {path: record for record in report.inventory if (path := record.path) in required_paths}
    else:
        groups = {
            (group.size, group.sha256): set(group.files) for group in report.exact_duplicates
        }
        records = {record.path: record for record in report.inventory}
    return groups, records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=100_000)
    parser.add_argument("--profile", choices=("sparse", "onegroup", "dense"), required=True)
    parser.add_argument("--method", choices=("full", "selected"), required=True)
    options = parser.parse_args()
    if options.count < 2 or options.count % 2:
        parser.error("--count must be a positive even integer of at least two")
    root = Path("/synthetic-cleanup")
    metadata = CleanupMetadata(0o600, 501, 20, 0, ())
    evidence = CleanupEvidence(root, (), (1, 2), 0, 0, metadata)
    directories = tuple(root / str(index) for index in range((options.count + 99) // 100))
    records = tuple(
        FileRecord(
            directory=directories[index // 100], name=f"{index}.bin",
            file=f"Disk/{index // 100}/{index}.bin",
            sha256=f"{0 if options.profile == 'onegroup' else index // 2:064x}",
            fingerprint=FileFingerprint(1, index + 1, 64, 0, 0, 1),
            cleanup=evidence, scan_root=root,
        )
        for index in range(options.count)
    )
    if options.profile == "onegroup":
        groups = (ExactDuplicateGroup(
            records[0].sha256, 64, tuple(record.file for record in records), len(records), 64 * (len(records) - 1),
        ),)
    else:
        groups = tuple(
            ExactDuplicateGroup(records[index].sha256, 64, (records[index].file, records[index + 1].file), 2, 64)
            for index in range(0, len(records), 2)
        )
    items = tuple(
        CleanupItem(records[index], records[index + 1])
        for index in range(0, len(records) if options.profile == "dense" else 2, 2)
    )
    report = ScanResult(datetime.now(UTC), (str(root),), records, groups, (), (), scan_roots=(root,))
    plan = CleanupPlan(items, report_created_utc=report.created_utc)
    targets = {item.target.path for item in items}
    gc.collect()
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = perf_counter()
    if options.method == "full":
        group_index = {(group.size, group.sha256): set(group.files) for group in report.exact_duplicates}
        record_index = {record.path: record for record in report.inventory}
    else:
        group_index, record_index = _plan_indexes(report, plan, targets)
    duration = perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 ** 2 if sys.platform == "darwin" else 1024
    for item in items:
        names = group_index[(item.target.size, item.target.sha256)]
        if item.keeper.file not in names or item.target.file not in names:
            raise RuntimeError("Missing selected group member")
        if record_index.get(item.keeper.path) != item.keeper or record_index.get(item.target.path) != item.target:
            raise RuntimeError("Missing selected record")
    print(json.dumps({
        "method": options.method, "profile": options.profile, "count": options.count,
        "selected": len(items), "groups_indexed": len(group_index), "records_indexed": len(record_index),
        "seconds": duration, "peak_rss_mib": after / divisor, "additional_peak_rss_mib": (after - before) / divisor,
        "platform": sys.platform, "python": sys.version.split()[0],
    }))


if __name__ == "__main__":
    main()
