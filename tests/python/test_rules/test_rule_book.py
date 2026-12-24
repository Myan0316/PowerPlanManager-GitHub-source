"""Schema and failure isolation for independent draft files, with disposable storage."""

from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import support
from core.rules.rule_book import DraftRuleStore, _writer_lock, migrate_legacy, move_draft, parse_book, to_object


ID = "4dddaf3f-8031-496f-bca5-d257c66efc60"


class RuleBookTests(unittest.TestCase):
    def setUp(self):
        self.legacy = {"Enabled": True, "Processes": ["Game.exe"], "TargetPlan": support.PLAN_B,
                       "Restore": "plan", "RestorePlan": support.PLAN_A, "CooldownSeconds": 13,
                       "IntervalSeconds": 5}
        self.book = migrate_legacy(self.legacy, ID)
        self.disabled = replace(self.book, rules=(replace(self.book.rules[0], enabled=False),))
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / "data" / "rules.json"
        self.store = DraftRuleStore(self.path)

    def test_exact_legacy_preview_and_strict_round_trip(self):
        self.assertFalse(self.path.exists())
        restored = to_object(self.book)
        self.assertEqual(restored["interval_seconds"], 5)
        self.assertEqual(restored["rules"][0], {
            "order": 1, "name": "原有规则", "id": ID, "enabled": True,
            "matches": [{"kind": "name", "value": "game.exe"}], "target": support.PLAN_B,
            "restore": "plan", "restore_plan": support.PLAN_A, "cooldown": 13})
        self.assertEqual(parse_book(restored), self.book)
        self.assertEqual(self.legacy["Processes"], ["Game.exe"])

    def test_move_swaps_sparse_adjacent_ranks_and_rejects_enabled_books(self):
        original = to_object(self.book)
        other = "ca10e75a-5df5-4d6d-aafe-e0d22f003290"
        first = {**original["rules"][0], "order": 3, "enabled": False}
        second = {**first, "id": other, "name": "第二份", "order": 11}
        original["rules"] = [second, first]
        before = parse_book(original)
        after = move_draft(before, other, "up")
        self.assertEqual(to_object(after)["rules"], [{**second, "order": 3}, {**first, "order": 11}])
        self.assertEqual(to_object(before)["rules"], [first, second])
        original["rules"][0]["enabled"] = True
        with self.assertRaisesRegex(ValueError, "全部停用"):
            move_draft(parse_book(original), other, "up")

    def test_persisted_conditions_roundtrip_and_backup_never_drops_them(self):
        from core.rules.rule_draft_backup import parse_backup, prepare_backup, preview_migration

        value = to_object(self.disabled)
        condition = {"app_match": "foreground", "power": "battery"}
        value["rules"][0]["condition"] = condition
        raw, stored = self.store.save(parse_book(value), expected=None)
        self.assertEqual(self.store.read(), (raw, stored))
        self.assertEqual(to_object(stored), value)
        backup = parse_backup(prepare_backup(stored, "complete").payload)
        self.assertEqual(backup.book, stored)
        review = preview_migration(backup, replace(stored, rules=()), {support.PLAN_A, support.PLAN_B})
        self.assertEqual(review["rows"][0]["condition"], condition)
        self.assertEqual(review["rows"][0]["issues"], [])
        self.assertEqual(review["can_review_count"], 1)
        for invalid in (None, {"app_match": "foreground"}, {**condition, "script": "invalid"},
                        {"app_match": "foreground", "power": "unknown"}):
            value["rules"][0]["condition"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_book(value)
        self.assertEqual(to_object(migrate_legacy({**self.legacy, "Supply": "ac"}, ID))["rules"][0]["condition"],
                         {"app_match": "running", "power": "ac"})

    def test_rejects_unknown_flags_duplicates_and_unsupported_versions(self):
        real = to_object(self.book)
        for candidate in ({**real, "version": True}, {**real, "version": 2},
                          {**real, "apply": True},
                          {**real, "rules": [*real["rules"], *real["rules"]]},
                          {**real, "rules": [{**real["rules"][0], "restore_plan": None}]},
                          {**real, "rules": [{**real["rules"][0], "matches": [{"kind":"shell","value":"game.exe"}]}]}):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                parse_book(candidate)

    def test_store_writes_separate_file_and_declines_stale_or_corrupt_configuration(self):
        self.assertIsNone(self.store.read()[0])
        with self.assertRaisesRegex(ValueError, "只能保存停用"):
            self.store.save(self.book, expected=None)
        raw, _ = self.store.save(self.disabled, expected=None)
        self.assertEqual(self.store.read(), (raw, self.disabled))
        with self.assertRaisesRegex(ValueError, "重新读取"):
            self.store.save(self.disabled, expected=None)
        self.path.write_bytes(b'{"version":1,"version":1}')
        with self.assertRaisesRegex(ValueError, "已保留"):
            self.store.save(self.disabled, expected=raw)
        self.assertEqual(self.path.read_bytes(), b'{"version":1,"version":1}')

    def test_failed_replace_leaves_prior_bytes_and_removes_temporary_file(self):
        before, _ = self.store.save(self.disabled, expected=None)
        altered = to_object(self.disabled)
        altered["rules"][0]["name"] = "新草稿"
        with patch("core.rules.rule_book.os.replace", side_effect=OSError("拒绝")):
            with self.assertRaises(OSError):
                self.store.save(parse_book(altered), expected=before)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {"rules.json", ".rules.json.lock"})

    def test_second_store_cannot_enter_the_same_compare_and_publish_section(self):
        before, _ = self.store.save(self.disabled, expected=None)
        lock = self.path.with_name(".rules.json.lock")
        with _writer_lock(lock):
            with self.assertRaisesRegex(ValueError, "正在保存"):
                DraftRuleStore(self.path).save(self.disabled, expected=before)
        self.assertEqual(self.path.read_bytes(), before)
