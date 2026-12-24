"""Re-apply saved active plans without using save to switch other plans."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from core.platform import elevation, elevation_server
from core.power import power_plans, settings
from core.platform import system


class ReapplyActivePlanTests(unittest.TestCase):
    def setUp(self):
        self.windows = support.MockPowerCfg()
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(system, "powercfg", self.windows))
        self.enterContext(patch.object(power_plans, "_read_plan_name", side_effect=self.windows.native_plan_name))
        self.enterContext(patch.object(power_plans, "read_timeouts", return_value={}))
        self.enterContext(patch.object(elevation, "is_process_elevated", return_value=False))

    def save(self):
        baseline = settings.get_managed_setting(support.PLAN_A, support.GROUP, support.RANGE)
        return settings.save_setting(support.PLAN_A, baseline, 300, 120,
                                     backup_root=Path(self.temp))

    def config(self):
        return elevation.SessionConfig(operation="save", plan_id=support.PLAN_A,
                                       group_id=support.GROUP, setting_id=support.RANGE).validate()

    def test_saved_active_values_are_reapplied_once(self):
        result = self.save()
        self.assertTrue(result["Changed"])
        self.assertEqual(300, self.windows.plans[support.PLAN_A]["ac"])
        self.assertEqual(120, self.windows.plans[support.PLAN_A]["dc"])
        self.assertEqual([("/setactive", support.PLAN_A)],
                         [call for call in self.windows.calls if call[0] == "/setactive"])

    def test_successful_rollback_reapplies_restored_values(self):
        self.windows.fail_dc = True
        with self.assertRaisesRegex(RuntimeError, "修改未完成"):
            self.save()
        self.assertEqual(60, self.windows.plans[support.PLAN_A]["ac"])
        self.assertEqual(30, self.windows.plans[support.PLAN_A]["dc"])
        self.assertEqual(1, self.windows.verbs().count("/setactive"))

    def test_normal_activation_of_current_plan_remains_noop(self):
        config = elevation.SessionConfig(operation="activate", plan_id=support.PLAN_A).validate()
        result = elevation_server.execute_local(config, "setactive", {
            "PlanId": support.PLAN_A, "ExpectedActive": support.PLAN_A})
        self.assertFalse(result["Changed"])
        self.assertEqual([], self.windows.writes())

    def test_save_cannot_turn_into_switching_another_active_plan(self):
        self.windows.active = support.PLAN_B
        for expected in (support.PLAN_A, support.PLAN_B):
            with self.subTest(expected=expected), self.assertRaises(elevation.PrimitiveDenied):
                elevation_server.execute_local(self.config(), "setactive", {
                    "PlanId": support.PLAN_A, "ExpectedActive": expected})
        self.assertEqual([], self.windows.writes())
        self.assertEqual(support.PLAN_B, self.windows.active)

    def test_reapply_readback_failure_is_unconfirmed(self):
        with patch.object(elevation_server, "_active_plan",
                          side_effect=[support.PLAN_A, elevation.PrimitiveDenied("读回失败")]):
            with self.assertRaises(elevation.PrimitiveDenied) as caught:
                elevation_server.execute_local(self.config(), "setactive", {
                    "PlanId": support.PLAN_A, "ExpectedActive": support.PLAN_A})
        self.assertTrue(caught.exception.unconfirmed)
        self.assertEqual(1, self.windows.verbs().count("/setactive"))

    def test_reapply_denial_does_not_retry_indeterminate_effect(self):
        # The same active GUID cannot prove whether re-application took effect.
        with self.assertRaises(elevation.ElevationUnconfirmed):
            elevation_server.assert_unchanged(self.config(), "setactive", {
                "PlanId": support.PLAN_A, "ExpectedActive": support.PLAN_A})


if __name__ == "__main__":
    unittest.main()
