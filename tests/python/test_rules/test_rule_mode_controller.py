"""Session mode integration with fake ports; no disk, scheduler or Windows."""
from contextlib import contextmanager
from dataclasses import replace
import unittest

import support
from core.rules.rule_book import parse_book
from core.rules.rule_mode_change import LegacyRound, LiveEvidence, LocalChoice
from core.rules.rule_preview import Match
from desktop.rules.rule_mode_controller import EnableChoice, RuleModeController, SessionSnapshot, StopChoice

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class Ports:
    def __init__(self):
        self.active = A
        self.live = LiveEvidence("legacy", 1, 2)
        self.revision = "a" * 64
        self.pending = False
        self.plans = (A, B, C)
        self.now = 0
        self.apps = [{"name": "game.exe"}]
        self.stopped = False
        self.guard_allowed = True
        self.guard_held = False
        self.writes = []
        self.stops = 0
        self.stop_hook = self.write_hook = self.read_hook = self.guard_exit_hook = None
        self.book = parse_book({"version": 1, "interval_seconds": 4, "rules": [
            {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "name": "游戏", "order": 1, "enabled": False,
             "matches": [{"kind": "name", "value": "game.exe"}],
             "target": B, "restore": "previous", "restore_plan": None, "cooldown": 8}]})
        self.controller = self.new_session()

    def new_session(self):
        return RuleModeController(guard=self.guard, source=self.source, stop_legacy=self.stop,
                                  legacy_is_quiescent=self.quiescent, read_active=self.read, write_active=self.write)

    @contextmanager
    def guard(self):
        assert not self.guard_held, "operation guard must not be nested"
        self.guard_held = True
        try:
            yield self.guard_allowed
            if self.guard_exit_hook:
                self.guard_exit_hook()
        finally:
            self.guard_held = False

    def source(self):
        assert self.guard_held
        inventory = [{"id": guid, "name": guid, "active": guid == self.active} for guid in self.plans]
        return SessionSnapshot(self.revision, self.book, inventory, self.live, self.apps, self.now, self.pending)

    def stop(self):
        assert self.guard_held
        self.stops += 1
        if self.stop_hook:
            return self.stop_hook()
        self.stopped = True

    def quiescent(self):
        assert self.guard_held
        return self.stopped

    def read(self):
        assert self.guard_held
        return self.read_hook() if self.read_hook else self.active

    def write(self, target, expected):
        assert self.guard_held and self.stopped and self.active == expected
        self.writes.append((target, expected))
        if self.write_hook:
            return self.write_hook(target, expected)
        self.active = target

    def select(self):
        reviewed = self.controller.review_selection().review
        return self.controller.select_staged(reviewed, local_choice=LocalChoice.SWITCH_IDLE)

    def enable(self):
        reviewed = self.controller.review_enable().review
        return self.controller.enable_session(reviewed, local_choice=EnableChoice.ENABLE_THIS_SESSION)


