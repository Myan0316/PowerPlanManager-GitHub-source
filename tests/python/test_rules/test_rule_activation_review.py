"""Review disabled rule drafts without reading or changing the host."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

import support
from core.rules.rule_activation_review import review_activation
from core.rules.rule_book import RuleBook, parse_book, to_object

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
FIRST = "4dddaf3f-8031-496f-bca5-d257c66efc60"
SECOND = "ca10e75a-5df5-4d6d-aafe-e0d22f003290"


class RuleActivationReviewTests(unittest.TestCase):
    def setUp(self):
        first = {"id": FIRST, "order": 3, "name": "游戏", "enabled": False,
                 "matches": [{"kind": "name", "value": "game.exe"},
                             {"kind": "name", "value": "launcher.exe"}],
                 "target": B, "restore": "previous", "restore_plan": None, "cooldown": 8}
        second = {**first, "id": SECOND, "order": 11, "name": "渲染",
                  "matches": [{"kind": "name", "value": "render.exe"}],
                  "target": A, "restore": "plan", "restore_plan": C, "cooldown": 19}
        self.book = parse_book({"version": 1, "interval_seconds": 5, "rules": [second, first]})
        self.plans = [{"id": identifier, "active": identifier == A, "name": name}
                      for identifier, name in ((A, "日常"), (B, "性能"), (C, "恢复"))]

    def modify(self, rule_index, **updates):
        data = to_object(self.book)
        data["rules"][rule_index].update(updates)
        return parse_book(data)

    def test_review_keeps_exact_priority_interval_matches_and_draft_fields(self):
        original = to_object(self.book)
        plans = deepcopy(self.plans)
        result = review_activation(self.book, self.plans)
        self.assertEqual((result["status"], result["reason"], result["read_only"]),
                         ("review_ready", None, True))
        self.assertEqual((result["version"], result["interval_seconds"], result["active_plan_id"],
                          result["active_plan_name"]), (1, 5, A, "日常"))
        for actual, prior in zip(result["rules"], original["rules"], strict=True):
            self.assertEqual({key: actual[key] for key in prior}, prior)
            self.assertEqual(actual["findings"], [])
            self.assertFalse(actual["enabled"])
        self.assertEqual([(entry["target_name"], entry["restore_name"], entry["target_is_current"])
                          for entry in result["rules"]], [("性能", None, False), ("日常", "恢复", True)])
        self.assertEqual(json.loads(json.dumps(result)), result)
        result["rules"][0]["matches"][0]["value"] = "edited.exe"
        self.assertEqual(to_object(self.book), original)
        self.assertEqual(self.plans, plans)

    def test_empty_and_invalid_or_enabled_books_do_not_look_review_ready(self):
        for book, reason in ((RuleBook(4, ()), "empty_book"), (None, "invalid_book"),
                             (replace(self.book, rules=tuple(replace(row, enabled=True)
                                                            for row in self.book.rules)), "invalid_book")):
            with self.subTest(book=book):
                result = review_activation(book, self.plans)
                self.assertEqual((result["status"], result["reason"], result["rules"]),
                                 ("blocked", reason, []))

    def test_incomplete_duplicate_and_ambiguous_inventory_are_not_authority(self):
        for plans in (
            None, [], self.plans + [{**self.plans[1], "id": B.upper()}],
            [{**row, "active": False} for row in self.plans],
            [self.plans[0], {**self.plans[1], "active": True}],
            [self.plans[0], {"id": B, "name": "性能"}],
            [self.plans[0], {"id": B, "name": "性能", "active": 0}],
            [self.plans[0], {"id": "bad", "name": "无效", "active": False}],
        ):
            with self.subTest(plans=plans):
                result = review_activation(self.book, plans)
                self.assertEqual((result["status"], result["reason"], result["active_plan_id"]),
                                 ("blocked", "inventory_unverified", None))
                self.assertEqual([row["findings"] for row in result["rules"]], [[], []])

    def test_missing_target_and_fixed_restore_block_whole_configuration(self):
        plans = [row for row in self.plans if row["id"] == A]
        result = review_activation(self.book, plans)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "rule_blocked"))
        self.assertEqual([row["findings"] for row in result["rules"]],
                         [["missing_target"], ["missing_restore"]])
        self.assertIsNone(result["rules"][0]["target_name"])
        self.assertIsNone(result["rules"][1]["restore_name"])
        empty_fields = self.modify(0, target=None, matches=[], restore="plan", restore_plan=None)
        result = review_activation(empty_fields, self.plans)
        self.assertEqual(result["rules"][0]["findings"], ["missing_match", "missing_target", "missing_restore"])

    def test_exact_path_is_preserved_and_cannot_fall_back_to_a_name(self):
        book = self.modify(0, matches=[
            {"kind": "name", "value": "game.exe"}, {"kind": "path", "value": r"C:\Games\Game.exe"}])
        result = review_activation(book, self.plans)
        self.assertEqual((result["status"], result["reason"]), ("blocked", "rule_blocked"))
        self.assertEqual(result["rules"][0]["findings"], ["path_matching_unavailable"])
        self.assertEqual(result["rules"][0]["matches"], to_object(book)["rules"][0]["matches"])

    def test_same_current_target_and_duplicate_display_names_do_not_request_a_write(self):
        book = self.modify(1, target=A, restore_plan=A)
        same_labels = [{**row, "name": "同名"} for row in self.plans]
        result = review_activation(book, same_labels)
        self.assertEqual(result["status"], "review_ready")
        self.assertEqual((result["rules"][1]["target"], result["rules"][1]["restore_plan"]), (A, A))
        self.assertTrue(result["rules"][1]["target_is_current"])
        self.assertFalse(result["rules"][1]["enabled"])
        self.assertTrue(result["read_only"])

    def test_unused_legacy_restore_field_is_preserved_but_not_treated_as_fixed(self):
        book = self.modify(0, restore="previous", restore_plan=C)
        book = replace(book, rules=book.rules[:1])
        result = review_activation(book, self.plans[:2])
        self.assertEqual(result["status"], "review_ready")
        self.assertEqual(result["rules"][0]["restore_plan"], C)
        self.assertIsNone(result["rules"][0]["restore_name"])


if __name__ == "__main__":
    unittest.main()
