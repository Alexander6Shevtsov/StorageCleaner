from array import array
from collections.abc import Iterable, Iterator, Mapping
from copy import copy
from dataclasses import replace
from datetime import datetime
from os import name as os_name
from pathlib import Path
from threading import Event

from core.errors import check_cancel

from core.report_index import ReportIndex, display_path
from models.cleanup import CleanupItem, CleanupMode, CleanupPlan, IndexedCleanupItems
from models.scan_result import CleanupMetadata, FileRecord, ScanResult, ScanScope

type GroupKey = tuple[int, str]
type VariantKey = tuple[GroupKey, CleanupMetadata]

LAST_USED_ATTRIBUTES = frozenset({b"com.apple.lastuseddate", b"com.apple.lastuseddate#PS"})


def _variant(record: FileRecord, mode: CleanupMode) -> VariantKey | None:
    if record.sha256 is None or record.cleanup is None or record.fingerprint.links != 1:
        return None
    metadata = record.cleanup.metadata
    if mode == CleanupMode.CONTENT and metadata.attributes:
        attributes = tuple(
            (name, value) for name, value in metadata.attributes if name not in LAST_USED_ATTRIBUTES
        )
        if attributes != metadata.attributes:
            metadata = replace(metadata, attributes=attributes)
    return (record.size, record.sha256), metadata


def _validation_path(record: FileRecord) -> str | Path:
    return display_path(record) if os_name == "posix" else record.path


def compatible(
    keeper: FileRecord, target: FileRecord, mode: CleanupMode = CleanupMode.STRICT,
) -> bool:
    variant = _variant(keeper, mode)
    return (
        variant is not None
        and variant == _variant(target, mode)
        and _validation_path(keeper) != _validation_path(target)
        and keeper.fingerprint.identity != target.fingerprint.identity
    )


def different_attributes(keeper: FileRecord, target: FileRecord) -> tuple[bytes, ...]:
    if keeper.cleanup is None or target.cleanup is None:
        return ()
    kept = dict(keeper.cleanup.metadata.attributes)
    found = dict(target.cleanup.metadata.attributes)
    return tuple(name for name in sorted(kept.keys() | found.keys()) if kept.get(name) != found.get(name))


def _difference(keeper: FileRecord, record: FileRecord) -> tuple[str, str]:
    kept = keeper.cleanup
    found = record.cleanup
    if kept is None or found is None:
        return "Нет сопоставимых метаданных", ""
    first, second = kept.metadata, found.metadata
    differences = different_attributes(keeper, record)
    reasons = []
    if (first.mode, first.owner, first.group, first.flags) != (second.mode, second.owner, second.group, second.flags):
        reasons.append("Отличаются права, владелец, группа или флаги")
    if b"com.apple.ResourceFork" in differences:
        reasons.append("Отличается resource fork")
    if any(name != b"com.apple.ResourceFork" for name in differences):
        reasons.append("Отличаются расширенные атрибуты")
    if not reasons:
        return "Нет другой копии с независимым inode", ""
    summary = ". ".join(reasons)
    names = ", ".join(repr(name.decode("utf-8", "backslashreplace")) for name in differences)
    attributes = f" Атрибуты с различиями: {names}." if differences else ""
    return summary, f"{summary}.{attributes} Сравнение с {str(keeper.path)!r}."


type FileKey = int | Path


class IndexedGroups(Mapping[GroupKey, tuple[FileRecord, ...]]):
    def __init__(self, index: ReportIndex) -> None:
        self.index = index

    def __len__(self) -> int:
        return len(self.index.positions)

    def __iter__(self) -> Iterator[GroupKey]:
        return iter(self.index.positions)

    def __getitem__(self, key: GroupKey) -> tuple[FileRecord, ...]:
        records = self.index.report.inventory
        return tuple(records[ordinal] for ordinal in self.index.members(self.index.positions[key]))


