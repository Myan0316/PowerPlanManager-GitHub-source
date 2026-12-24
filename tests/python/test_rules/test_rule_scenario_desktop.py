"""Exercise the renderer entry with actual local draft bytes and fake Windows."""
import ctypes
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import support
from core.rules.rule_book import DraftRuleStore, draft_book_view

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app import api as api_module

A, B = support.PLAN_A, support.PLAN_B


class RuleScenarioDesktopTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": temp}))
        self.api = api_module.PlanApi()
        self.draft = Path(temp) / "PowerPlanManager" / "auto-rule-drafts.json"
        self.plans = [{"id": A, "name": "日常", "active": True}, {"id": B, "name": "游戏", "active": False}]
        self.steps = [{"at_seconds": 0, "running": ["game.exe"]}, {"at_seconds": 4, "running": []},
                      {"at_seconds": 12, "running": []}]
        self.rev = self.api.save_auto_rule_draft("游戏", {"Enabled": False, "Processes": ["game.exe"],
                                                        "TargetPlan": B, "CooldownSeconds": 8})["revision"]
        self.original = self.draft.read_bytes()

    def test_renderer_uses_two_inventories_but_no_live_rules_processes_writes_or_receipts(self):
        with patch.object(api_module.power_plans, "list_plans", return_value=self.plans) as read, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.processes, "process_names") as scan, \
                patch.object(self.api._switcher, "status") as live, \
                patch.object(api_module, "execute") as execute:
            result = self.api.preview_saved_auto_rule_sequence(self.steps, self.rev)
        self.assertEqual(result["status"], "preview_ready")
        self.assertEqual([(row["status"], row["active_after"]) for row in result["steps"]],
                         [("switch", B), ("cooldown", B), ("switch", A)])
        self.assertEqual([(row["explanation"], row["waiting"], row["previous_winner"])
                          for row in result["steps"]],
                         [("first_winner", [], None), ("all_apps_exited", [], None), ("restore", [], None)])
        self.assertEqual(read.call_count, 2)
        for port in (activate, scan, live, execute):
            port.assert_not_called()
        self.assertEqual(self.draft.read_bytes(), self.original)
        self.assertIsNone(self.api._rule_stage_review)
        self.assertIsNone(self.api._rule_archive_review)

    def test_renderer_refuses_stale_revision_or_incomplete_inventory_and_unknown_write(self):
        call = self.api.preview_saved_auto_rule_sequence
        with patch.object(api_module.power_plans, "list_plans") as read:
            with self.assertRaises(ValueError):
                call(self.steps, None)
            self.assertEqual(call(self.steps, "0" * 64)["reason"], "drafts_changed")
            self.api._unknown_state = True
            self.assertEqual(call(self.steps, self.rev)["reason"], "write_unconfirmed")
            read.assert_not_called()
        self.api._unknown_state = False
        changed = [{**row, "active": not row["active"]} for row in self.plans]
        for snapshots, reason in (([self.plans, changed], "snapshot_changed"),
                                  ([self.plans, self.plans * 2], "inventory_unverified"),
                                  ([self.plans, OSError("private location")], "inventory_unverified")):
            with self.subTest(reason=reason), patch.object(api_module.power_plans, "list_plans", side_effect=snapshots):
                result = call(self.steps, self.rev)
                self.assertEqual((result["status"], result["reason"], result["steps"]), ("blocked", reason, []))

    def test_renderer_conditional_sequence_uses_only_user_hypotheses_never_sensors_or_processes(self):
        rule = self.api.list_auto_rule_drafts()["rules"][0]["id"]
        steps = [{"at_seconds": 0, "running": ["game.exe"], "foreground": {"status": "other"},
                  "power": {"source": "ac", "battery_present": False}},
                 {"at_seconds": 4, "running": ["game.exe"], "foreground": {"status": "app", "name": "game.exe"},
                  "power": {"source": "ac", "battery_present": False}},
                 {"at_seconds": 8, "running": ["game.exe"], "foreground": None, "power": None}]
        conditions = [{"rule_id": rule, "app_match": "foreground", "power": "ac"}]
        with patch.object(api_module.power_plans, "list_plans", return_value=self.plans), \
                patch.object(api_module.processes, "process_names") as scan, \
                patch.object(api_module.system_power, "read") as supply, \
                patch.object(api_module.power_plans, "activate") as activate:
            result = self.api.preview_saved_auto_rule_sequence(steps, self.rev, conditions)
        self.assertTrue(result["hypothetical"] and result["read_only"])
        self.assertEqual([row["status"] for row in result["steps"]], ["idle", "switch", "blocked"])
        self.assertEqual(result["steps"][2]["condition_findings"][0]["state"], "unverified")
        self.assertEqual(self.draft.read_bytes(), self.original)
        for check in (scan, supply, activate):
            check.assert_not_called()

    def test_draft_list_capability_is_positive_only_after_one_successful_known_state_read(self):
        original_read = DraftRuleStore.read
        baseline = draft_book_view(*original_read(DraftRuleStore(self.draft)))
        with patch.object(DraftRuleStore, "read", autospec=True, side_effect=original_read) as read, \
                patch.object(api_module.power_plans, "list_plans") as inventory:
            self.assertEqual(self.api.list_auto_rule_drafts(), {**baseline, "condition_preview_available": True})
            read.assert_called_once()
            inventory.assert_not_called()
        self.api._unknown_state = True
        self.assertEqual(self.api.list_auto_rule_drafts(), baseline)

        def resolve_during_read(store):
            self.api._unknown_state = False
            return original_read(store)

        with patch.object(DraftRuleStore, "read", autospec=True, side_effect=resolve_during_read):
            self.assertEqual(self.api.list_auto_rule_drafts(), baseline)

        def lose_during_read(store):
            self.api._unknown_state = True
            return original_read(store)

        with patch.object(DraftRuleStore, "read", autospec=True, side_effect=lose_during_read):
            self.assertEqual(self.api.list_auto_rule_drafts(), baseline)
        with patch.object(DraftRuleStore, "read", side_effect=ValueError("unaudited fixture")):
            with self.assertRaises(ValueError):
                self.api.list_auto_rule_drafts()

    def test_renderer_drops_result_if_exact_draft_bytes_change_during_read(self):
        touched = False

        def inventory():
            nonlocal touched
            if not touched:
                self.draft.write_bytes(self.original + b"\n")
                touched = True
            return self.plans

        with patch.object(api_module.power_plans, "list_plans", side_effect=inventory):
            result = self.api.preview_saved_auto_rule_sequence(self.steps, self.rev)
        self.assertEqual((result["status"], result["reason"], result["steps"]), ("blocked", "drafts_changed", []))
        self.assertEqual(self.draft.read_bytes(), self.original + b"\n")
