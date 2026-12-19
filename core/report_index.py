from array import array
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from os import name as os_name
from threading import Event
from types import MappingProxyType

from core.errors import check_cancel
from models.scan_result import ExactDuplicateGroup, FileRecord, ScanResult

type GroupKey = tuple[int, str]


def display_path(record: FileRecord) -> str:
    name = record.name
    if os_name != "posix" or not name or name in (".", "..") or "/" in name:
        return str(record.path)
    directory = str(record.directory)
    if directory == ".":
        return name
    return directory + ("" if directory.endswith("/") else "/") + name


@dataclass(frozen=True, slots=True)
class GroupPositions(Mapping[GroupKey, int]):
    groups: tuple[ExactDuplicateGroup, ...]
    _positions: Mapping[str, int]

    def __len__(self) -> int:
        return len(self._positions)

    def __iter__(self) -> Iterator[GroupKey]:
        for position in self._positions.values():
            group = self.groups[position]
            yield group.size, group.sha256

    def __getitem__(self, key: GroupKey) -> int:
        return self._positions[f"{key[0]}:{key[1]}"]

    def ordinals(self) -> Iterator[int]:
        return iter(self._positions.values())


def _earlier(record: FileRecord, keeper: FileRecord) -> bool:
    modified = record.fingerprint.modified_ns
    previous = keeper.fingerprint.modified_ns
    if modified != previous:
        return modified < previous
    if record.directory == keeper.directory:
        return record.name < keeper.name
    return display_path(record) < display_path(keeper)


@dataclass(frozen=True, slots=True, eq=False)
class ReportIndex:
    report: ScanResult
    by_name: Mapping[str, int]
    positions: GroupPositions
    member_data: bytes
    end_data: bytes
    group_data: bytes
    keeper_data: bytes
    mixed_data: bytes
    has_uniform_groups: bool
    has_uniform_aliases: bool
    distinct_paths: bool

    @classmethod
    def build(
        cls,
        report: ScanResult,
        groups: Sequence[ExactDuplicateGroup],
        by_name: dict[str, int],
        cancel: Event,
    ) -> ReportIndex:
        members = array("Q")
        ends = array("Q", [0])
        positions = {}
        group_rows = array("q", [-1]) * len(report.inventory)
        keepers = array("q")
        mixed = array("Q")
        has_uniform_groups = False
        has_uniform_aliases = False
        distinct_paths = os_name == "posix" and groups is report.exact_duplicates
        directories = {}
        records = report.inventory
        for position, group in enumerate(groups):
            check_cancel(cancel)
            positions[f"{group.size}:{group.sha256}"] = position
            distinct_paths &= len(group.files) >= 2
            first = records[by_name[group.files[0]]]
            metadata = first.cleanup.metadata if first.cleanup is not None else None
            first_identity = first.fingerprint
            homogeneous = metadata is not None
            independent = False
            keeper = first
            keeper_ordinal = by_name[first.file]
            for name in group.files:
                check_cancel(cancel)
                ordinal = by_name[name]
                members.append(ordinal)
                record = records[ordinal]
                group_rows[ordinal] = position
                if homogeneous:
                    fingerprint = record.fingerprint
                    if record.cleanup is None or fingerprint.links != 1 or record.cleanup.metadata != metadata:
                        homogeneous = False
                    else:
                        independent |= (fingerprint.device != first_identity.device
                                        or fingerprint.inode != first_identity.inode)
                        if _earlier(record, keeper):
                            keeper, keeper_ordinal = record, ordinal
                if distinct_paths:
                    directory = directories.get(record.directory)
                    if directory is None:
                        directory = directories[record.directory] = set()
                    leaf = record.name
                    if (not leaf or leaf in (".", "..") or "/" in leaf or leaf in directory
                            or record.size != group.size or record.sha256 != group.sha256):
                        distinct_paths = False
                    directory.add(leaf)
            ends.append(len(members))
            if homogeneous and independent:
                keepers.append(keeper_ordinal)
                has_uniform_groups = True
                has_uniform_aliases |= group.distinct_file_identities < len(group.files)
            else:
                keepers.append(-1)
                mixed.append(position)
        distinct_paths &= len(positions) == len(groups)
        return cls(report, MappingProxyType(by_name), GroupPositions(report.exact_duplicates, MappingProxyType(positions)),
                   members.tobytes(), ends.tobytes(), group_rows.tobytes(), keepers.tobytes(), mixed.tobytes(),
                   has_uniform_groups, has_uniform_aliases, distinct_paths)

    def members(self, position: int) -> memoryview:
        ends = memoryview(self.end_data).cast("Q")
        return memoryview(self.member_data).cast("Q")[ends[position]:ends[position + 1]]

    def ordinal(self, record: FileRecord) -> int | None:
        ordinal = self.by_name.get(record.file)
        if ordinal is not None and self.report.inventory[ordinal] is record:
            return ordinal
        return None