class CleanupSelection:
    def __init__(
        self, report: ScanResult, mode: CleanupMode = CleanupMode.STRICT, *, cancel: Event | None = None,
        index: ReportIndex | None = None,
    ) -> None:
        cancel = Event() if cancel is None else cancel
        self.index = index if index is not None and index.report is report and index.distinct_paths else None
        if self.index is not None:
            self._initialize(IndexedGroups(self.index), report.created_utc, mode, cancel)
            return
        names = set()
        for group in report.exact_duplicates:
            for name in group.files:
                check_cancel(cancel)
                names.add(name)
        records = {}
        if names:
            for record in report.inventory:
                check_cancel(cancel)
                if record.file in names:
                    records[record.file] = record
        groups = {}
        for group in report.exact_duplicates:
            key = group.size, group.sha256
            matched = []
            for name in group.files:
                check_cancel(cancel)
                record = records.get(name)
                if record is not None and (record.size, record.sha256) == key:
                    matched.append(record)
            members = tuple(matched)
            if len(members) < 2:
                continue
            groups[key] = members
        self._initialize(groups, report.created_utc, mode, cancel)

    def with_mode(self, mode: CleanupMode, cancel: Event) -> CleanupSelection:
        check_cancel(cancel)
        if self._mode_invariant and not self._keeper_changed:
            selection = copy(self)
            selection.mode = mode
            selection.keepers = self.keepers.copy()
            selection._keeper_overrides = self._keeper_overrides.copy()
            selection._blockers = self._blockers.copy()
            selection._selected = {}
            selection.selected_identities = set()
            selection.logical_bytes = 0
            return selection
        selection = object.__new__(CleanupSelection)
        selection.index = self.index
        selection._initialize(self.groups, self.report_created_utc, mode, cancel)
        return selection

    def _initialize(
        self, groups: Mapping[GroupKey, tuple[FileRecord, ...]], created: datetime, mode: CleanupMode, cancel: Event,
    ) -> None:
        self.mode = mode
        self._mode_invariant = True
        self._keeper_changed = False
        self.report_created_utc = created
        self.groups = groups
        self.variants: dict[FileKey, VariantKey] = {}
        self.keepers: dict[VariantKey, FileRecord] = {}
        self._keeper_overrides: dict[int, int] = {}
        self._indexed_keepers: memoryview | None = None
        self._indexed_group_rows: memoryview | None = None
        self._selected: dict[FileKey, FileRecord] = {}
        self.selected_identities: set[tuple[int, int]] = set()
        self.logical_bytes = 0
        self._bulk_template: tuple[dict[FileKey, FileRecord], set[tuple[int, int]], int] | None = None
        self._eligible_groups: set[GroupKey | int] = set()
        self._blockers: dict[FileKey, str] = {}
        self._blocker_details: dict[FileKey, str] = {}
        if self.index is None:
            for key, members in groups.items():
                check_cancel(cancel)
                self._prepare_group(key, members, cancel)
            return
        self._indexed_keepers = memoryview(self.index.keeper_data).cast("q")
        self._indexed_group_rows = memoryview(self.index.group_data).cast("q")
        report = self.index.report
        for position in memoryview(self.index.mixed_data).cast("Q"):
            check_cancel(cancel)
            group = report.exact_duplicates[position]
            key = group.size, group.sha256
            self._prepare_group(key, groups[key], cancel)
        check_cancel(cancel)

    def _selection_variant(self, record: FileRecord) -> VariantKey | None:
        variant = _variant(record, self.mode)
        if self._mode_invariant and variant is not None and record.cleanup is not None:
            attributes = record.cleanup.metadata.attributes
            if attributes:
                self._mode_invariant = not any(name in LAST_USED_ATTRIBUTES for name, _ in attributes)
        return variant

    def _prepare_group(self, key: GroupKey, members: tuple[FileRecord, ...], cancel: Event) -> None:
        variants: dict[VariantKey, tuple[VariantKey, list[FileRecord]]] = {}
        for record in members:
            check_cancel(cancel)
            path = self._key(record)
            assert path is not None
            if (variant := self._selection_variant(record)) is not None:
                entry = variants.get(variant)
                if entry is None:
                    entry = variants[variant] = variant, []
                canonical, copies = entry
                self.variants[path] = canonical
                copies.append(record)
            elif record.fingerprint.links != 1:
                self._blockers[path] = "Жёсткая ссылка"
            else:
                self._blockers[path] = record.cleanup_blocker or "Нет подтверждённых данных проверки файла"
        representatives = []
        for variant, (_, copies) in variants.items():
            keeper = min(copies, key=lambda record: (record.fingerprint.modified_ns, display_path(record)))
            identity = copies[0].fingerprint
            independent = any(copy.fingerprint.device != identity.device or copy.fingerprint.inode != identity.inode
                              for copy in copies)
            representatives.append((not independent, keeper, variant))
            if independent:
                self.keepers[variant] = keeper
                position = self.index.positions[key] if self.index is not None else key
                self._eligible_groups.add(position)
        if any(blocked for blocked, _, _ in representatives):
            representatives.sort(
                key=lambda member: (member[0], member[1].fingerprint.modified_ns, display_path(member[1]))
            )
        for variant, (_, copies) in variants.items():
            keeper = self.keepers.get(variant)
            if keeper is not None:
                self._mark_aliases(copies, keeper, cancel)
                continue
            reference = next((record for _, record, other in representatives if other != variant), None)
            for record in copies:
                check_cancel(cancel)
                path = self._key(record)
                assert path is not None
                if reference is None:
                    self._blockers[path] = "Нет другой копии с независимым inode или доступными метаданными"
                else:
                    summary, detail = _difference(reference, record)
                    self._blockers[path] = summary
                    self._blocker_details[path] = f"Сохраняется единственный экземпляр этой разновидности. {detail}"

    def _mark_aliases(
        self, copies: Iterable[FileRecord], keeper: FileRecord, cancel: Event | None = None,
    ) -> None:
        keeper_path = self._key(keeper)
        keeper_identity = keeper.fingerprint
        for record in copies:
            if cancel is not None:
                check_cancel(cancel)
            path = self._key(record)
            assert path is not None
            self._blockers.pop(path, None)
            fingerprint = record.fingerprint
            if (path != keeper_path and fingerprint.device == keeper_identity.device
                    and fingerprint.inode == keeper_identity.inode):
                self._blockers[path] = "Пути указывают на один файл"

    def _key(self, record: FileRecord) -> FileKey | None:
        if self.index is not None:
            return self.index.ordinal(record)
        return record.path

    def _keeper_for_key(self, key: FileKey) -> FileRecord | None:
        default = self._indexed_keeper(key)
        if default is not None:
            return self.index.report.inventory[self._keeper_overrides.get(default, default)]
        variant = self.variants.get(key)
        return self.keepers.get(variant) if variant is not None else None

    def _indexed_keeper(self, key: FileKey | None) -> int | None:
        if isinstance(key, int) and self._indexed_group_rows is not None:
            group = self._indexed_group_rows[key]
            if group >= 0:
                ordinal = self._indexed_keepers[group]
                if ordinal >= 0:
                    return ordinal
        return None

    def keeper_for(self, record: FileRecord) -> FileRecord | None:
        key = self._key(record)
        return self._keeper_for_key(key) if key is not None else None

    def _can_select_key(self, key: FileKey) -> bool:
        keeper = self._keeper_for_key(key)
        if keeper is None or key == self._key(keeper) or key in self._blockers:
            return False
        if isinstance(key, int):
            record = self.index.report.inventory[key]
            fingerprints = record.fingerprint, keeper.fingerprint
            return fingerprints[0].device != fingerprints[1].device or fingerprints[0].inode != fingerprints[1].inode
        return True

    def can_select(self, record: FileRecord) -> bool:
        key = self._key(record)
        return key is not None and self._can_select_key(key)

    def is_selected(self, record: FileRecord) -> bool:
        return self._key(record) in self._selected

    @property
    def selected_count(self) -> int:
        return len(self._selected)

    @property
    def selected(self) -> dict[Path, FileRecord]:
        if self.index is None:
            return self._selected
        return {record.path: record for record in self._selected.values()}

    @property
    def has_blockers(self) -> bool:
        return bool(self._blockers or (self.index is not None and self.index.has_uniform_aliases))

    def _path_messages(self, messages: dict[FileKey, str]) -> dict[Path, str]:
        if self.index is None:
            return messages
        return {self.index.report.inventory[key].path: message for key, message in messages.items()}

    @property
    def blockers(self) -> dict[Path, str]:
        blockers = self._path_messages(self._blockers)
        if self.index is not None and self.index.has_uniform_aliases:
            for group, keeper in enumerate(self._indexed_keepers):
                if keeper < 0:
                    continue
                metadata = self.index.report.exact_duplicates[group]
                if metadata.distinct_file_identities == len(metadata.files):
                    continue
                records = self.index.report.inventory
                for ordinal in self.index.members(group):
                    record = records[ordinal]
                    reason = self.blocker_for(record)
                    if reason:
                        blockers[record.path] = reason
        return blockers

    @property
    def blocker_details(self) -> dict[Path, str]:
        return self._path_messages(self._blocker_details)

    def blocker_for(self, record: FileRecord, *, detailed: bool = False) -> str:
        key = self._key(record)
        summary = self._blockers.get(key, "")
        if not summary and self._indexed_keeper(key) is not None:
            keeper = self._keeper_for_key(key)
            if keeper is not None and keeper is not record and keeper.fingerprint.identity == record.fingerprint.identity:
                summary = "Пути указывают на один файл"
        return self._blocker_details.get(key, summary) if detailed else summary

    def copy_for_work(self, *, selecting: bool = False) -> CleanupSelection:
        work = copy(self)
        work._selected = self._selected.copy()
        work.keepers = self.keepers.copy()
        work._keeper_overrides = self._keeper_overrides.copy()
        if selecting:
            work.selected_identities = self.selected_identities.copy()
            work._blockers = self._blockers.copy()
        return work

    def set_keeper(self, record: FileRecord) -> None:
        key = self._key(record)
        default = self._indexed_keeper(key)
        if default is not None:
            self._keeper_overrides[default] = key
            copies = self.groups[(record.size, record.sha256)]
        else:
            variant = self.variants.get(key) if key is not None else None
            if variant is None or variant not in self.keepers or record not in self.groups[variant[0]]:
                return
            self.keepers[variant] = record
            copies = tuple(member for member in self.groups[variant[0]] if self.variants.get(self._key(member)) == variant)
        self._keeper_changed = True
        self._bulk_template = None
        self._mark_aliases(copies, record)
        for member in copies:
            if not self.can_select(member):
                self.set_selected(member, False)

    def set_selected(self, record: FileRecord, enabled: bool) -> bool:
        key = self._key(record)
        return key is not None and self._set_selected(key, record, enabled)

    def _set_selected(self, key: FileKey, record: FileRecord, enabled: bool) -> bool:
        if enabled:
            if not self._can_select_key(key):
                return False
            if key not in self._selected:
                identity = record.fingerprint.identity
                if identity in self.selected_identities:
                    return False
                self._selected[key] = record
                self.selected_identities.add(identity)
                self.logical_bytes += record.size
        elif (previous := self._selected.pop(key, None)) is not None:
            self.selected_identities.remove(previous.fingerprint.identity)
            self.logical_bytes -= previous.size
        return True

    @property
    def has_eligible_groups(self) -> bool:
        return bool(self._eligible_groups or (self.index is not None and self.index.has_uniform_groups))

    def _position_is_eligible(self, position: int | None) -> bool:
        return position is not None and (self._indexed_keepers[position] >= 0 or position in self._eligible_groups)

    def group_is_eligible(self, key: GroupKey | None) -> bool:
        if key is None:
            return False
        if self.index is not None:
            return self._position_is_eligible(self.index.positions.get(key))
        return key in self._eligible_groups

    def select_extras(self, key: GroupKey | None = None, *, cancel: Event | None = None) -> None:
        cacheable = key is None and cancel is not None and not self._selected
        if cacheable and self._bulk_template is not None:
            check_cancel(cancel)
            targets, identities, total = self._bulk_template
            self._selected = targets.copy()
            self.selected_identities = identities.copy()
            self.logical_bytes = total
            return
        if self.index is not None:
            records = self.index.report.inventory
            positions = self.index.positions.ordinals() if key is None else (self.index.positions.get(key),)
            for position in positions:
                if not self._position_is_eligible(position):
                    continue
                for ordinal in self.index.members(position):
                    if cancel is not None:
                        check_cancel(cancel)
                    self._set_selected(ordinal, records[ordinal], True)
        else:
            for group in self.groups if key is None else (key,):
                if group not in self._eligible_groups:
                    continue
                for target in self.groups.get(group, ()):
                    if cancel is not None:
                        check_cancel(cancel)
                    self.set_selected(target, True)
        if cacheable:
            check_cancel(cancel)
            self._bulk_template = self._selected.copy(), self.selected_identities.copy(), self.logical_bytes

    def apply_bulk_selection(self, result: CleanupSelection) -> None:
        self._selected = result._selected
        self.selected_identities = result.selected_identities
        self.logical_bytes = result.logical_bytes
        self._bulk_template = result._bulk_template

    def clear(self) -> None:
        self._selected.clear()
        self.selected_identities.clear()
        self.logical_bytes = 0

    def plan(self) -> CleanupPlan:
        order = sorted(self._selected, key=lambda member: display_path(self._selected[member]))
        if self.index is not None:
            ordinals = array("Q")
            for key in order:
                keeper = self._keeper_for_key(key)
                ordinal = self.index.ordinal(keeper) if keeper is not None else None
                if ordinal is None:
                    raise ValueError("Для выбранного файла не найдена сохраняемая копия")
                ordinals.append(ordinal)
                ordinals.append(key)
            items = IndexedCleanupItems(self.index.report.inventory, ordinals.tobytes(), self.logical_bytes)
            return CleanupPlan(items, self.mode, self.report_created_utc)
        items = []
        for key in order:
            keeper = self._keeper_for_key(key)
            if keeper is None:
                raise ValueError("Для выбранного файла не найдена сохраняемая копия")
            items.append(CleanupItem(keeper, self._selected[key]))
        return CleanupPlan(tuple(items), self.mode, self.report_created_utc)


