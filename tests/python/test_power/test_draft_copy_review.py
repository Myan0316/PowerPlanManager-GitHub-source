"""Offline gates for binding a one-side draft to complete Windows evidence."""

from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from core.power.draft_copy_review import (
    CopyReviewError, DraftCopyEvidence, MAX_REVIEW_AGE_MS, prepare_copy_review, verify_copy_review,
    verify_copy_contents,
)


BASE = "381b4222-f694-41f0-9685-ff5bb260df2e"
ACTIVE = "9ccea24c-4120-45dd-8327-34247609c568"
CPU = "54533251-82be-4824-96c1-47b60b740d00"
MINIMUM = (CPU, "893dee8e-2bef-41e0-89c6-b55d0929964c")
MAXIMUM = (CPU, "bc5038f7-23e0-4960-96da-33abaf5935ec")
DISPLAY = ("7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e")
USB = ("2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226")
OEM = ("2a623244-1980-4c11-81dd-0713072bacc0", "70a4205e-8467-8dab-8e77-5c1c7bb2a199")


def setting(pair, ac, dc, low, high, step, unit, choices=()):
    return {"GroupId": pair[0], "SettingId": pair[1], "Name": "供本机显示",
            "AcValue": ac, "DcValue": dc, "Min": low, "Max": high, "Increment": step, "Unit": unit,
            "MetadataError": "", "Choices": [{"Value": n, "Name": str(n), "RawValue": hex(n)} for n in choices]}


def evidence(timestamp=500):
    return DraftCopyEvidence(
        plans=[{"id": BASE, "name": "自定义基底", "active": False},
               {"id": ACTIVE, "name": "正在启用计划", "active": True}],
        inventory_complete=True, snapshot_includes_hidden=True, observed_at_ms=timestamp,
        snapshot={"PlanId": BASE, "SettingsError": "", "RawOutput": "仅本机使用", "Settings": [
            setting(MINIMUM, 5, 10, 0, 100, 5, "%"),
            setting(MAXIMUM, 100, 95, 0, 100, 5, "%"),
            setting(DISPLAY, 300, 0, 0, 1800, 60, "s"),
            setting(USB, 1, 0, None, None, None, "", (0, 1)),
            setting(OEM, 128, 0, 0, 256, 1, ""),  # Not exposed as a draft candidate.
        ]})


def raw(*changes, side="ac", **extra):
    return json.dumps({"plan_id": BASE, "supply": side, "schema_version": 1,
                       "changes": [{"group_id": pair[0], "setting_id": pair[1], "unit": unit, "value": value}
                                   for pair, unit, value in changes], **extra})


def prepare(snapshot=None, *, target="测试副本", proposals=None, now=501):
    if snapshot is None:
        snapshot = evidence()
    if proposals is None:
        proposals = raw((MAXIMUM, "%", 90))
    return prepare_copy_review(proposals, target, snapshot, now_ms=now)