class RuleModeControllerTests(unittest.TestCase):
    def test_selection_enable_and_tick_are_separate(self):
        port = Ports()
        self.assertEqual(port.controller.tick().status, "unchanged")
        self.assertEqual(port.stops, 0)
        self.assertEqual(port.select().status, "selected_disabled")
        self.assertEqual(port.stops, 1)
        self.assertEqual(port.controller.tick().status, "unchanged")
        self.assertEqual(port.enable().status, "enabled_session")
        self.assertEqual(port.writes, [])
        self.assertEqual(port.controller.tick().status, "applied")
        self.assertEqual(port.writes, [(B, A)])
        self.assertEqual(port.controller.tick().status, "keep")
        port.apps = []
        self.assertEqual(port.controller.tick().status, "cooldown")
        port.now = 8
        self.assertEqual(port.controller.tick().reason, "restore")
        self.assertEqual(port.writes, [(B, A), (A, B)])
        self.assertEqual(port.stops, 1)
        self.assertFalse(port.book.rules[0].enabled)

    def test_default_cancel_or_forged_local_choice_does_not_stop_or_write(self):
        port = Ports()
        for choice, status in ((None, "unchanged"), (LocalChoice.CANCEL, "unchanged"),
                               ("switch_idle", "blocked"), (True, "blocked")):
            with self.subTest(choice=choice):
                reviewed = port.controller.review_selection().review
                self.assertEqual(port.controller.select_staged(reviewed, local_choice=choice).status, status)
        self.assertEqual(port.stops, 0)
        self.assertEqual(port.writes, [])

    def test_stale_choice_and_engaged_or_unconfirmed_round_block_before_stop(self):
        port = Ports()
        for change, reason in (
            ({"revision": "b" * 64}, "selection_review_stale"),
            ({"pending": True}, "legacy_operation_pending"),
            ({"live": replace(port.live, write_unconfirmed=True)}, "write_unconfirmed"),
            ({"live": replace(port.live, round=LegacyRound(2, A, C))}, "legacy_round_engaged"),
        ):
            with self.subTest(change=change):
                reviewed = port.controller.review_selection().review
                before = {name: getattr(port, name) for name in change}
                for name, value in change.items():
                    setattr(port, name, value)
                result = port.controller.select_staged(reviewed, local_choice=LocalChoice.SWITCH_IDLE)
                self.assertEqual((result.status, result.reason), ("blocked", reason))
                for name, value in before.items():
                    setattr(port, name, value)
        self.assertEqual(port.stops, 0)
        self.assertEqual(port.writes, [])

    def test_failed_or_ambiguous_stop_does_not_allow_new_writer_or_retry(self):
        for stopped, ambiguous in ((False, False), (True, True)):
            with self.subTest(stopped=stopped, ambiguous=ambiguous):
                port = Ports()
                def stop():
                    port.stopped = stopped
                    if ambiguous:
                        raise RuntimeError("unconfirmed stop")
                port.stop_hook = stop
                result = port.select()
                self.assertEqual(result.status, "frozen")
                self.assertEqual(port.enable(), result)
                self.assertEqual(port.controller.tick(), result)
                self.assertEqual((port.stops, port.writes), (1, []))

    def test_stop_that_changes_evidence_is_not_successful_publication(self):
        port = Ports()
        def stop():
            port.stopped = True
            port.active = C
        port.stop_hook = stop
        self.assertEqual(port.select().reason, "evidence_changed_while_stopping_legacy")
        self.assertEqual(port.controller.tick().status, "frozen")
        self.assertEqual(port.writes, [])

    def test_enable_requires_fresh_distinct_review_and_no_legacy_writer(self):
        port = Ports()
        selection_review = port.controller.review_selection().review
        port.controller.select_staged(selection_review, local_choice=LocalChoice.SWITCH_IDLE)
        rejected = port.controller.enable_session(selection_review, local_choice=EnableChoice.ENABLE_THIS_SESSION)
        self.assertEqual(rejected.reason, "enable_review_required")
        enable_review = port.controller.review_enable().review
        port.active = C
        stale = port.controller.enable_session(enable_review, local_choice=EnableChoice.ENABLE_THIS_SESSION)
        self.assertEqual(stale.reason, "enable_review_stale")
        self.assertEqual(port.controller.phase, "selected_disabled")
        port.stopped = False
        self.assertEqual(port.controller.review_enable().reason, "legacy_writer_not_quiescent")
        self.assertEqual(port.writes, [])

    def test_external_plan_or_candidate_change_before_first_tick_blocks_no_write(self):
        for change in ({"active": C}, {"revision": "b" * 64}, {"stopped": False}):
            with self.subTest(change=change):
                port = Ports()
                port.select()
                port.enable()
                for name, value in change.items():
                    setattr(port, name, value)
                self.assertEqual(port.controller.tick().status, "frozen")
                self.assertEqual(port.writes, [])

    def test_legacy_writer_resuming_after_read_is_refused_before_power_write(self):
        port = Ports()
        port.select()
        port.enable()
        def reacquire():
            port.stopped = False
            return A
        port.read_hook = reacquire
        result = port.controller.tick()
        self.assertEqual((result.status, result.reason), ("frozen", "legacy_writer_not_quiescent"))
        self.assertEqual(port.writes, [])

    def test_uncertain_write_freezes_and_never_replays_even_if_plan_matches(self):
        port = Ports()
        port.select()
        port.enable()
        def timeout(target, _):
            port.active = target
            raise TimeoutError("write may already have happened")
        port.write_hook = timeout
        result = port.controller.tick()
        self.assertEqual((result.status, result.reason, port.active), ("frozen", "write_outcome_unknown", B))
        self.assertEqual(port.controller.tick(), result)
        self.assertEqual(port.writes, [(B, A)])

    def test_known_pre_effect_pause_is_visible_and_can_be_stopped_without_write(self):
        port = Ports()
        port.select()
        port.enable()
        # The active read changes after the decision snapshot, before write.
        port.read_hook = lambda: C
        paused = port.controller.tick()
        self.assertEqual((paused.status, paused.reason, port.controller.phase),
                         ("paused", "prewrite_active_changed", "paused"))
        self.assertEqual(port.controller.tick(), paused)
        self.assertEqual(port.writes, [])
        reviewed = port.controller.review_stop().stop_review
        result = port.controller.stop_session(reviewed, local_choice=StopChoice.KEEP_CURRENT)
        self.assertEqual((result.status, result.reason), ("stopped", "kept_without_plan_change"))
        self.assertEqual(port.controller.tick(), result)
        self.assertTrue(port.stopped)
        self.assertEqual((port.active, port.stops, port.writes), (A, 1, []))

    def test_stop_of_frozen_session_leaves_pending_and_never_restarts_or_replays(self):
        port = Ports()
        port.select()
        port.enable()
        def timeout(target, _):
            port.active = target
            port.pending = True
            raise TimeoutError("cannot confirm submission")
        port.write_hook = timeout
        failed = port.controller.tick()
        self.assertEqual((failed.status, port.controller.phase), ("frozen", "frozen"))
        reviewed = port.controller.review_stop().stop_review
        result = port.controller.stop_session(reviewed, local_choice=StopChoice.KEEP_CURRENT)
        self.assertEqual((result.status, result.reason, result.driver),
                         ("stopped_recovery_required", failed.reason, failed.driver))
        self.assertEqual(port.controller.tick(), result)
        self.assertEqual(port.select(), result)
        self.assertEqual(port.enable(), result)
        self.assertEqual((port.active, port.pending, port.stops, port.writes), (B, True, 1, [(B, A)]))

    def test_explicit_stop_restores_first_winner_policy_after_handoff_only_once(self):
        port = Ports()
        game, = port.book.rules
        high = replace(game, id="5dddaf3f-8031-496f-bca5-d257c66efc60", order=1,
                       matches=(Match.filename("render.exe"),), target=C, restore="plan", restore_plan=B)
        port.book = replace(port.book, rules=(high, replace(game, order=2)))
        port.select()
        port.enable()
        self.assertEqual(port.controller.tick().reason, "first_winner")
        port.apps.append({"name": "render.exe"})
        self.assertEqual(port.controller.tick().reason, "handoff")
        shown = port.controller.review_stop_restore().restore_stop_review
        self.assertEqual((shown.active, shown.target), (C, A))
        self.assertEqual(port.writes, [(B, A), (C, B)])
        stopped = port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND)
        self.assertEqual((stopped.status, stopped.reason), ("stopped", "restored_and_stopped"))
        self.assertEqual(port.controller.tick(), stopped)
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND).status,
                         "blocked")
        self.assertEqual((port.active, port.stops, port.writes), (A, 1, [(B, A), (C, B), (A, C)]))

    def test_already_on_round_restore_target_stops_without_retry_or_write(self):
        port = Ports()
        port.active = B
        port.select()
        port.enable()
        self.assertEqual(port.controller.tick().status, "keep")
        shown = port.controller.review_stop_restore().restore_stop_review
        self.assertEqual((shown.active, shown.target), (B, B))
        stopped = port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND)
        self.assertEqual((stopped.status, stopped.reason), ("stopped", "already_restored"))
        self.assertEqual(port.controller.tick(), stopped)
        self.assertEqual(port.writes, [])

    def test_restore_requires_same_live_review_and_cancel_discards_it(self):
        port = Ports()
        self.assertEqual(port.controller.review_stop_restore().reason, "no_enabled_round_to_restore")
        port.select()
        port.enable()
        self.assertEqual(port.controller.review_stop_restore().reason, "no_enabled_round_to_restore")
        port.controller.tick()
        shown = port.controller.review_stop_restore().restore_stop_review
        self.assertEqual(port.controller.stop_session(replace(shown), local_choice=StopChoice.RESTORE_ROUND).reason,
                         "restore_stop_review_required")
        shown = port.controller.review_stop_restore().restore_stop_review
        self.assertEqual(port.controller.stop_session(shown).reason, "session_not_stopped")
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND).reason,
                         "restore_stop_review_required")
        self.assertEqual(port.writes, [(B, A)])

    def test_restore_refuses_stale_or_unknown_evidence_without_new_write(self):
        for change, reason in (({"revision": "b" * 64}, "selected_candidate_or_legacy_config_changed"),
                               ({"pending": True}, "legacy_operation_pending"),
                               ({"apps": None}, "process_observation_unavailable"),
                               ({"live": LiveEvidence("legacy", 1, 3)}, "restore_stop_review_stale")):
            with self.subTest(change=change):
                port = Ports()
                port.select()
                port.enable()
                port.controller.tick()
                shown = port.controller.review_stop_restore().restore_stop_review
                for key, value in change.items():
                    setattr(port, key, value)
                result = port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND)
                self.assertEqual((result.status, result.reason), ("blocked", reason))
                self.assertEqual(port.controller.phase, "enabled_session")
                self.assertEqual(port.writes, [(B, A)])

    def test_explicit_restore_pause_persists_after_unavailable_guard_or_prewrite_read(self):
        for stage in ("review_guard", "confirm_guard", "prewrite"):
            with self.subTest(stage=stage):
                port = Ports()
                port.select()
                port.enable()
                port.controller.tick()
                shown = (port.controller.review_stop_restore().restore_stop_review
                         if stage != "review_guard" else None)
                reason = "prewrite_active_unavailable" if stage == "prewrite" else "guard_rejected"
                if stage == "prewrite":
                    port.read_hook = lambda: None
                else:
                    port.guard_allowed = False
                result = (port.controller.review_stop_restore() if stage == "review_guard" else
                          port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND))
                self.assertEqual((result.status, result.reason), ("paused", reason))
                port.read_hook, port.guard_allowed, port.apps = None, True, []
                self.assertEqual(port.controller.tick(), result)
                port.now = 60
                self.assertEqual(port.controller.tick(), result)
                keep = port.controller.review_stop().stop_review
                self.assertEqual(port.controller.stop_session(keep, local_choice=StopChoice.KEEP_CURRENT).status,
                                 "stopped")
                self.assertEqual((port.active, port.writes), (B, [(B, A)]))

    def test_restore_records_external_takeover_even_when_other_evidence_vetoes(self):
        for stage in ("review", "confirm"):
            for veto in ("pending", "uncertain_write", "candidate_changed"):
                with self.subTest(stage=stage, veto=veto):
                    port = Ports()
                    port.select()
                    port.enable()
                    port.controller.tick()
                    shown = (port.controller.review_stop_restore().restore_stop_review
                             if stage == "confirm" else None)
                    previous_revision, previous_live = port.revision, port.live
                    port.active = C
                    if veto == "pending":
                        port.pending = True
                    elif veto == "uncertain_write":
                        port.live = replace(port.live, write_unconfirmed=True)
                    else:
                        port.revision = "b" * 64
                    result = (port.controller.review_stop_restore() if stage == "review" else
                              port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND))
                    self.assertEqual((result.status, result.reason), ("held", "external_override"))
                    self.assertIsNone(result.restore_stop_review)
                    port.active = B  # outside writer returns to the old GUID before the next tick
                    port.pending, port.live, port.revision = False, previous_live, previous_revision
                    port.apps = []
                    self.assertEqual(port.controller.tick().status, "cooldown")
                    port.now = 8
                    self.assertEqual(port.controller.tick().reason, "manual_override")
                    self.assertEqual((port.active, port.writes), (B, [(B, A)]))

    def test_restore_target_removal_pauses_session_even_if_same_id_reappears(self):
        for stage in ("review", "confirm"):
            for pending in (False, True):
                with self.subTest(stage=stage, pending=pending):
                    port = Ports()
                    port.select()
                    port.enable()
                    port.controller.tick()
                    shown = (port.controller.review_stop_restore().restore_stop_review
                             if stage == "confirm" else None)
                    port.plans, port.pending = (B, C), pending
                    result = (port.controller.review_stop_restore() if stage == "review" else
                              port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND))
                    self.assertEqual((result.status, result.reason), ("paused", "restore_missing"))
                    self.assertIsNone(result.restore_stop_review)
                    self.assertEqual(port.controller.phase, "paused")
                    port.plans, port.pending, port.apps = (A, B, C), False, []
                    self.assertEqual(port.controller.tick(), result)
                    port.now = 60
                    self.assertEqual(port.controller.tick(), result)
                    self.assertEqual(port.controller.review_stop_restore(), result)
                    self.assertEqual((port.active, port.writes), (B, [(B, A)]))
                    keep = port.controller.review_stop().stop_review
                    self.assertEqual(port.controller.stop_session(keep, local_choice=StopChoice.KEEP_CURRENT).status,
                                     "stopped")
                    self.assertEqual(port.writes, [(B, A)])

    def test_restore_latches_external_takeover_during_review_or_confirmation(self):
        for transfer in ("review", "capture", "prewrite"):
            with self.subTest(transfer=transfer):
                port = Ports()
                port.select()
                port.enable()
                port.controller.tick()
                if transfer == "review":
                    port.active = C
                checked = port.controller.review_stop_restore()
                if transfer == "review":
                    self.assertIsNone(checked.restore_stop_review)
                    result = checked
                else:
                    if transfer == "capture":
                        port.active = C
                    else:
                        def external():
                            port.active = C
                            return C
                        port.read_hook = external
                    result = port.controller.stop_session(checked.restore_stop_review,
                                                          local_choice=StopChoice.RESTORE_ROUND)
                self.assertEqual(result.status, "held")
                self.assertEqual((port.active, port.writes), (C, [(B, A)]))
                port.read_hook = None
                port.active = B  # externally returns to the formerly owned plan
                self.assertEqual(port.controller.tick().reason, "manual_override")
                port.apps = []
                self.assertEqual(port.controller.tick().status, "cooldown")
                port.now = 8
                self.assertEqual(port.controller.tick().reason, "manual_override")
                self.assertEqual(port.writes, [(B, A)])

    def test_restore_uncertain_after_command_freezes_no_replay_and_keep_still_works(self):
        port = Ports()
        port.select()
        port.enable()
        port.controller.tick()
        shown = port.controller.review_stop_restore().restore_stop_review
        def uncertain(target, _):
            self.assertEqual(port.controller.tick().status, "busy")
            port.active = target
            raise TimeoutError("write may already have happened")
        port.write_hook = uncertain
        result = port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND)
        self.assertEqual((result.status, result.reason), ("frozen", "write_outcome_unknown"))
        self.assertEqual(port.controller.tick(), result)
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.RESTORE_ROUND).status,
                         "blocked")
        keep = port.controller.review_stop().stop_review
        stopped = port.controller.stop_session(keep, local_choice=StopChoice.KEEP_CURRENT)
        self.assertEqual(stopped.status, "stopped_recovery_required")
        self.assertEqual((port.active, port.writes), (A, [(B, A), (A, B)]))

    def test_stop_is_explicit_and_never_calls_the_guard_or_ports(self):
        port = Ports()
        self.assertEqual(port.controller.review_stop().reason, "session_not_stoppable")
        port.select()
        self.assertEqual(port.controller.stop_session(None).status, "unchanged")
        review = port.controller.review_stop().stop_review
        self.assertEqual(port.controller.stop_session(review, local_choice="keep_current").status, "blocked")
        self.assertEqual(port.controller.tick().status, "unchanged")
        port.guard_exit_hook = lambda: self.fail("stop must not call hardware or the app guard")
        result = port.controller.stop_session(review, local_choice=StopChoice.KEEP_CURRENT)
        self.assertEqual(port.controller.phase, "stopped")
        self.assertEqual(port.controller.tick(), result)
        self.assertEqual((port.active, port.stops, port.writes), (A, 1, []))

    def test_stop_rejects_foreign_replaced_or_stale_reviews(self):
        port, foreign = Ports(), Ports()
        port.select()
        port.enable()
        foreign.select()
        foreign.enable()
        old = port.controller.review_stop().stop_review
        shown = port.controller.review_stop().stop_review
        self.assertEqual(old, shown)
        self.assertEqual(port.controller.stop_session(old, local_choice=StopChoice.KEEP_CURRENT).reason,
                         "stop_review_required")
        shown = port.controller.review_stop().stop_review
        other = foreign.controller.review_stop().stop_review
        self.assertEqual(shown, other)
        self.assertEqual(port.controller.stop_session(other, local_choice=StopChoice.KEEP_CURRENT).reason,
                         "stop_review_required")
        shown = port.controller.review_stop().stop_review
        self.assertEqual(port.controller.tick().status, "applied")
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.KEEP_CURRENT).reason,
                         "stop_review_stale")
        shown = port.controller.review_stop().stop_review
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.KEEP_CURRENT).status, "stopped")
        port.now = 99
        port.apps = []
        self.assertEqual(port.controller.tick().status, "stopped")
        self.assertEqual((port.active, port.stops, port.writes), (B, 1, [(B, A)]))

    def test_stop_during_native_tick_is_busy_and_does_not_reserve_stop(self):
        port = Ports()
        port.select()
        port.enable()
        shown = port.controller.review_stop().stop_review
        def submitting(target, _):
            self.assertEqual(port.controller.review_stop().status, "busy")
            self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.KEEP_CURRENT).status, "busy")
            port.active = target
        port.write_hook = submitting
        self.assertEqual(port.controller.tick().status, "applied")
        self.assertEqual(port.controller.phase, "enabled_session")
        self.assertEqual(port.controller.stop_session(shown, local_choice=StopChoice.KEEP_CURRENT).reason,
                         "stop_review_stale")
        self.assertEqual(port.controller.tick().status, "keep")
        self.assertEqual(port.writes, [(B, A)])

    def test_interrupt_during_write_is_immediately_frozen_without_replay(self):
        port = Ports()
        port.select()
        port.enable()
        def interrupt(target, _):
            port.active = target
            raise KeyboardInterrupt()
        port.write_hook = interrupt
        with self.assertRaises(KeyboardInterrupt):
            port.controller.tick()
        self.assertEqual((port.controller.phase, port.controller.tick().reason), ("frozen", "driver_interrupted"))
        self.assertEqual(port.writes, [(B, A)])

    def test_restart_is_unarmed_and_reentrant_callback_cannot_start_second_writer(self):
        port = Ports()
        port.select()
        port.enable()
        restarted = port.new_session()
        self.assertEqual(restarted.tick().status, "unchanged")
        self.assertEqual(restarted.phase, "legacy")
        self.assertEqual(port.writes, [])
        observed = []
        def write(target, _):
            observed.append(port.controller.tick().status)
            port.active = target
        port.write_hook = write
        self.assertEqual(port.controller.tick().status, "applied")
        self.assertEqual(observed, ["busy"])
        self.assertEqual(port.writes, [(B, A)])

    def test_guard_rejection_is_no_effect_and_exit_failure_never_enables_after_stop(self):
        port = Ports()
        reviewed = port.controller.review_selection().review
        port.guard_allowed = False
        self.assertEqual(port.controller.select_staged(reviewed, local_choice=LocalChoice.SWITCH_IDLE).reason,
                         "guard_rejected")
        self.assertEqual(port.stops, 0)
        port.guard_allowed = True
        def fail():
            raise RuntimeError("guard exit")
        port.guard_exit_hook = fail
        result = port.controller.select_staged(reviewed, local_choice=LocalChoice.SWITCH_IDLE)
        self.assertEqual(result.status, "frozen")
        self.assertEqual((port.stops, port.writes), (1, []))


if __name__ == "__main__":
    unittest.main()
