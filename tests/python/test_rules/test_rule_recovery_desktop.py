"""The local bridge reads current plans without calling the refresh controller."""

import ctypes
import threading
import unittest
from unittest.mock import patch

import support

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app.api import OperationBusy, PlanApi


class LocalRecoveryBridgeTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(PlanApi)
        self.api._lock = threading.Lock()
        self.api._closing = False
        self.api._rule_startup_blocker = "reconciliation_required"

    def test_passes_only_verified_inventory_and_never_refreshes(self):
        rows = [{"id": support.PLAN_A, "name": "Current", "active": True}]
        with patch("core.power.power_plans.list_plans", return_value=rows), \
                patch("desktop.rules.rule_recovery_view.review_rule_recovery") as view, \
                patch.object(PlanApi, "plan_overview", side_effect=AssertionError("ordinary refresh")):
            self.assertIs(self.api.review_rule_recovery_locally(), view.return_value)
            self.assertEqual(support.PLAN_A, view.call_args.args[0].active)
        self.assertEqual("reconciliation_required", self.api._rule_startup_blocker)

    def test_incomplete_or_conflicting_inventory_exposes_no_current_plan(self):
        with patch("core.power.power_plans.list_plans", side_effect=[RuntimeError("partial"), []]), \
                patch("desktop.rules.rule_recovery_view.review_rule_recovery") as view:
            self.api.review_rule_recovery_locally()
            view.assert_called_once_with(None)
            view.reset_mock()
            self.api.review_rule_recovery_locally()
            view.assert_called_once_with(None)

    def test_busy_and_renderer_arguments_do_not_read(self):
        with self.api._lock, patch("core.power.power_plans.list_plans") as inventory:
            with self.assertRaises(OperationBusy):
                self.api.review_rule_recovery_locally()
            with self.assertRaises(TypeError):
                self.api.review_rule_recovery_locally({"fake": "inventory"})
            inventory.assert_not_called()
