"""Multi-rule state and proposed writes, with no OS imports or effects."""
from dataclasses import replace
import unittest

import support
from core.rules.rule_preview import Match, Rule
from core.rules.rule_runtime import LiveState, confirm_write, note_override, plan_tick

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
D = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


class LiveRuleTests(unittest.TestCase):
    game = Rule("game", "游戏", True, 1, (Match.filename("game.exe"),), B, "previous", None, 8)
    render = Rule("render", "渲染", True, 2, (Match.filename("render.exe"),), C, "plan", D, 13)
    rules = (render, game)  # Input order is not priority.

    @staticmethod
    def inventory(active, missing):
        return [{"id": item, "name": name, "active": item == active}
                for item, name in ((A, "休息"), (B, "游戏"), (C, "渲染"), (D, "恢复"))
                if item not in missing]

    def tick(self, state, active, names, now, *, rules=None, missing=()):
        observed = None if names is None else [
            dict(name=name + ".exe") if isinstance(name, str) else name for name in names]
        return plan_tick(state, rules if rules is not None else self.rules,
                         self.inventory(active, missing), observed, now)

    def drive(self, state, active, names, now, expected, **kwargs):
        decision = self.tick(state, active, names, now, **kwargs)
        if expected is None:
            self.assertIsNone(decision.intent)
            return decision.state, active
        self.assertEqual((decision.intent.expected_active, decision.intent.target), (active, expected))
        return confirm_write(decision.state, decision.intent, expected), expected

    def test_priority_and_first_winner_policy_in_all_arrival_departure_orders(self):
        for first, departing, handoff, restore, delay in (
            ("game", "game", C, A, 8),
            ("game", "render", None, A, 8),
            ("render", "game", C, D, 13),
            ("render", "render", None, D, 13),
        ):
            with self.subTest(first=first, departing=departing):
                state, active = self.drive(LiveState(), A, [first], 0, B if first == "game" else C)
                state, active = self.drive(state, active, ["render", "game"], 1, B if first == "render" else None)
                remaining = "game" if departing == "render" else "render"
                state, active = self.drive(state, active, [remaining], 2, handoff)
                self.assertEqual((state.round.policy.started_by, state.round.previous,
                                  state.round.policy.restore_target, state.round.policy.cooldown),
                                 (first, A, restore, delay))
                state, active = self.drive(state, active, [], 3, None)
                state, active = self.drive(state, active, [], 3 + delay - .1, None)
                state, active = self.drive(state, active, [], 3 + delay, restore)
                self.assertIsNone(state.round)

    def test_matching_same_target_uses_no_write_even_when_winner_changes(self):
        rules = (self.game, replace(self.render, target=B))
        state, active = self.drive(LiveState(), B, ["render"], 0, None, rules=rules)
        self.assertEqual(state.round.policy.started_by, "render")
        state, active = self.drive(state, active, ["game", "render"], 1, None, rules=rules)
        self.assertEqual((state.round.winner, state.round.policy.restore_target), ("game", D))

    def test_repeated_proposal_is_not_commit_and_stale_confirmation_refused(self):
        state = LiveState()
        first = self.tick(state, A, ["game"], 0)
        repeated = self.tick(state, A, ["game"], 1)
        self.assertEqual(first, repeated)
        self.assertIs(first.state, state)
        self.assertIsNone(state.round)
        for observed in (None, A, C):
            with self.subTest(observed=observed), self.assertRaises(ValueError):
                confirm_write(state, first.intent, observed)
        verified = confirm_write(state, repeated.intent, B)
        self.assertEqual(verified.round.last_confirmed_active, B)
        with self.assertRaisesRegex(ValueError, "Stale"):
            confirm_write(verified, first.intent, B)

    def test_reentry_invalidates_restore_even_with_unconfirmed_handoff(self):
        state, active = self.drive(LiveState(), A, ["game"], 0, B)
        state, active = self.drive(state, active, [], 1, None)
        restore = self.tick(state, active, [], 9)
        handoff = self.tick(state, active, ["render"], 9)
        self.assertEqual((restore.intent.target, handoff.intent.target), (A, C))
        self.assertIsNone(handoff.state.round.absent_since)
        self.assertEqual(handoff.state.round.last_confirmed_active, B)
        with self.assertRaisesRegex(ValueError, "Stale"):
            confirm_write(handoff.state, restore.intent, A)

    def test_unknown_match_and_active_inventory_restart_confirmed_absence(self):
        for names, during in ((None, B), ([], None)):
            with self.subTest(names=names, during=during):
                state, active = self.drive(LiveState(), A, ["game"], 0, B)
                state, active = self.drive(state, active, [], 1, None)
                unknown = self.tick(state, during, names, 10)
                self.assertEqual(unknown.status, "blocked")
                self.assertIsNone(unknown.intent)
                self.assertIsNone(unknown.state.round.absent_since)
                self.assertEqual(unknown.state.round.policy, state.round.policy)
                state, active = self.drive(unknown.state, B, [], 11, None)
                state, active = self.drive(state, active, [], 18.9, None)
                state, _ = self.drive(state, active, [], 19, A)
                self.assertIsNone(state.round)

    def test_unverified_higher_exact_path_never_yields_to_lower_filename(self):
        rules = (replace(self.game, matches=(Match.exact(r"C:\Games\game.exe"),)), self.render)
        decision = self.tick(LiveState(), A, ["game", "render"], 0, rules=rules)
        self.assertEqual((decision.status, decision.reason, decision.intent),
                         ("blocked", "higher_priority_unverified", None))

    def test_external_or_explicit_override_latches_until_fresh_confirmed_absence(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                state, _ = self.drive(LiveState(), A, ["game"], 0, B)
                state = note_override(state) if explicit else self.tick(state, C, None, 1).state
                self.assertTrue(state.round.policy.overridden)
                for names, timestamp in ((["render"], 2), ([], 3), (None, 12), ([], 14), ([], 21.9)):
                    state, _ = self.drive(state, C, names, timestamp, None)
                    self.assertIsNotNone(state.round)
                state, _ = self.drive(state, C, [], 22, None)
                self.assertIsNone(state.round)

    def test_disappearing_target_blocks_without_automatic_fallback_or_restore(self):
        state, active = self.drive(LiveState(), A, ["game"], 0, B)
        for names, missing, why in ((["render"], (C,), "target_missing"), ([], (A,), "restore_missing")):
            decision = self.tick(state, active, names, 100, missing=missing)
            self.assertEqual((decision.status, decision.reason, decision.intent), ("blocked", why, None))


if __name__ == "__main__":
    unittest.main()