def _verify_report_membership(
    report: ScanResult,
    targets: dict[str | Path, FileRecord],
    expected_keepers: dict[str | Path, FileRecord],
    required_groups: dict[GroupKey, set[str]],
    cancel: Event,
) -> None:
    for record in reversed(report.inventory):
        check_cancel(cancel)
        path = _validation_path(record)
        expected = targets.pop(path, None)
        if expected is None:
            expected = expected_keepers.pop(path, None)
        if expected is not None and record != expected:
            raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
        if not targets and not expected_keepers:
            break
    if targets or expected_keepers:
        raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
    for group in reversed(report.exact_duplicates):
        check_cancel(cancel)
        names = required_groups.pop((group.size, group.sha256), None)
        if names is not None:
            for name in group.files:
                check_cancel(cancel)
                names.discard(name)
                if not names:
                    break
            if names:
                raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
        if not required_groups:
            break
    if required_groups:
        raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")


def validate_plan(report: ScanResult, plan: CleanupPlan, *, cancel: Event | None = None) -> None:
    cancel = Event() if cancel is None else cancel
    check_cancel(cancel)
    if report.scope != ScanScope.FOLDERS:
        raise ValueError("Для очистки просканируйте явно выбранные папки.")
    if plan.report_created_utc is not None and plan.report_created_utc != report.created_utc:
        raise ValueError("План очистки относится к предыдущему сканированию.")
    if not plan.items:
        raise ValueError("Нет выбранных файлов")
    if not isinstance(plan.mode, CleanupMode):
        raise ValueError("Неизвестный режим очистки")
    roots = set(report.scan_roots)
    targets = {}
    identities = set()
    for item in plan.items:
        check_cancel(cancel)
        targets[_validation_path(item.target)] = item.target
        identities.add(item.target.fingerprint.identity)
    if len(targets) != len(plan.items) or len(identities) != len(plan.items):
        raise ValueError("Пути в плане повторяются")
    keepers: dict[VariantKey, str | Path] = {}
    expected_keepers: dict[str | Path, FileRecord] = {}
    required_groups: dict[GroupKey, set[str]] = {}
    for item in plan.items:
        check_cancel(cancel)
        keeper, target = item.keeper, item.target
        keeper_path = _validation_path(keeper)
        variant = _variant(target, plan.mode)
        if (
            variant is None or keeper_path in targets or keeper.fingerprint.identity in identities
            or _variant(keeper, plan.mode) != variant
            or keeper.cleanup is None or keeper.cleanup.root not in roots
            or target.cleanup is None or target.cleanup.root not in roots
            or keepers.setdefault(variant, keeper_path) != keeper_path
            or expected_keepers.setdefault(keeper_path, keeper) != keeper
        ):
            raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
        required_groups.setdefault(variant[0], set()).update((keeper.file, target.file))
    del identities, keepers
    _verify_report_membership(report, targets, expected_keepers, required_groups, cancel)
