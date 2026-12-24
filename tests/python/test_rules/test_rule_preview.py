"""Pure rule precedence, fixed restoration and exact paths; no Windows calls."""

from dataclasses import replace
import unittest

import support
from core.rules.rule_preview import Match, Round, Rule, preview_rules, single_rule


A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def inventory(active=A):
    return [{"id": identifier, "active": identifier == active, "name": name}
            for identifier, name in ((A, "日常"), (B, "游戏"), (C, "渲染"))]


def running(*names):
    return [{"name": name} for name in names]


class RulePreviewTests(unittest.TestCase):
    def setUp(self):
        self.game = Rule("game", "游戏", True, 1, (Match.filename("GAME.EXE"),), B, "previous", None, 8)
        self.render = Rule("render", "渲染", True, 2, (Match.filename("render.exe"),), C, "plan", B, 13)
        self.rules = [self.render, self.game]  # Array order is not priority.

    def test_two_entry_orders_use_same_winner_and_pin_different_restore_policies(self):
        first = preview_rules(self.rules, inventory(), running("game.exe"))
        self.assertEqual((first["target"], first["restore_target"]), (B, A))
        started_game = Round("game", first["restore_target"], first["cooldown_seconds"])
        overlap = preview_rules(self.rules, inventory(B), running("render.exe", "game.exe"),
                                running_round=started_game)
        self.assertEqual((overlap["status"], overlap["winner"], overlap["waiting"]), ("keep", "game", ["render"]))
        handover = preview_rules(self.rules, inventory(B), running("render.exe"), running_round=started_game)
        self.assertEqual((handover["status"], handover["target"], handover["restore_target"]), ("switch", C, A))
        later = preview_rules(self.rules, inventory(C), running(), running_round=started_game)
        self.assertEqual((later["status"], later["restore_target"], later["cooldown_seconds"]), ("cooldown", A, 8))

        first = preview_rules(self.rules, inventory(), running("render.exe"))
        started_render = Round("render", first["restore_target"], first["cooldown_seconds"])
        overlap = preview_rules(self.rules, inventory(C), running("game.exe", "render.exe"),
                                running_round=started_render)
        self.assertEqual((overlap["status"], overlap["target"], overlap["restore_target"]), ("switch", B, B))
        after = preview_rules(self.rules, inventory(B), running("game.exe"), running_round=started_render)
        self.assertEqual(after["status"], "keep")
        final = preview_rules(self.rules, inventory(B), running(), running_round=started_render)
        self.assertEqual((final["restore_target"], final["cooldown_seconds"]), (B, 13))

    def test_exact_path_is_case_insensitive_and_never_falls_back_to_filename(self):
        game = replace(self.game, matches=(Match.exact(r"C:\Games\Game.exe"),))
        rules = [game, self.render]
        for record, expected in (
            ({"name": "game.exe", "path": r"c:\games\GAME.EXE"}, "game"),
            ({"name": "game.exe", "path": r"D:\Launcher\game.exe"}, "render"),
        ):
            result = preview_rules(rules, inventory(), [record, *running("render.exe")])
            self.assertEqual(result["winner"], expected)
        for path in (None, r"C:\Games\OTHER.exe", r"C:\Games\..\game.exe"):
            result = preview_rules(rules, inventory(), [{"name": "game.exe", "path": path}, *running("render.exe")])
            self.assertEqual((result["status"], result["reason"]), ("blocked", "higher_priority_unverified"))
            self.assertIsNone(result["winner"])
        for path in (r"\\server\share\game.exe", "game.exe", r"C:\Games\..\game.exe"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                Match.exact(path)

    def test_missing_winner_target_and_missing_restore_stop_instead_of_fallback(self):
        no_b = [row for row in inventory() if row["id"] != B]
        results = preview_rules(self.rules, no_b, running("game.exe", "render.exe"))
        self.assertEqual((results["status"], results["reason"], results["waiting"]), ("blocked", "target_missing", ["render"]))
        result = preview_rules(self.rules, no_b, running("render.exe"))
        self.assertEqual((result["status"], result["reason"]), ("blocked", "restore_missing"))

    def test_unknown_observation_and_inventory_are_not_no_match(self):
        invalid = [*inventory(), inventory()[0]]
        self.assertEqual(preview_rules(self.rules, invalid, running("game.exe"))["reason"], "inventory_unverified")
        self.assertEqual(preview_rules(self.rules, [], running("game.exe"))["reason"], "inventory_unverified")
        self.assertEqual(preview_rules(self.rules, inventory(), None)["reason"], "higher_priority_unverified")
        self.assertEqual(preview_rules(self.rules, inventory(), running())["status"], "idle")

    def test_manual_override_blocks_even_live_matching_and_duplicate_order_is_invalid(self):
        active = Round("game", A, 8, overridden=True)
        status = preview_rules(self.rules, inventory(C), running("game.exe"), running_round=active)
        self.assertEqual((status["status"], status["reason"], status["target"]), ("held", "manual_override", None))
        with self.assertRaisesRegex(ValueError, "优先顺序"):
            preview_rules([self.game, replace(self.render, order=1)], inventory(), [])

    def test_legacy_single_rule_config_is_not_mutated(self):
        draft = {"Enabled": True, "Processes": ["GAME.EXE", "game.exe"], "TargetPlan": B,
                 "Restore": "previous", "CooldownSeconds": 7}
        normalized = single_rule(draft)
        result = preview_rules([normalized], inventory(), running("game.exe"))
        self.assertEqual((result["target"], result["cooldown_seconds"]), (B, 7))
        self.assertEqual(draft["Processes"], ["GAME.EXE", "game.exe"])

if __name__ == "__main__":
    unittest.main()
