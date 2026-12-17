from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from models.cleanup import CleanupItem, CleanupMode, CleanupPlan
from models.scan_result import CleanupMetadata, FileRecord, ScanResult, ScanScope

type GroupKey = tuple[int, str]
type VariantKey = tuple[GroupKey, CleanupMetadata]

LAST_USED_ATTRIBUTES = frozenset({b"com.apple.lastuseddate", b"com.apple.lastuseddate#PS"})


def _variant(record: FileRecord, mode: CleanupMode) -> VariantKey | None:
    if record.sha256 is None or record.cleanup is None or record.fingerprint.links != 1:
        return None
    metadata = record.cleanup.metadata
    if mode == CleanupMode.CONTENT:
        attributes = tuple(
            (name, value) for name, value in metadata.attributes if name not in LAST_USED_ATTRIBUTES
        )
        if attributes != metadata.attributes:
            metadata = replace(metadata, attributes=attributes)
    return (record.size, record.sha256), metadata


def compatible(
    keeper: FileRecord, target: FileRecord, mode: CleanupMode = CleanupMode.STRICT,
) -> bool:
    variant = _variant(keeper, mode)
    return (
        variant is not None
        and variant == _variant(target, mode)
        and keeper.path != target.path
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


class CleanupSelection:
    def __init__(self, report: ScanResult, mode: CleanupMode = CleanupMode.STRICT) -> None:
        names = {name for group in report.exact_duplicates for name in group.files}
        records = {record.file: record for record in report.inventory if record.file in names} if names else {}
        self.mode = mode
        self.report_created_utc = report.created_utc
        self.groups: dict[GroupKey, tuple[FileRecord, ...]] = {}
        self.variants: dict[Path, VariantKey] = {}
        self.keepers: dict[VariantKey, FileRecord] = {}
        self.selected: dict[Path, FileRecord] = {}
        self.selected_identities: set[tuple[int, int]] = set()
        self.logical_bytes = 0
        self.eligible_groups: set[GroupKey] = set()
        self.blockers: dict[Path, str] = {}
        self.blocker_details: dict[Path, str] = {}
        for group in report.exact_duplicates:
            key = group.size, group.sha256
            members = tuple(
                record for name in group.files if (record := records.get(name)) is not None
                and (record.size, record.sha256) == key
            )
            if len(members) < 2:
                continue
            self.groups[key] = members
            self._prepare_group(key, members)

    def _prepare_group(self, key: GroupKey, members: tuple[FileRecord, ...]) -> None:
        variants: dict[VariantKey, tuple[VariantKey, list[FileRecord]]] = {}
        for record in members:
            path = record.path
            if (variant := _variant(record, self.mode)) is not None:
                canonical, copies = variants.setdefault(variant, (variant, []))
                self.variants[path] = canonical
                copies.append(record)
            elif record.fingerprint.links != 1:
                self.blockers[path] = "Жёсткая ссылка"
            else:
                self.blockers[path] = record.cleanup_blocker or "Нет подтверждённых данных проверки файла"
        representatives = []
        for variant, (_, copies) in variants.items():
            keeper = min(copies, key=lambda record: (record.fingerprint.modified_ns, str(record.path)))
            independent = len({record.fingerprint.identity for record in copies}) > 1
            representatives.append((not independent, keeper, variant))
            if independent:
                self.keepers[variant] = keeper
                self.eligible_groups.add(key)
        representatives.sort(key=lambda member: (member[0], member[1].fingerprint.modified_ns, str(member[1].path)))
        for variant, (_, copies) in variants.items():
            keeper = self.keepers.get(variant)
            if keeper is not None:
                self._mark_aliases(copies, keeper)
                continue
            reference = next((record for _, record, other in representatives if other != variant), None)
            for record in copies:
                path = record.path
                if reference is None:
                    self.blockers[path] = "Нет другой копии с независимым inode или доступными метаданными"
                else:
                    summary, detail = _difference(reference, record)
                    self.blockers[path] = summary
                    self.blocker_details[path] = f"Сохраняется единственный экземпляр этой разновидности. {detail}"

    def _mark_aliases(self, copies: Iterable[FileRecord], keeper: FileRecord) -> None:
        keeper_path = keeper.path
        keeper_identity = keeper.fingerprint.identity
        for record in copies:
            path = record.path
            self.blockers.pop(path, None)
            if path != keeper_path and record.fingerprint.identity == keeper_identity:
                self.blockers[path] = "Пути указывают на один файл"

    def _keeper_for_path(self, path: Path) -> FileRecord | None:
        variant = self.variants.get(path)
        return self.keepers.get(variant) if variant is not None else None

    def keeper_for(self, record: FileRecord) -> FileRecord | None:
        return self._keeper_for_path(record.path)

    def _can_select_path(self, path: Path) -> bool:
        keeper = self._keeper_for_path(path)
        return keeper is not None and path != keeper.path and path not in self.blockers

    def can_select(self, record: FileRecord) -> bool:
        return self._can_select_path(record.path)

    def set_keeper(self, record: FileRecord) -> None:
        variant = self.variants.get(record.path)
        if variant is None or variant not in self.keepers or record not in self.groups[variant[0]]:
            return
        self.keepers[variant] = record
        copies = tuple(member for member in self.groups[variant[0]] if self.variants.get(member.path) == variant)
        self._mark_aliases(copies, record)
        for member in copies:
            if not self.can_select(member):
                self.set_selected(member, False)

    def set_selected(self, record: FileRecord, enabled: bool) -> bool:
        path = record.path
        if enabled:
            if not self._can_select_path(path):
                return False
            if path not in self.selected:
                identity = record.fingerprint.identity
                if identity in self.selected_identities:
                    return False
                self.selected[path] = record
                self.selected_identities.add(identity)
                self.logical_bytes += record.size
        elif (previous := self.selected.pop(path, None)) is not None:
            self.selected_identities.remove(previous.fingerprint.identity)
            self.logical_bytes -= previous.size
        return True

    def select_extras(self, key: GroupKey | None = None) -> None:
        for group in self.groups if key is None else (key,):
            for target in self.groups.get(group, ()):
                self.set_selected(target, True)

    def clear(self) -> None:
        self.selected.clear()
        self.selected_identities.clear()
        self.logical_bytes = 0

    def plan(self) -> CleanupPlan:
        return CleanupPlan(tuple(
            CleanupItem(self.keepers[self.variants[path]], self.selected[path])
            for path in sorted(self.selected, key=str)
        ), self.mode, self.report_created_utc)


def _verify_report_membership(
    report: ScanResult,
    targets: dict[Path, FileRecord],
    expected_keepers: dict[Path, FileRecord],
    required_groups: dict[GroupKey, set[str]],
) -> None:
    for record in reversed(report.inventory):
        path = record.path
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
        names = required_groups.pop((group.size, group.sha256), None)
        if names is not None:
            for name in group.files:
                names.discard(name)
                if not names:
                    break
            if names:
                raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
        if not required_groups:
            break
    if required_groups:
        raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")


def validate_plan(report: ScanResult, plan: CleanupPlan) -> None:
    if report.scope != ScanScope.FOLDERS:
        raise ValueError("Для очистки просканируйте явно выбранные папки.")
    if plan.report_created_utc is not None and plan.report_created_utc != report.created_utc:
        raise ValueError("План очистки относится к предыдущему сканированию.")
    if not plan.items:
        raise ValueError("Нет выбранных файлов")
    if not isinstance(plan.mode, CleanupMode):
        raise ValueError("Неизвестный режим очистки")
    roots = set(report.scan_roots)
    targets = {item.target.path: item.target for item in plan.items}
    identities = {item.target.fingerprint.identity for item in plan.items}
    if len(targets) != len(plan.items) or len(identities) != len(plan.items):
        raise ValueError("Пути в плане повторяются")
    keepers: dict[VariantKey, Path] = {}
    expected_keepers: dict[Path, FileRecord] = {}
    required_groups: dict[GroupKey, set[str]] = {}
    for item in plan.items:
        keeper, target = item.keeper, item.target
        keeper_path = keeper.path
        variant = _variant(target, plan.mode)
        if (
            variant is None or keeper_path in targets or keeper.fingerprint.identity in identities
            or not compatible(keeper, target, plan.mode)
            or keeper.cleanup is None or keeper.cleanup.root not in roots
            or target.cleanup is None or target.cleanup.root not in roots
            or keepers.setdefault(variant, keeper_path) != keeper_path
            or expected_keepers.setdefault(keeper_path, keeper) != keeper
        ):
            raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")
        required_groups.setdefault(variant[0], set()).update((keeper.file, target.file))
    del identities, keepers
    _verify_report_membership(report, targets, expected_keepers, required_groups)
