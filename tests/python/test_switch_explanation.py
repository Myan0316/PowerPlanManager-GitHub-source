import json
import unittest

import support
from core.switch_explanation import explain


class SwitchExplanationTests(unittest.TestCase):
    def setUp(self):
        self.status = {"enabled": True, "paused": False, "issue": "", "engaged": True,
                       "switched": True, "count": 2, "overridden": False, "cooling": False,
                       "process": r"C:\private\example.exe", "target": support.PLAN_A}

    def explain(self, **fields):
        return explain({**self.status, **fields}, unknown=False)

    def test_match_reports_count_and_separates_confirmed_app_switch_from_already_active(self):
        matched = self.explain()
        self.assertEqual((matched["basis"], matched["matched_count"], matched["restore"]),
                         ("app_switched_to_target", 2, "after_all_matches_exit"))
        self.assertEqual(self.explain(switched=False)["basis"], "target_already_active")
        self.assertNotIn("private", json.dumps(matched))
        self.assertNotIn(support.PLAN_A, json.dumps(matched))

    def test_exit_only_waits_for_recheck_and_unobserved_time_is_not_zero(self):
        cooling = self.explain(cooling=True, count=0, cooldownRemaining=2.1)
        self.assertEqual((cooling["state"], cooling["remaining_seconds"], cooling["restore"]),
                         ("cooling", 3, "recheck_after_cooldown"))
        self.assertIsNone(self.explain(cooling=True, cooldownRemaining=float('nan'))["remaining_seconds"])

    def test_yield_precedes_cooling_and_does_not_assign_an_actor(self):
        yielded = self.explain(overridden=True, cooling=True, skipped=False)
        self.assertEqual((yielded["basis"], yielded["restore"]), ("round_released", "keep_current"))
        self.assertEqual(self.explain(overridden=True, skipped=True)["basis"], "restored_early")

    def test_unknown_and_stale_outweigh_known_rule_flags(self):
        self.assertEqual(explain(None, unknown=True)["basis"], "desktop_session_not_observed")
        self.assertEqual(explain(self.status, unknown=True)["state"], "unavailable")
        self.assertEqual(explain(self.status, unknown=False, config_issue=True)["state"], "unavailable")
        self.assertEqual(self.explain(issue="private error")["basis"], "state_not_verified")
        self.assertEqual(self.explain(switched=0)["state"], "unavailable")

    def test_paused_off_waiting_are_distinct(self):
        self.assertEqual(self.explain(paused=True)["state"], "paused")
        self.assertEqual(self.explain(enabled=False)["state"], "disabled")
        self.assertEqual(self.explain(engaged=False)["state"], "waiting")
