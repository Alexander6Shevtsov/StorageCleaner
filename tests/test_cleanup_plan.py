from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import unittest

from models.cleanup import CleanupItem, CleanupMode, CleanupPlan
from models.scan_result import (
    CleanupEvidence, CleanupMetadata, ExactDuplicateGroup, FileFingerprint, FileRecord, ScanResult, ScanScope,
)
from services.cleanup_plan import CleanupSelection, _plan_indexes, _variant, validate_plan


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
        content = CleanupSelection(report, CleanupMode.CONTENT)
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
