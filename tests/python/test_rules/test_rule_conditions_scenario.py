"""Foreground and power conjunctions in the same planner, with no OS ports."""
from dataclasses import replace
import json
import unittest

import support
from core.rules.rule_book import RuleBook
from core.rules.rule_preview import Match, Rule
from core.rules.rule_scenario import preview_sequence

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def condition(rule="game", app="foreground", power="ac"):
    return {"rule_id": rule, "app_match": app, "power": power}


def step(seconds, *running, focus=None, source=None, battery=None, manual=None):
    foreground = ({"status": "other"} if focus == "other" else
                  {"status": "app", "name": focus} if focus is not None else None)
    return {"at_seconds": seconds, "running": list(running), "foreground": foreground,
            "power": {"source": source, "battery_present": battery}, "manual_plan": manual}


class RuleConditionScenarioTests(unittest.TestCase):
    game = Rule("game", "游戏", False, 1, (Match.filename("game.exe"), Match.filename("launcher.exe")),
                B, "previous", None, 8)
    render = Rule("render", "渲染", False, 2, (Match.filename("render.exe"),), C, "previous", None, 13)
    book = RuleBook(4, (game, render))
    plans = [{"id": guid, "name": name, "active": guid == A}
             for guid, name in ((A, "日常"), (B, "游戏"), (C, "渲染"))]

    def run_one(self, scenario, conditions=None, book=None):
        return preview_sequence(book or self.book, self.plans, [scenario], conditions)["steps"][0]

    def test_running_and_foreground_are_different_for_the_same_running_apps(self):
        both = step(0, "game.exe", "render.exe", focus="render.exe", source="ac")
        plain = self.run_one(both)
        self.assertEqual(plain["winner"], "game")
        result = self.run_one(both, [condition()])
        self.assertEqual((result["winner"], result["active_after"]), ("render", C))
        self.assertEqual(result["condition_findings"], [{"rule_id": "game", "app_match": "foreground",
                         "power": "ac", "app_state": "not_matched", "power_state": "met",
                         "state": "not_matched"}])
        in_front = self.run_one(step(0, "game.exe", "render.exe", focus="game.exe", source="ac"), [condition()])
        self.assertEqual((in_front["winner"], in_front["waiting"]), ("game", ["render"]))
        self.assertEqual(in_front["condition_findings"][0]["state"], "matched")

    def test_unknown_focus_never_downgrades_to_running_or_known_other(self):
        for focus, expected in ((None, "blocked"), ("other", "switch")):
            with self.subTest(focus=focus):
                result = self.run_one(step(0, "game.exe", "render.exe", focus=focus, source="ac"), [condition()])
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["winner"], None if focus is None else "render")
                self.assertEqual(result["unverified_rule"], "game" if focus is None else None)
        result = self.run_one(step(0, "game.exe", "render.exe", source="battery", battery=True), [condition()])
        self.assertEqual((result["winner"], result["condition_findings"][0]["state"]), ("render", "not_matched"))
        self.assertEqual(result["condition_findings"][0]["app_state"], "unverified")

    def test_supply_absence_unknown_and_proven_battery_are_not_interchangeable(self):
        for source, battery, power, action in (
                (None, None, "unverified", "blocked"), (None, True, "unverified", "blocked"),
                (None, False, "not_met", "switch"), ("ac", False, "not_met", "switch"),
                ("battery", True, "met", "switch")):
            with self.subTest(source=source, battery=battery):
                result = self.run_one(step(0, "game.exe", "render.exe", focus="game.exe", source=source,
                                           battery=battery), [condition(power="battery")])
                self.assertEqual((result["status"], result["condition_findings"][0]["power_state"]), (action, power))
                self.assertEqual(result["winner"], "game" if power == "met" else
                                 None if power == "unverified" else "render")
        no_battery = step(0, "game.exe", focus="game.exe", source="ac", battery=False)
        self.assertEqual(self.run_one(no_battery, [condition()])["winner"], "game")

    def test_alt_tab_plug_changes_unknown_reset_and_reentry_preserve_same_round_policy(self):
        book = RuleBook(4, (self.game,))

        def game(seconds, focus, source="ac", battery=None):
            return step(seconds, "game.exe", focus=focus, source=source, battery=battery)

        result = preview_sequence(book, self.plans, [game(0, "game.exe"), game(4, "other"),
            game(8, "game.exe"), game(12, "game.exe", "battery", True), game(16, "game.exe", None),
            game(20, "game.exe", "battery", True), game(27, "game.exe", "battery", True),
            game(28, "game.exe", "battery", True)], [condition()])["steps"]
        self.assertEqual([item["status"] for item in result],
                         ["switch", "cooldown", "keep", "cooldown", "blocked", "cooldown", "cooldown", "switch"])
        self.assertEqual([item["active_after"] for item in result], [B] * 7 + [A])
        self.assertEqual([result[index]["reason"] for index in (1, 3, 5, 6)], ["conditions_not_met"] * 4)
        self.assertEqual(result[2]["explanation"], "same_winner")
        self.assertEqual((result[-1]["reason"], result[-1]["restore_rule"]), ("restore", "game"))

    def test_non_manual_condition_cooldown_reports_real_exit_only_after_process_absence(self):
        result = preview_sequence(RuleBook(4, (self.game,)), self.plans, [
            step(0, "game.exe", focus="game.exe", source="ac"),
            step(4, "game.exe", focus="other", source="ac"),
            step(8, focus="other", source="ac"),
            step(12, focus="other", source="ac"),
        ], [condition()])["steps"]
        self.assertEqual([item["reason"] for item in result],
                         ["first_winner", "conditions_not_met", "all_apps_exited", "restore"])

    def test_manual_takeover_survives_power_and_focus_changes_until_confirmed_exit(self):
        result = preview_sequence(RuleBook(4, (self.game,)), self.plans, [
            step(0, "game.exe", focus="game.exe", source="ac"),
            step(1, "game.exe", focus="game.exe", source="ac", manual=C),
            step(2, "game.exe", focus="other", source="battery", battery=True),
            step(12, "game.exe", focus="other", source="battery", battery=True),
            step(13, "game.exe", focus=None, source="ac"),
            step(14, "game.exe", focus="game.exe", source="ac"),
            step(15, source="ac"), step(23, source="ac"),
            step(24, "game.exe", focus="game.exe", source="ac"),
        ], [condition()])["steps"]
        self.assertEqual([item["status"] for item in result],
                         ["switch", "held", "held", "held", "held", "held", "cooldown", "released", "switch"])
        self.assertEqual([item["active_after"] for item in result], [B] + [C] * 7 + [B])
        self.assertEqual(result[6]["reason"], "all_apps_exited")

    def test_exact_path_with_same_file_name_remains_unverified_and_private(self):
        game = replace(self.game, matches=(Match.exact(r"C:\Private\game.exe"),))
        result = self.run_one(step(0, "game.exe", "render.exe", focus="GAME.EXE", source="ac"),
                              [condition()], RuleBook(4, (game, self.render)))
        self.assertEqual((result["status"], result["unverified_rule"], result["waiting"]),
                         ("blocked", "game", ["render"]))
        self.assertNotIn("private", json.dumps(result).lower())
        self.assertNotIn(".exe", json.dumps(result).lower())

    def test_invalid_or_contradictory_scenario_inputs_are_rejected(self):
        base = step(0, "game.exe")
        for invalid in ([condition(rule="absent")], [condition(), condition()], [condition(power="solar")],
                        [condition(app="any-window")], [dict(condition(), path="secret")], "not a list"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.run_one(base, invalid)
        for wrong in (step(0, "game.exe", focus="render.exe"), step(0, "game.exe", focus="C:\\private\\game.exe"),
                      step(0, "game.exe", source="battery", battery=False),
                      step(0, "game.exe", source="ac", battery=0), {**base, "foreground": "other"},
                      {**base, "power": {"source": None, "battery_present": False, "extra": 1}}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.run_one(wrong, [condition()])
