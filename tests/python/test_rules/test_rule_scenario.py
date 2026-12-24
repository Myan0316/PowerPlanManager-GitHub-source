"""Virtual launch/exit ordering without touching Windows or persisting drafts."""
from dataclasses import replace
import json
import unittest

import support
from core.rules.rule_book import RuleBook
from core.rules.rule_preview import Match, Rule
from core.rules.rule_scenario import preview_sequence

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
D = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


def step(at, *running, manual=None):
    return {"at_seconds": at, "running": list(running), "manual_plan": manual}


class RuleScenarioTests(unittest.TestCase):
    game = Rule("game", "游戏", False, 1, (Match.filename("game.exe"),), B, "previous", None, 8)
    render = Rule("render", "渲染", False, 2, (Match.filename("render.exe"),), C, "plan", D, 13)
    book = RuleBook(4, (render, game))
    plans = [{"id": guid, "name": label, "active": guid == A}
             for guid, label in ((A, "休息"), (B, "游戏"), (C, "渲染"), (D, "恢复"))]

    def test_order_changes_first_winner_policy_not_overlap_priority(self):
        for first, delay, policy in (("game.exe", 8, A), ("render.exe", 13, D)):
            with self.subTest(first=first):
                observations = [step(0, first), step(4, "render.exe", "GAME.EXE"), step(8, "render.exe"),
                                step(12), step(12 + delay - 1), step(12 + delay)]
                preview = preview_sequence(self.book, self.plans, observations)
                self.assertTrue(preview["read_only"] and preview["hypothetical"])
                self.assertEqual((preview["status"], preview["initial_plan"]), ("preview_ready", A))
                start, overlap, handoff, wait, not_yet, restored = preview["steps"]
                self.assertEqual((start["reason"], overlap["winner"], handoff["winner"]),
                                 ("first_winner", "game", "render"))
                self.assertEqual((start["explanation"], start["waiting"], start["previous_winner"]),
                                 ("first_winner", [], None))
                self.assertEqual((overlap["reason"], overlap["waiting"], overlap["explanation"],
                                  overlap["previous_winner"]), ("handoff", ["render"],
                                  "same_winner" if first == "game.exe" else "handoff",
                                  None if first == "game.exe" else "render"))
                self.assertEqual((handoff["explanation"], handoff["previous_winner"], handoff["waiting"]),
                                 ("handoff", "game", []))
                self.assertEqual((overlap["active_after"], handoff["active_after"]), (B, C))
                self.assertEqual((wait["status"], wait["cooldown_seconds"], wait["restore_target"]),
                                 ("cooldown", delay, policy))
                self.assertEqual((handoff["restore_rule"], handoff["restore_basis"]),
                                 (first.split(".")[0], "previous" if first == "game.exe" else "explicit"))
                self.assertEqual((not_yet["status"], not_yet["active_after"]), ("cooldown", C))
                self.assertEqual((restored["status"], restored["reason"], restored["active_after"]),
                                 ("switch", "restore", policy))
        self.assertFalse(any(rule.enabled for rule in self.book.rules))
        self.assertEqual([row["id"] for row in self.plans if row["active"]], [A])

    def test_manual_override_including_same_plan_blocks_automatic_writes_until_next_round(self):
        for manual in (B, D):
            with self.subTest(manual=manual):
                preview = preview_sequence(self.book, self.plans, [step(0, "game.exe"),
                                           step(3, "game.exe", manual=manual), step(7, "render.exe"),
                                           step(11), step(19), step(23, "game.exe")])["steps"]
                self.assertEqual([row["status"] for row in preview],
                                 ["switch", "held", "held", "cooldown", "released", "switch" if manual != B else "keep"])
                self.assertEqual([row["active_after"] for row in preview], [B, manual, manual, manual, manual, B])
                self.assertEqual((preview[1]["explanation"], preview[1]["winner"], preview[1]["waiting"]),
                                 ("manual_override", None, ["game"]))
                self.assertEqual((preview[4]["explanation"], preview[4]["previous_winner"]),
                                 ("manual_override", None))

    def test_path_uncertainty_does_not_select_a_lower_priority_and_path_is_not_returned(self):
        path = r"C:\Private\game.exe"
        path_game = replace(self.game, matches=(Match.exact(path),))
        result = preview_sequence(RuleBook(4, (path_game, self.render)), self.plans,
                                  [step(0, "game.exe", "render.exe"), step(4, "render.exe")])
        self.assertEqual((result["steps"][0]["status"], result["steps"][0]["reason"],
                          result["steps"][0]["active_after"]), ("blocked", "higher_priority_unverified", A))
        self.assertEqual((result["steps"][0]["winner"], result["steps"][0]["unverified_rule"],
                          result["steps"][0]["waiting"]), (None, "game", ["render"]))
        self.assertEqual((result["steps"][1]["winner"], result["steps"][1]["active_after"]), ("render", C))
        encoded = json.dumps(result).lower()
        self.assertNotIn("private", encoded)
        self.assertNotIn(".exe", encoded)

    def test_same_plan_may_have_real_handoff_and_waiting_keeps_priority_order(self):
        render = replace(self.render, target=B)
        lower = replace(self.render, id="encode", order=3, matches=(Match.filename("encode.exe"),))
        view = preview_sequence(RuleBook(4, (lower, self.game, render)), self.plans,
                                [step(0, "render.exe"), step(4, "render.exe", "game.exe", "encode.exe"),
                                 step(8, "render.exe", "game.exe", "encode.exe")])["steps"]
        self.assertEqual((view[1]["status"], view[1]["active_after"], view[1]["explanation"],
                          view[1]["previous_winner"], view[1]["waiting"]),
                         ("keep", B, "handoff", "render", ["render", "encode"]))
        self.assertEqual((view[2]["status"], view[2]["explanation"], view[2]["previous_winner"],
                          view[2]["waiting"], view[2]["restore_rule"], view[2]["restore_target"]),
                         ("keep", "same_winner", None, ["render", "encode"], "render", D))

    def test_reentry_restarts_confirmed_absence_without_same_target_write(self):
        preview = preview_sequence(self.book, self.plans, [step(0, "game.exe"), step(4),
                                   step(12, "game.exe"), step(16), step(20), step(24)])["steps"]
        self.assertEqual([row["status"] for row in preview],
                         ["switch", "cooldown", "keep", "cooldown", "cooldown", "switch"])
        self.assertEqual(preview[-1]["active_after"], A)

    def test_rejects_unbounded_noncanonical_and_unknown_inputs(self):
        invalid = [None, [], [step(i) for i in range(13)], [step(1)], [step(0), step(0)],
                   [step(0), step(601)], [step(0.0)], [step(False)], [step(0, "unknown.exe")],
                   [step(0, r"C:\Private\game.exe")], [step(0, "game.exe", "GAME.EXE")],
                   [step(0, *(["game.exe"] * 33))], [step(0, manual="unknown")],
                   [step(0, manual="99999999-9999-4999-8999-999999999999")],
                   [dict(step(0), path=r"C:\Private")]]
        for supplied in invalid:
            with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                preview_sequence(self.book, self.plans, supplied)

    def test_missing_inventory_or_missing_restore_refuses_to_predict_change(self):
        blocked = preview_sequence(self.book, self.plans + [self.plans[0]], [step(0)])
        self.assertEqual((blocked["reason"], blocked["steps"]), ("inventory_unverified", []))
        result = preview_sequence(self.book, self.plans[:-1], [step(0, "render.exe")])["steps"][0]
        self.assertEqual((result["status"], result["reason"], result["active_after"]),
                         ("blocked", "restore_missing", A))
