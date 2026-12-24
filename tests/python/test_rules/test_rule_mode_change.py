"""Pure local mode decisions never change settings, workers or active plans."""
from dataclasses import replace
import unittest

import support
from core.rules.rule_book import parse_book, to_object
from core.rules.rule_mode_change import (
    LegacyRound, LiveEvidence, LocalChoice, ModeDecision, RequiredRestore,
    plan_mode_change, review_mode_change,
)

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class ModeChangeTests(unittest.TestCase):
    def setUp(self):
        self.book = parse_book({"version": 1, "interval_seconds": 5, "rules": [
            {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "order": 3, "name": "游戏", "enabled": False,
             "matches": [{"kind": "name", "value": "game.exe"}], "target": B,
             "restore": "previous", "restore_plan": None, "cooldown": 8},
            {"id": "ca10e75a-5df5-4d6d-aafe-e0d22f003290", "order": 11, "name": "渲染", "enabled": False,
             "matches": [{"kind": "name", "value": "render.exe"}], "target": A,
             "restore": "previous", "restore_plan": None, "cooldown": 13}]})
        self.plans = self.inventory()
        self.live = LiveEvidence("legacy", 3, 7)
        self.reviewed = review_mode_change(self.book, self.plans, self.live).observation

    @staticmethod
    def inventory(active=A):
        return [{"id": identifier, "name": name, "active": identifier == active}
                for identifier, name in ((A, "A"), (B, "B"), (C, "C"))]

    def decide(self, choice, *, reviewed=None, book=None, plans=None, live=None):
        return plan_mode_change(reviewed if reviewed is not None else self.reviewed,
                                book if book is not None else self.book,
                                plans if plans is not None else self.plans,
                                live if live is not None else self.live, local_choice=choice)

    def test_default_preserve_cancel_and_untrusted_values_never_propose_actions(self):
        for choice, status, reason in (
            (None, "unchanged", "legacy_preserved"),
            (LocalChoice.PRESERVE_LEGACY, "unchanged", "legacy_preserved"),
            (LocalChoice.CANCEL, "unchanged", "cancelled"),
            (True, "blocked", "invalid_local_choice"),
            ("switch_idle", "blocked", "invalid_local_choice"),
        ):
            with self.subTest(choice=choice):
                self.assertEqual(self.decide(choice), ModeDecision(status, reason))
        rejected = plan_mode_change(None, self.book, self.plans, self.live, local_choice=LocalChoice.SWITCH_IDLE)
        self.assertEqual(rejected, ModeDecision("blocked", "review_required"))

    def test_idle_review_requires_separate_enable_and_preserves_canonical_book(self):
        decision = self.decide(LocalChoice.SWITCH_IDLE, plans=list(reversed(self.plans)))
        self.assertEqual((decision.status, decision.reason, decision.restore),
                         ("proposed", "separate_enable_required", None))
        self.assertEqual(decision.steps, (
            "recheck_under_shared_guard", "back_up_exact_legacy_config", "prepare_separate_disabled_config",
            "stop_and_verify_legacy_worker", "publish_one_disabled_multi_config",
            "leave_multi_rules_disabled_pending_separate_enable"))
        self.assertEqual(to_object(self.reviewed.drafts), to_object(self.book))
        self.assertTrue(all(not row.enabled for row in self.reviewed.drafts.rules))
        self.assertEqual(self.decide(LocalChoice.STOP_AND_KEEP).reason, "round_choice_not_applicable")

    def test_exact_contents_and_both_generations_bind_to_review(self):
        options = []
        for field, value in (("cooldown", 21), ("name", "另一个名称"), ("order", 1)):
            content = to_object(self.book)
            content["rules"][0][field] = value
            options.append({"book": parse_book(content)})
        options.extend((
            {"live": replace(self.live, config_generation=4)},
            {"live": replace(self.live, inventory_generation=8)},
            {"plans": self.inventory(B)},
            {"plans": self.plans[:2]},  # Unused but observed GUID disappeared.
            {"plans": [{**row, "name": "renamed" if row["id"] == C else row["name"]}
                       for row in self.plans]},
            {"live": replace(self.live, round=LegacyRound(1, A, C))},
        ))
        for updates in options:
            with self.subTest(updates=updates):
                self.assertEqual(self.decide(LocalChoice.SWITCH_IDLE, **updates),
                                 ModeDecision("blocked", "review_stale"))

    def test_unknown_writes_and_bad_evidence_do_not_propose_transition_or_restore(self):
        for live, reason in (
            (replace(self.live, write_unconfirmed=True), "write_unconfirmed"),
            (replace(self.live, mode="multi"), "legacy_mode_not_selected"),
            (replace(self.live, config_generation=True), "invalid_live_evidence"),
            (replace(self.live, inventory_generation=-1), "invalid_live_evidence"),
        ):
            with self.subTest(live=live):
                self.assertEqual(self.decide(LocalChoice.SWITCH_IDLE, live=live),
                                 ModeDecision("blocked", reason))
        result = review_mode_change(self.book, self.plans + [self.plans[1]], self.live)
        self.assertEqual((result.status, result.reason, result.observation),
                         ("blocked", "inventory_unverified", None))

    def test_engaged_round_requires_choice_and_binds_guarded_restore_before_publication(self):
        live = replace(self.live, round=LegacyRound(4, A, C))
        reviewed = review_mode_change(self.book, self.plans, live).observation
        def decide(choice, current=live):
            return self.decide(choice, reviewed=reviewed, live=current)
        self.assertEqual(decide(None), ModeDecision("unchanged", "legacy_preserved"))
        self.assertEqual(decide(LocalChoice.SWITCH_IDLE), ModeDecision("needs_choice", "legacy_round_engaged"))
        keep = decide(LocalChoice.STOP_AND_KEEP)
        restored = decide(LocalChoice.STOP_AND_RESTORE)
        self.assertEqual(keep.status, "proposed")
        self.assertIsNone(keep.restore)
        self.assertEqual(restored.restore, RequiredRestore(A, C, 4))
        restore_step = "restore_legacy_round_and_verify_readback"
        self.assertEqual(tuple(step for step in restored.steps if step != restore_step), keep.steps)
        self.assertLess(restored.steps.index("prepare_separate_disabled_config"), restored.steps.index(restore_step))
        self.assertLess(restored.steps.index(restore_step), restored.steps.index("stop_and_verify_legacy_worker"))
        self.assertEqual(decide(LocalChoice.STOP_AND_RESTORE, replace(live, round=replace(live.round, round_id=5))),
                         ModeDecision("blocked", "review_stale"))

    def test_unowned_or_missing_restore_is_refused_but_explicit_keep_remains_possible(self):
        for round_, plans_, reason in (
            (LegacyRound(1, B, C), self.plans, "legacy_round_no_longer_owns_active_plan"),
            (LegacyRound(1, A, C, overridden=True), self.plans, "legacy_round_no_longer_owns_active_plan"),
            (LegacyRound(1, A, C), self.plans[:2], "legacy_restore_target_missing"),
        ):
            with self.subTest(round_=round_):
                live = replace(self.live, round=round_)
                reviewed = review_mode_change(self.book, plans_, live).observation
                result = self.decide(LocalChoice.STOP_AND_RESTORE, reviewed=reviewed, plans=plans_, live=live)
                self.assertEqual(result, ModeDecision("blocked", reason))
                keep = self.decide(LocalChoice.STOP_AND_KEEP, reviewed=reviewed, plans=plans_, live=live)
                self.assertEqual(keep.status, "proposed")
                self.assertIsNone(keep.restore)

    def test_restore_to_already_active_plan_is_no_write(self):
        live = replace(self.live, round=LegacyRound(4, A, A))
        reviewed = review_mode_change(self.book, self.plans, live).observation
        result = self.decide(LocalChoice.STOP_AND_RESTORE, reviewed=reviewed, live=live)
        self.assertEqual(result.status, "proposed")
        self.assertIsNone(result.restore)
        self.assertNotIn("restore_legacy_round_and_verify_readback", result.steps)


if __name__ == "__main__":
    unittest.main()
