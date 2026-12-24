import unittest
from unittest.mock import Mock

import support
from core.power.draft_copy_review import CopyReviewError
from desktop.power.draft_copy_evidence import capture


class CopyEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.base = {"id": support.PLAN_A, "name": "办公", "active": True}
        self.other = {"id": support.PLAN_B, "name": "备用", "active": False}
        self.snapshot = Mock(return_value={"PlanId": support.PLAN_A,
                                           "SettingsError": "", "Settings": []})
        self.clock = Mock(return_value=1234)

    def test_explicit_base_uses_full_snapshot_and_compares_stable_inventory(self):
        inventory = Mock(side_effect=[[self.base, self.other], [self.other, self.base]])
        observation = capture(support.PLAN_A.upper(), list_plans=inventory,
                              snapshot=self.snapshot, clock=self.clock)
        self.assertEqual(inventory.call_count, 2)
        self.snapshot.assert_called_once_with(support.PLAN_A, True)
        self.clock.assert_called_once_with()
        self.assertTrue(observation.snapshot_includes_hidden)
        self.assertTrue(observation.inventory_complete)
        self.assertEqual(observation.observed_at_ms, 1234)
        self.assertEqual(list(observation.plans), [self.other, self.base])

    def test_missing_duplicate_or_ambiguous_inventory_never_reads_settings(self):
        for base_id, plans in ((None, [self.base]),
                               (support.PLAN_A, [self.other]),
                               (support.PLAN_A, [self.base, self.base]),
                               (support.PLAN_A, [self.base, {**self.other, "active": True}])):
            with self.subTest(base_id=base_id, plans=plans), self.assertRaises(CopyReviewError):
                capture(base_id, list_plans=Mock(return_value=plans), snapshot=self.snapshot, clock=self.clock)
        self.snapshot.assert_not_called()

    def test_interleaved_rename_and_active_switch_are_not_usable(self):
        for after in ([{**self.base, "name": "新名字"}, self.other],
                      [{**self.base, "active": False}, {**self.other, "active": True}]):
            with self.subTest(after=after), self.assertRaisesRegex(CopyReviewError, "已变化"):
                capture(support.PLAN_A, list_plans=Mock(side_effect=[[self.base, self.other], after]),
                        snapshot=self.snapshot, clock=self.clock)

    def test_native_read_errors_wrong_snapshot_or_parse_failure_block(self):
        for response in (OSError("unavailable"), {"PlanId": support.PLAN_B, "SettingsError": ""},
                         {"PlanId": support.PLAN_A, "SettingsError": "parse error"}):
            provider = Mock(side_effect=[response])
            with self.subTest(response=response), self.assertRaises(CopyReviewError):
                capture(support.PLAN_A, list_plans=Mock(return_value=[self.base, self.other]), snapshot=provider)


if __name__ == "__main__":
    unittest.main()
