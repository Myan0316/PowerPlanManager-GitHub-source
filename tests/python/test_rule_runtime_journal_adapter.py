"""Native rule assembly with actual journal files and fake power/Win32 ports."""
from contextlib import contextmanager, ExitStack
import ctypes
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import support
from core.rule_book import parse_book
from core.rule_mode_change import LocalChoice
from core.rule_preview import Match
from core import rule_write_journal
from core.rule_write_journal import FILENAME, LocalJournalChoice, RuleWriteJournal

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop import rule_runtime_ports as ports
from desktop.autoswitch import AutoSwitcher
from desktop.rule_mode_controller import EnableChoice

A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.path = Path(self.stack.enter_context(TemporaryDirectory())) / FILENAME
        self.store = RuleWriteJournal(self.path)
        self.active = A
        self.now = 0
        self.history = self.held = self.unknown = False
        self.mark = Mock(side_effect=lambda target: setattr(self, "unknown", True))
        self.scan = self.stack.enter_context(patch.object(ports.processes, "process_names", return_value={"game.exe"}))
        self.list = self.stack.enter_context(patch.object(ports.power_plans, "list_plans", side_effect=self.inventory))
        self.read = self.stack.enter_context(patch.object(ports.power_plans, "get_active_plan_id",
                                                          side_effect=lambda: self.active))
        self.command = self.stack.enter_context(patch.object(ports.system, "powercfg", side_effect=self.submit))
        self.book = parse_book({"version": 1, "interval_seconds": 4, "rules": [
            {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "name": "Game", "order": 1, "enabled": False,
             "matches": [{"kind": "name", "value": "game.exe"}],
             "target": B, "restore": "previous", "restore_plan": None, "cooldown": 8}]})
        self.fresh_runtime()

    def fresh_runtime(self):
        self.unknown = False
        lease = ports.DesktopWriterLease(Mock(), 11)
        self.legacy = AutoSwitcher(guard=self.guard)
        self.runtime = ports.JournaledRuleRuntime(
            journal_path=self.path, lease=lease, app_guard=self.guard, legacy=self.legacy,
            read_candidate=lambda: ("a" * 64, self.book), read_interlock=lambda: (False, self.unknown),
            read_ever_armed=lambda: self.history, persist_ever_armed=self.arm, mark_unknown=self.mark,
            clock=lambda: self.now)
        self.controller = self.runtime.controller

    @contextmanager
    def guard(self):
        self.assertFalse(self.held)
        self.held = True
        try:
            yield True
        finally:
            self.held = False

    def arm(self):
        self.assertTrue(self.held)
        self.history = True

    def inventory(self):
        return [dict(id=guid, name=guid, active=guid == self.active) for guid in (A, B, C)]

    def submit(self, command, target):
        self.assertTrue(self.held and self.history and self.legacy.handoff_quiescent())
        self.assertEqual((command, target), ("/setactive", B))
        record = self.store.startup(known_active=True).record
        self.assertEqual((record.state, record.expected, record.target, record.observed),
                         ("pending", A, B, None))
        self.active = target

    def prepare(self):
        self.runtime.prepare(choice=LocalJournalChoice.INITIALIZE_NEW)

    def select_enable(self):
        review = self.controller.review_selection().review
        self.assertEqual(self.controller.select_staged(
            review, local_choice=LocalChoice.SWITCH_IDLE).status, "selected_disabled")
        review = self.controller.review_enable().review
        self.assertEqual(self.controller.enable_session(
            review, local_choice=EnableChoice.ENABLE_THIS_SESSION).status, "enabled_session")
        self.command.assert_not_called()

    def test_ready_then_exact_pending_then_one_command_then_independent_confirmation(self):
        self.assertEqual(self.runtime.startup_status().status, "uninitialized")
        self.assertEqual(self.controller.review_selection().reason, "legacy_operation_pending")
        self.prepare()
        self.select_enable()
        self.assertEqual(self.controller.tick().status, "applied")
        record = self.store.startup(known_active=True).record
        self.assertEqual((record.state, record.observed), ("confirmed", B))
        self.assertEqual(self.read.call_count, 3)
        self.assertEqual(self.controller.tick().status, "keep")
        self.command.assert_called_once_with("/setactive", B)
        self.mark.assert_not_called()

    def test_preflight_changed_plan_does_not_create_pending_or_submit(self):
        self.prepare()
        self.select_enable()
        # Driver's immediate prewrite read still sees A; assembly's full
        # preflight then observes a different active GUID before journaling.
        self.list.side_effect = [self.inventory(), self.inventory(), [
            dict(id=guid, name=guid, active=guid == C) for guid in (A, B, C)]]
        original = self.path.read_bytes()
        self.assertEqual(self.controller.tick().reason, "write_rejected_before_effect")
        self.assertEqual(self.path.read_bytes(), original)
        self.command.assert_not_called()
        self.mark.assert_not_called()

    def test_possible_submission_then_restart_never_replays_even_when_target_matches(self):
        self.prepare()
        self.select_enable()

        def timeout(*args):
            self.submit(*args)
            raise ports.system.PowerCfgError("timed out", unconfirmed=True)

        self.command.side_effect = timeout
        self.assertEqual(self.controller.tick().reason, "write_outcome_unknown")
        self.mark.assert_called_once_with(B)
        pending = self.path.read_bytes()
        self.assertEqual(self.runtime.startup_status().record.state, "pending")
        self.command.reset_mock()
        self.fresh_runtime()
        self.assertEqual(self.controller.review_selection().reason, "legacy_operation_pending")
        self.assertEqual(self.path.read_bytes(), pending)
        review = self.runtime.review_reconciliation()
        self.runtime.prepare(choice=LocalJournalChoice.ACKNOWLEDGE_CURRENT, reviewed=review)
        self.assertEqual(self.runtime.startup_status().record.state, "reconciled")
        self.assertEqual(self.controller.tick().status, "unchanged")
        self.command.assert_not_called()

    def test_reopened_confirmed_requires_reconciliation_and_gapped_provenance_blocks(self):
        self.prepare()
        self.select_enable()
        self.assertEqual(self.controller.tick().status, "applied")
        self.fresh_runtime()
        self.assertEqual(self.runtime.startup_status().status, "reconciliation_required")
        self.assertEqual(self.controller.review_selection().reason, "legacy_operation_pending")
        self.path.unlink()
        self.assertEqual(self.runtime.startup_status().status, "missing_active_journal")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_marker_not_durable_or_lost_in_session_blocks_new_command(self):
        self.runtime._persist_armed = Mock(return_value=None)
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertEqual(self.controller.review_selection().reason, "legacy_operation_pending")
        self.runtime._persist_armed = self.arm
        review = self.runtime.review_reconciliation()
        self.runtime.prepare(choice=LocalJournalChoice.ACKNOWLEDGE_CURRENT, reviewed=review)
        self.select_enable()
        self.history = False
        self.assertEqual(self.controller.tick().reason, "legacy_operation_pending")
        self.command.assert_not_called()

    def test_lost_independent_readback_keeps_pending(self):
        self.prepare()
        self.select_enable()
        self.read.side_effect = [A, A, OSError("unknown")]
        self.assertEqual(self.controller.tick().reason, "write_readback_unconfirmed")
        self.assertEqual(self.runtime.startup_status().record.state, "pending")
        self.mark.assert_called_once_with(B)
        self.command.assert_called_once()

    def test_external_change_after_durable_begin_does_not_get_overwritten(self):
        self.prepare()
        self.select_enable()
        self.read.side_effect = [A, C]
        self.assertEqual(self.controller.tick().reason, "write_outcome_unknown")
        self.assertEqual(self.runtime.startup_status().record.state, "pending")
        self.command.assert_not_called()

    def _after_durable_pending(self, change):
        publish = rule_write_journal._publish

        def changed(source, target, *, create):
            publish(source, target, create=create)
            saved = self.store.startup(known_active=True).record
            if saved and saved.state == "pending":
                change()

        return patch.object(rule_write_journal, "_publish", side_effect=changed)

    def _assert_frozen_no_replay(self):
        result = self.controller.tick()
        self.assertEqual(result.status, "frozen")
        self.assertEqual(result.reason, "write_outcome_unknown")
        self.assertEqual(self.runtime.startup_status().record.state, "pending")
        self.assertEqual(self.controller.tick(), result)
        self.command.assert_not_called()

    def test_restore_reentry_during_durable_begin_never_submits_restore(self):
        self.prepare()
        self.select_enable()
        self.assertEqual(self.controller.tick().status, "applied")
        self.assertEqual(self.active, B)
        self.command.reset_mock()
        self.scan.return_value = set()
        self.now = 1
        self.assertEqual(self.controller.tick().status, "cooldown")
        self.now = 9
        with self._after_durable_pending(lambda: setattr(self.scan, "return_value", {"GAME.EXE"})):
            self._assert_frozen_no_replay()
        self.assertEqual(self.active, B)
        self.mark.assert_called_once_with(A)

    def test_higher_priority_arrives_during_lower_rule_durable_begin(self):
        low, = self.book.rules
        high = replace(low, id="5dddaf3f-8031-496f-bca5-d257c66efc60",
                       name="Higher", order=1, matches=(Match.filename("priority.exe"),), target=C)
        self.book = replace(self.book, rules=(high, replace(low, order=2)))
        self.prepare()
        self.select_enable()
        with self._after_durable_pending(lambda: setattr(
                self.scan, "return_value", {"game.exe", "priority.exe"})):
            self._assert_frozen_no_replay()
        self.assertEqual(self.active, A)
        self.assertEqual(self.runtime.startup_status().record.target, B)
        self.mark.assert_called_once_with(B)

    def test_exit_or_failed_rescan_during_durable_begin_never_submits_switch(self):
        for changed in ("exit", "failure"):
            with self.subTest(changed=changed):
                if self.path.exists():
                    self.path.unlink()
                self.history = False
                self.scan.side_effect = None
                self.scan.return_value = {"game.exe"}
                self.fresh_runtime()
                self.prepare()
                self.select_enable()
                attr, value = (("return_value", set()) if changed == "exit"
                               else ("side_effect", OSError("Toolhelp unavailable")))
                with self._after_durable_pending(lambda: setattr(self.scan, attr, value)):
                    self._assert_frozen_no_replay()
                self.assertEqual(self.active, A)

    def test_unrelated_process_churn_and_name_case_do_not_change_decision(self):
        self.prepare()
        self.select_enable()
        with self._after_durable_pending(lambda: setattr(
                self.scan, "return_value", {"GAME.EXE", "unrelated.exe"})):
            self.assertEqual(self.controller.tick().status, "applied")
        self.command.assert_called_once_with("/setactive", B)
        self.assertEqual(self.runtime.startup_status().record.state, "confirmed")
