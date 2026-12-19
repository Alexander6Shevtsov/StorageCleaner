from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from threading import Event
import unittest

from core.errors import ScanCancelled
from core.report_index import ReportIndex, display_path
from models.cleanup import CleanupItem, CleanupMode, CleanupPlan
from models.scan_result import (
    CleanupEvidence, CleanupMetadata, ExactDuplicateGroup, FileFingerprint, FileRecord, ScanResult, ScanScope,
)
from services.cleanup_plan import CleanupSelection, VariantKey, _variant, compatible, validate_plan
from tools.cleanup_plan_index_benchmark import _plan_indexes


def reference_validate_plan(report: ScanResult, plan: CleanupPlan) -> None:
    if report.scope != ScanScope.FOLDERS:
        raise ValueError("Для очистки просканируйте явно выбранные папки.")
    if plan.report_created_utc is not None and plan.report_created_utc != report.created_utc:
        raise ValueError("План очистки относится к предыдущему сканированию.")
    if not plan.items:
        raise ValueError("Нет выбранных файлов")
    if not isinstance(plan.mode, CleanupMode):
        raise ValueError("Неизвестный режим очистки")
    roots = set(report.scan_roots)
    targets = {item.target.path for item in plan.items}
    identities = {item.target.fingerprint.identity for item in plan.items}
    if len(targets) != len(plan.items) or len(identities) != len(plan.items):
        raise ValueError("Пути в плане повторяются")
    groups, records = _plan_indexes(report, plan, targets)
    keepers: dict[VariantKey, Path] = {}
    for item in plan.items:
        keeper, target = item.keeper, item.target
        keeper_path, target_path = keeper.path, target.path
        variant = _variant(target, plan.mode)
        names = groups.get((target.size, target.sha256), ())
        if (
            variant is None or keeper_path in targets or keeper.fingerprint.identity in identities
            or keeper.file not in names or target.file not in names
            or records.get(keeper_path) != keeper or records.get(target_path) != target
            or not compatible(keeper, target, plan.mode)
            or keeper.cleanup is None or keeper.cleanup.root not in roots
            or target.cleanup is None or target.cleanup.root not in roots
            or keepers.setdefault(variant, keeper_path) != keeper_path
        ):
            raise ValueError("План не соответствует исходному сканированию или выбору сохраняемого файла")


class CleanupPlanIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path("/synthetic-cleanup")
        metadata = CleanupMetadata(0o600, 501, 20, 0, ())
        evidence = CleanupEvidence(self.root, (), (1, 2), 0, 0, metadata)
        self.records = tuple(
            FileRecord(
                directory=self.root, name=f"{index:04d}.bin", file=f"Disk/{index:04d}.bin",
                sha256=f"{index // 2:064x}",
                fingerprint=FileFingerprint(1, index + 1, 64, 0, 0, 1),
                cleanup=evidence, scan_root=self.root,
            )
            for index in range(24)
        )
        self.groups = tuple(
            ExactDuplicateGroup(keeper.sha256, 64, (keeper.file, target.file), 2, 64)
            for keeper, target in zip(self.records[::2], self.records[1::2], strict=True)
        )
        self.report = ScanResult(
            datetime.now(UTC), (str(self.root),), self.records, self.groups, (), (),
            scan_roots=(self.root,),
        )
        self.item = CleanupItem(self.records[0], self.records[1])
        self.plan = CleanupPlan((self.item,), report_created_utc=self.report.created_utc)

    def test_indexed_plan_matches_disjoint_metadata_variants_and_rejects_stale_records(self) -> None:
        dated, alias = self.records[1], self.records[3]
        evidence = dated.cleanup
        metadata = replace(evidence.metadata, attributes=((b"com.apple.lastuseddate", b"modified"),))
        dated = replace(dated, cleanup=replace(evidence, metadata=metadata))
        alias = replace(alias, fingerprint=self.records[2].fingerprint)
        groups = list(self.groups)
        groups[1] = replace(groups[1], distinct_file_identities=1)
        records = (self.records[0], dated, self.records[2], alias, *self.records[4:])
        report = replace(self.report, inventory=records, exact_duplicates=tuple(groups))
        index = ReportIndex.build(report, report.exact_duplicates, {r.file: i for i, r in enumerate(records)}, Event())
        for mode in CleanupMode:
            legacy = CleanupSelection(report, mode)
            indexed = CleanupSelection(report, mode, index=index)
            legacy.select_extras()
            indexed.select_extras()
            self.assertEqual(tuple(indexed.plan().items), legacy.plan().items)
            self.assertEqual(indexed.blockers, legacy.blockers)
            self.assertEqual(indexed.blocker_details, legacy.blocker_details)
            self.assertFalse(indexed.can_select(replace(dated)))
            validate_plan(report, indexed.plan())

    def test_display_path_matches_pathlib_with_absolute_and_unusual_components(self) -> None:
        for directory in (Path("."), Path("/"), Path("//"), Path("/first//second"), Path("relative")):
            for name in ("", ".", "..", ".profile", "File Name", "nested/file", "/different/file", "e\u0301"):
                with self.subTest(directory=directory, name=name):
                    record = replace(self.records[0], directory=directory, name=name)
                    self.assertEqual(display_path(record), str(record.path))

    def test_selection_plan_preserves_paths_order_and_keeper_changes(self) -> None:
        for mode in CleanupMode:
            with self.subTest(mode=mode):
                selection = CleanupSelection(self.report, mode)
                selection.select_extras()
                expected = self.records[1::2]
                self.assertEqual(tuple(selection.selected.values()), expected)
                self.assertEqual(selection.logical_bytes, len(expected) * 64)
                self.assertFalse(selection.set_selected(self.records[0], True))
                self.assertTrue(selection.set_selected(self.records[1], True))
                self.assertEqual(selection.logical_bytes, len(expected) * 64)
                selection.set_keeper(self.records[1])
                self.assertFalse(selection.can_select(self.records[1]))
                self.assertTrue(selection.can_select(self.records[0]))
                selection.select_extras((64, self.records[0].sha256))
                plan = selection.plan()
                self.assertEqual(
                    tuple(item.target for item in plan.items),
                    (self.records[0], *expected[1:]),
                )
                self.assertEqual(plan.items[0].keeper, self.records[1])
                validate_plan(self.report, plan)
                selection.set_selected(self.records[0], False)
                self.assertNotIn(self.records[0].path, selection.selected)
                self.assertEqual(selection.logical_bytes, (len(expected) - 1) * 64)
                selection.clear()
                self.assertFalse(selection.selected_identities)
                self.assertEqual(selection.logical_bytes, 0)

    def test_mode_change_reuses_membership_and_resets_selection_and_custom_keeper(self) -> None:
        selection = CleanupSelection(self.report, CleanupMode.STRICT)
        selection.select_extras()
        content = selection.with_mode(CleanupMode.CONTENT, Event())
        self.assertIs(content.groups, selection.groups)
        self.assertFalse(content.selected)
        self.assertTrue(selection.selected)
        content.select_extras()
        validate_plan(self.report, content.plan())
        selection.set_keeper(self.records[1])
        rebuilt = selection.with_mode(CleanupMode.CONTENT, Event())
        self.assertFalse(rebuilt.selected)
        self.assertEqual(rebuilt.keeper_for(self.records[1]), self.records[0])
        self.assertEqual(selection.keeper_for(self.records[0]), self.records[1])

    def test_bulk_selection_template_preserves_mode_and_keeper_changes(self) -> None:
        selection = CleanupSelection(self.report, CleanupMode.STRICT)
        cancel = Event()
        selection.select_extras(cancel=cancel)
        first = selection.plan()
        selection.clear()
        switched = selection.with_mode(CleanupMode.CONTENT, cancel)
        switched.select_extras(cancel=cancel)
        self.assertEqual(switched.plan().items, first.items)
        validate_plan(self.report, switched.plan())

        switched.clear()
        switched.set_keeper(first.items[0].target)
        switched.select_extras(cancel=cancel)
        plan = switched.plan()
        self.assertIn(first.items[0].keeper, {item.target for item in plan.items})
        self.assertNotIn(first.items[0].target, {item.target for item in plan.items})
        validate_plan(self.report, plan)

        switched.clear()
        cancel.set()
        with self.assertRaises(ScanCancelled):
            switched.select_extras(cancel=cancel)
        self.assertFalse(switched.selected)

    def test_validate_plan_checks_cancellation_before_using_report(self) -> None:
        cancel = Event()
        cancel.set()
        with self.assertRaises(ScanCancelled):
            validate_plan(self.report, self.plan, cancel=cancel)

    def test_equivalent_members_share_variant_keys_without_changing_metadata_policy(self) -> None:
        digest = self.records[0].sha256
        records = tuple(replace(record, sha256=digest) for record in self.records)
        last_used = b"com.apple.lastuseddate"
        other_attr = b"com.example.attribute"
        original = records[0].cleanup.metadata
        for position, attributes in ((1, ((last_used, b"one"),)), (2, ((last_used, b"two"),)),
                                     (3, ((other_attr, b"value"),))):
            record = records[position]
            changed = replace(record, cleanup=replace(record.cleanup, metadata=replace(original, attributes=attributes)))
            records = (*records[:position], changed, *records[position + 1:])
        group = ExactDuplicateGroup(digest, 64, tuple(record.file for record in records),
                                    len(records), 64 * (len(records) - 1))
        report = replace(self.report, inventory=records, exact_duplicates=(group,))
        strict = CleanupSelection(report, CleanupMode.STRICT)
        content = strict.with_mode(CleanupMode.CONTENT, Event())
        self.assertIs(strict.variants[records[0].path], strict.variants[records[4].path])
        self.assertIsNot(strict.variants[records[0].path], strict.variants[records[1].path])
        for record in (records[1], records[2], records[4]):
            self.assertIs(content.variants[records[0].path], content.variants[record.path])
        self.assertNotEqual(content.variants[records[0].path], content.variants[records[3].path])
        self.assertIs(_variant(records[0], CleanupMode.CONTENT)[1], original)
        self.assertEqual(_variant(records[1], CleanupMode.CONTENT)[1], original)
        self.assertEqual(records[1].cleanup.metadata.attributes, ((last_used, b"one"),))
        strict.select_extras()
        content.select_extras()
        self.assertEqual(len(strict.selected), 20)
        self.assertEqual(len(content.selected), 22)
        self.assertNotIn(records[3].path, content.selected)
        for selection in (strict, content):
            validate_plan(report, selection.plan())

    def test_sparse_index_retains_only_relevant_paths_and_group_members(self) -> None:
        groups, records = _plan_indexes(self.report, self.plan, {self.item.target.path})
        self.assertEqual(groups, {(64, self.item.target.sha256): {self.item.keeper.file, self.item.target.file}})
        self.assertEqual(records, {self.item.keeper.path: self.item.keeper, self.item.target.path: self.item.target})
        validate_plan(self.report, self.plan)

    def test_large_group_index_does_not_copy_unselected_names(self) -> None:
        records = tuple(replace(record, sha256=self.item.keeper.sha256) for record in self.records)
        group = ExactDuplicateGroup(
            records[0].sha256, 64, tuple(record.file for record in records), len(records), 64 * (len(records) - 1),
        )
        report = replace(self.report, inventory=records, exact_duplicates=(group,))
        plan = replace(self.plan, items=(CleanupItem(records[0], records[1]),))
        groups, indexed = _plan_indexes(report, plan, {records[1].path})
        self.assertEqual(groups, {(64, records[0].sha256): {records[0].file, records[1].file}})
        self.assertEqual(len(indexed), 2)
        validate_plan(report, plan)

    def test_last_path_entry_preserves_original_validation_semantics(self) -> None:
        shadow = replace(self.item.keeper, file="Disk/other-label")
        with self.assertRaises(ValueError):
            validate_plan(replace(self.report, inventory=(*self.records, shadow)), self.plan)
        validate_plan(replace(self.report, inventory=(shadow, *self.records)), self.plan)

    def test_last_group_entry_preserves_original_validation_semantics(self) -> None:
        shadow = replace(self.groups[0], files=(self.item.target.file,))
        with self.assertRaises(ValueError):
            validate_plan(replace(self.report, exact_duplicates=(*self.groups, shadow)), self.plan)
        validate_plan(replace(self.report, exact_duplicates=(shadow, *self.groups)), self.plan)

    def test_sparse_index_rejects_missing_or_changed_records_and_membership(self) -> None:
        for report in (
            replace(self.report, inventory=self.records[1:]),
            replace(self.report, exact_duplicates=self.groups[1:]),
            replace(self.report, scan_roots=(self.root / "other",)),
            replace(self.report, scope=ScanScope.MAC),
        ):
            with self.subTest(report=report.scope), self.assertRaises(ValueError):
                validate_plan(report, self.plan)
        changed = replace(self.item.target, fingerprint=replace(self.item.target.fingerprint, modified_ns=1))
        with self.assertRaises(ValueError):
            validate_plan(self.report, replace(self.plan, items=(CleanupItem(self.item.keeper, changed),)))

    def test_sparse_and_dense_paths_reject_duplicate_and_reciprocal_operations(self) -> None:
        reverse = CleanupItem(self.item.target, self.item.keeper)
        other_items = tuple(
            CleanupItem(keeper, target) for keeper, target in zip(self.records[2::2], self.records[3::2], strict=True)
        )
        for items in ((self.item, self.item), (self.item, reverse), (self.item, reverse, *other_items)):
            with self.subTest(count=len(items)), self.assertRaises(ValueError):
                validate_plan(self.report, replace(self.plan, items=items))

    def test_dense_plan_retains_full_index_and_validates_both_modes(self) -> None:
        items = tuple(
            CleanupItem(keeper, target) for keeper, target in zip(self.records[::2], self.records[1::2], strict=True)
        )
        for mode in CleanupMode:
            plan = replace(self.plan, items=items, mode=mode)
            groups, records = _plan_indexes(self.report, plan, {item.target.path for item in items})
            self.assertEqual(len(groups), len(self.groups))
            self.assertEqual(len(records), len(self.records))
            validate_plan(self.report, plan)

    def test_sparse_index_rejects_aliasing_identity_and_metadata_change(self) -> None:
        for changed in (
            replace(self.item.target, fingerprint=replace(self.item.target.fingerprint, inode=self.item.keeper.fingerprint.inode)),
            replace(self.item.target, fingerprint=replace(self.item.target.fingerprint, links=2)),
            replace(self.item.target, cleanup=None),
            replace(self.item.target, cleanup=replace(self.item.target.cleanup, metadata=replace(self.item.target.cleanup.metadata, mode=0o644))),
        ):
            report = replace(self.report, inventory=(self.records[0], changed, *self.records[2:]))
            plan = replace(self.plan, items=(CleanupItem(self.item.keeper, changed),))
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_plan(report, plan)

    def test_reverse_membership_matches_previous_validator(self) -> None:
        random = Random(20261217)
        records = tuple(replace(record, sha256=self.records[0].sha256) for record in self.records)
        group = ExactDuplicateGroup(records[0].sha256, 64, tuple(record.file for record in records),
                                    len(records), 64 * (len(records) - 1))
        report = replace(self.report, inventory=records, exact_duplicates=(group,))
        for mode in CleanupMode:
            for trial in range(160):
                selected = random.sample(records[1:], random.randint(1, len(records) - 1))
                items = tuple(CleanupItem(records[0], record) for record in selected)
                inventory = list(records)
                groups = [group]
                case = trial % 8
                if case == 1:
                    shadow = replace(random.choice(records), file="Disk/shadow")
                    inventory.insert(random.randrange(len(inventory) + 1), shadow)
                elif case == 2:
                    shadow = replace(group, files=tuple(random.sample(group.files, random.randint(1, len(group.files)))))
                    groups.insert(random.randrange(2), shadow)
                elif case == 3:
                    inventory.remove(random.choice(inventory))
                elif case == 4:
                    items += (items[0],)
                elif case == 5:
                    altered = replace(records[0], cleanup_blocker="changed")
                    items += (CleanupItem(altered, random.choice(records[1:])),)
                elif case == 6:
                    changed = replace(items[0].target, fingerprint=replace(items[0].target.fingerprint, inode=1))
                    items = (CleanupItem(records[0], changed), *items[1:])
                elif case == 7:
                    random.shuffle(inventory)
                candidate = replace(report, inventory=tuple(inventory), exact_duplicates=tuple(groups))
                plan = CleanupPlan(items, mode, report.created_utc)
                with self.subTest(mode=mode, trial=trial):
                    try:
                        reference_validate_plan(candidate, plan)
                    except ValueError:
                        with self.assertRaises(ValueError):
                            validate_plan(candidate, plan)
                    else:
                        validate_plan(candidate, plan)

    def test_conflicting_keeper_records_at_same_path_are_rejected(self) -> None:
        records = tuple(replace(record, sha256=self.records[0].sha256) for record in self.records)
        group = ExactDuplicateGroup(records[0].sha256, 64, tuple(record.file for record in records),
                                    len(records), 64 * (len(records) - 1))
        altered = replace(records[0], cleanup_blocker="changed")
        report = replace(self.report, inventory=(*records, altered), exact_duplicates=(group,))
        plan = CleanupPlan((CleanupItem(records[0], records[1]), CleanupItem(altered, records[2])),
                           report_created_utc=report.created_utc)
        with self.assertRaises(ValueError):
            validate_plan(report, plan)
        with self.assertRaises(ValueError):
            reference_validate_plan(report, plan)