class DraftCopyReviewTests(unittest.TestCase):
    def test_binds_non_active_named_base_active_identity_and_only_effective_one_side_changes(self):
        source = evidence()
        review = prepare(source, proposals=raw((DISPLAY, "s", 0), (MAXIMUM, "%", 85), side="dc"))
        self.assertEqual((review.base_id, review.base_name, review.active_id), (BASE, "自定义基底", ACTIVE))
        self.assertEqual((review.target_name, review.supply, review.observed_at_ms), ("测试副本", "dc", 500))
        [change] = review.changes
        self.assertEqual((change.group_id, change.setting_id), MAXIMUM)
        self.assertEqual((change.before, change.after, change.unit), (95, 85, "%"))
        self.assertFalse(hasattr(review, "confirmed"))
        self.assertEqual(len(review.settings), 5)
        original = next(row for row in review.settings if row.setting_id == OEM[1])
        self.assertEqual((original.ac_value, original.dc_value), (128, 0))
        source.snapshot["Settings"][-1]["AcValue"] = 127
        source.plans[0]["name"] = "替换"
        self.assertEqual((original.ac_value, review.base_name), (128, "自定义基底"))
        with self.assertRaises(FrozenInstanceError):
            review.target_name = "替换"
        with self.assertRaises(FrozenInstanceError):
            change.after = 5

    def test_copy_verification_covers_inherited_and_requested_settings(self):
        review = prepare(proposals=raw((MAXIMUM, "%", 85), side="dc"))
        copy_id = OEM[1]
        snapshot = {**evidence().snapshot, "PlanId": copy_id}
        verify_copy_contents(review, copy_id, snapshot, changes_applied=False)
        with self.assertRaises(CopyReviewError):
            verify_copy_contents(review, copy_id, snapshot, changes_applied=True)
        snapshot["Settings"][1]["DcValue"] = 85
        verify_copy_contents(review, copy_id, snapshot, changes_applied=True)
        for index, field, wrong in ((1, "AcValue", 99), (4, "DcValue", 1), (4, "Increment", 2)):
            before = snapshot["Settings"][index][field]
            snapshot["Settings"][index][field] = wrong
            with self.subTest(index=index, field=field), self.assertRaises(CopyReviewError):
                verify_copy_contents(review, copy_id, snapshot, changes_applied=True)
            snapshot["Settings"][index][field] = before
        with self.assertRaises(CopyReviewError):
            verify_copy_contents(review, review.base_id, evidence().snapshot, changes_applied=False)

    def test_fresh_read_compares_inventory_rows_enum_order_and_guid_case_independently(self):
        review = prepare()
        fresh = evidence(700)
        fresh.plans.reverse()
        fresh.snapshot["Settings"].reverse()
        fresh.plans[-1]["id"] = BASE.upper()
        fresh.snapshot["PlanId"] = BASE.upper()
        fresh.snapshot["RawOutput"] = "原始行顺序和格式与上次不同"
        for row in fresh.snapshot["Settings"]:
            row["GroupId"] = row["GroupId"].upper()
            row["SettingId"] = row["SettingId"].upper()
            row["Choices"].reverse()
        self.assertIsNone(verify_copy_review(review, fresh, now_ms=701))

    def test_no_change_wrong_unit_out_of_step_unknown_and_confirmation_fields_fail(self):
        for proposal in (raw((MAXIMUM, "%", 100)), raw((MAXIMUM, "s", 90)),
                         raw((MAXIMUM, "%", 91)), raw((OEM, None, 129)),
                         raw((MAXIMUM, "%", 90), confirmed=True), raw((MAXIMUM, "%", 90), activate=True),
                         raw((MAXIMUM, "%", 0)), raw((MINIMUM, "%", 15), (MINIMUM, "%", 20))):
            with self.subTest(proposal=proposal), self.assertRaises(CopyReviewError):
                prepare(proposals=proposal)

    def test_invalid_or_already_used_target_name_fails(self):
        for target in (None, "", "a\n", " " * 5, "a" * 129, " 自定义基底 ", "正在启用计划"):
            with self.subTest(target=target), self.assertRaises(CopyReviewError):
                prepare(target=target)
        fresh = evidence(700)
        fresh.plans.append({"id": "4542b04f-3b55-4897-a00a-ff77cf798702", "active": False, "name": " ppm-copy "})
        with self.assertRaisesRegex(CopyReviewError, "被使用"):
            verify_copy_review(prepare(target="PPM-copy"), fresh, now_ms=701)

    def test_partial_scope_error_missing_base_and_invalid_inventory_are_rejected(self):
        for snapshot in (replace(evidence(), snapshot_includes_hidden=False),
                         replace(evidence(), inventory_complete=False),
                         replace(evidence(), inventory_complete=1),
                         replace(evidence(), snapshot={**evidence().snapshot, "Settings": []}),
                         replace(evidence(), snapshot={**evidence().snapshot, "SettingsError": "parse failed"}),
                         replace(evidence(), snapshot={**evidence().snapshot, "PlanId": ACTIVE}),
                         replace(evidence(), plans=[evidence().plans[1]]),
                         replace(evidence(), plans=[{**evidence().plans[0], "active": True}, evidence().plans[1]]),
                         replace(evidence(), plans=[evidence().plans[0], {**evidence().plans[1], "active": 0}])):
            with self.subTest(snapshot=snapshot), self.assertRaises(CopyReviewError):
                prepare(snapshot)
        with self.assertRaises(CopyReviewError):
            verify_copy_review(prepare(), replace(evidence(700), snapshot_includes_hidden=False), now_ms=701)

    def test_every_row_requires_both_uint32_values_and_preserves_non_candidate_settings(self):
        for field, value in (("AcValue", None), ("DcValue", None), ("AcValue", False), ("DcValue", -1),
                             ("DcValue", 2 ** 32), ("Max", -1), ("Unit", True), ("Choices", {})):
            fresh = evidence(700)
            fresh.snapshot["Settings"][-1][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(CopyReviewError):
                verify_copy_review(prepare(), fresh, now_ms=701)
        snapshot = evidence()
        del snapshot.snapshot["Settings"][0]["DcValue"]
        with self.assertRaises(CopyReviewError):
            prepare(snapshot)

    def test_duplicate_plan_and_duplicate_pair_and_target_enum_identifiers_are_refused(self):
        store = evidence()
        store.plans.append({**store.plans[0], "id": BASE.upper()})
        with self.assertRaisesRegex(CopyReviewError, "重复"):
            prepare(store)
        store = evidence()
        store.snapshot["Settings"].append({**store.snapshot["Settings"][0], "SettingId": MINIMUM[1].upper()})
        with self.assertRaisesRegex(CopyReviewError, "重复"):
            prepare(store)
        store = evidence()
        store.snapshot["Settings"][-2]["Choices"].append({"Value": 1, "Name": "重复"})
        with self.assertRaisesRegex(CopyReviewError, "无法核对"):
            prepare(store, proposals=raw((USB, None, 0)))

    def test_untouched_incomplete_metadata_is_bound_without_becoming_writable(self):
        def incomplete_store(timestamp):
            store = evidence(timestamp)
            row = store.snapshot["Settings"][-1]
            for key in ("Min", "Max", "Increment", "Unit"):
                del row[key]
            row["Choices"] = [{"Value": None, "RawValue": "UNKNOWN"}, {"Value": 10}, {"Value": 10}]
            row["MetadataError"] = "原始枚举索引不确定"
            return store
        review = prepare(incomplete_store(500))
        self.assertIsNone(verify_copy_review(review, incomplete_store(700), now_ms=701))
        for field, value in (("Choices", [{"Value": None, "RawValue": "NEW"}]), ("MetadataError", ""), ("Min", 1)):
            fresh = incomplete_store(700)
            fresh.snapshot["Settings"][-1][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(CopyReviewError, "已变化"):
                verify_copy_review(review, fresh, now_ms=701)

    def test_target_and_related_cpu_parameter_require_usable_metadata(self):
        for index, field, value in ((0, "MetadataError", "本机读取不完整"), (0, "Increment", None),
                                    (1, "MetadataError", "本机读取不完整"), (1, "Min", None),
                                    (1, "Increment", 0)):
            store = evidence()
            store.snapshot["Settings"][index][field] = value
            with self.subTest(index=index, field=field), self.assertRaisesRegex(CopyReviewError, "无法核对"):
                prepare(store)

    def test_same_setting_guid_in_different_groups_is_not_a_duplicate_pair(self):
        store = evidence()
        store.snapshot["Settings"][-1]["SettingId"] = MAXIMUM[1].upper()
        self.assertEqual(len(prepare(store).settings), 5)

    def test_expired_future_nonneutral_or_reused_clock_evidence_fails(self):
        review = prepare()
        with self.assertRaisesRegex(CopyReviewError, "过期"):
            verify_copy_review(review, evidence(MAX_REVIEW_AGE_MS + 501), now_ms=MAX_REVIEW_AGE_MS + 501)
        for value in (0, 499, 500):
            with self.subTest(timestamp=value), self.assertRaisesRegex(CopyReviewError, "不能重用"):
                verify_copy_review(review, evidence(value), now_ms=501)
        for value in (502, -1, True, "500"):
            with self.subTest(timestamp=value), self.assertRaisesRegex(CopyReviewError, "时间"):
                prepare(evidence(value))

    def test_unedited_side_or_unknown_row_change_and_domain_drift_force_new_review(self):
        review = prepare()
        for index, field, value in ((1, "DcValue", 90), (4, "AcValue", 129),
                                    (4, "Max", 257), (4, "Increment", 2), (2, "Unit", "秒"),
                                    (3, "Choices", [{"Value": 0}, {"Value": 1}, {"Value": 2}])):
            fresh = evidence(700)
            fresh.snapshot["Settings"][index][field] = value
            with self.subTest(index=index, field=field), self.assertRaisesRegex(CopyReviewError, "已变化"):
                verify_copy_review(review, fresh, now_ms=701)
        for add in (False, True):
            fresh = evidence(700)
            if add:
                fresh.snapshot["Settings"].append(setting(("d4737221-3204-5c12-ac55-5333aa97bb22",
                    "a9d99911-4504-8c17-7810-ba64a7c33191"), 20, 30, 0, 40, 1, ""))
            else:
                fresh.snapshot["Settings"].pop()
            with self.assertRaisesRegex(CopyReviewError, "已变化"):
                verify_copy_review(review, fresh, now_ms=701)

    def test_renamed_base_or_different_active_plan_force_new_review(self):
        review = prepare()
        fresh = evidence(700)
        fresh.plans[0]["name"] = "外部改名"
        with self.assertRaisesRegex(CopyReviewError, "已变化"):
            verify_copy_review(review, fresh, now_ms=701)
        fresh = evidence(700)
        fresh.plans[0]["active"], fresh.plans[1]["active"] = True, False
        with self.assertRaisesRegex(CopyReviewError, "已变化"):
            verify_copy_review(review, fresh, now_ms=701)

    def test_ui_shaped_evidence_or_confirmation_is_not_the_backend_contract(self):
        with self.assertRaisesRegex(CopyReviewError, "本机审查证据"):
            prepare({"snapshot_includes_hidden": True, "inventory_complete": True})
        with self.assertRaisesRegex(CopyReviewError, "本机生成"):
            verify_copy_review({"confirmed": True}, evidence(700), now_ms=701)


if __name__ == "__main__":
    unittest.main()
