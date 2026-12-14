from collections import Counter, defaultdict
from collections.abc import Sequence
from threading import Event

from core.errors import check_cancel
from models.scan_result import ExactDuplicateGroup, FileRecord, ZipContentGroup


def find_exact_duplicates(
    records: Sequence[FileRecord],
    cancel: Event,
) -> tuple[ExactDuplicateGroup, ...]:
    first_by_content: dict[tuple[int, str], FileRecord] = {}
    by_content: dict[tuple[int, str], list[FileRecord]] = {}
    for record in records:
        check_cancel(cancel)
        if record.sha256 is None:
            continue
        key = record.size, record.sha256
        if (members := by_content.get(key)) is not None:
            members.append(record)
        elif (first := first_by_content.pop(key, None)) is not None:
            by_content[key] = [first, record]
        else:
            first_by_content[key] = record
    duplicates: list[ExactDuplicateGroup] = []
    for (size, digest), members in by_content.items():
        check_cancel(cancel)
        observed: Counter[tuple[int, int]] = Counter()
        link_counts: dict[tuple[int, int], int] = {}
        names: list[str] = []
        for record in members:
            check_cancel(cancel)
            identity = record.fingerprint.identity
            observed[identity] += 1
            link_counts[identity] = record.fingerprint.links
            names.append(record.file)
        reclaimable = 0
        for identity, link_count in link_counts.items():
            check_cancel(cancel)
            reclaimable += observed[identity] >= link_count
        retained = int(reclaimable == len(observed))
        possible_bytes = size * max(reclaimable - retained, 0)
        duplicates.append(ExactDuplicateGroup(
            sha256=digest,
            size=size,
            files=tuple(names),
            distinct_file_identities=len(observed),
            possible_local_bytes=possible_bytes,
        ))
    check_cancel(cancel)
    return tuple(sorted(
        duplicates,
        key=lambda duplicate: (
            -duplicate.possible_local_bytes, duplicate.files
        ),
    ))


def find_zip_content_matches(
    records: Sequence[FileRecord],
    cancel: Event,
) -> tuple[ZipContentGroup, ...]:
    by_manifest: dict[str, list[FileRecord]] = defaultdict(list)
    for record in records:
        check_cancel(cancel)
        manifest = record.archive
        if record.sha256 is not None and manifest is not None and manifest.content_comparison_safe:
            by_manifest[manifest.content_sha256].append(record)
    matches: list[ZipContentGroup] = []
    for digest, members in by_manifest.items():
        check_cancel(cancel)
        if len({record.sha256 for record in members}) < 2:
            continue
        manifest = members[0].archive
        if manifest is not None:
            matches.append(ZipContentGroup(
                content_sha256=digest,
                files=tuple(members),
                entry_count=len(manifest.entries),
            ))
    check_cancel(cancel)
    return tuple(sorted(matches, key=lambda match: match.content_sha256))
