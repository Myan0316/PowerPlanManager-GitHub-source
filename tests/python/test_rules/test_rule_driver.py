"""An injected rule driver must never replay an uncertain plan write."""
from contextlib import contextmanager
from threading import Event, Thread
import unittest

import support
from core.rules.rule_driver import RuleDriver, Snapshot, WriteRejectedBeforeEffect
from core.rules.rule_preview import Match, Rule

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class Ports:
    def __init__(self):
        self.active = A
        self.running = ["game.exe"]
        self.now = 0
        self.rule = Rule("game", "游戏", True, 1, (Match.filename("game.exe"),), B, "previous", None, 8)
        self.events = []
        self.writes = []
        self.allowed = True
        self.held = False
        self.snapshot_hook = self.read_hook = self.write_hook = self.exit_hook = None
        self.driver = RuleDriver(source=self.snapshot, read_active=self.read, write_active=self.write,
                                 guard=self.guard)

    @contextmanager
    def guard(self):
        assert not self.held
        self.held = True
        self.events.append("guard-enter")
        try:
            yield self.allowed
            if self.exit_hook:
                self.exit_hook()
        finally:
            self.events.append("guard-exit")
            self.held = False

    def snapshot(self):
        assert self.held
        self.events.append("source")
        if self.snapshot_hook:
            self.snapshot_hook()
        return Snapshot((self.rule,), tuple({"id": item, "name": item, "active": item == self.active}
                        for item in (A, B, C)), tuple({"name": name} for name in self.running), self.now)

    def read(self):
        assert self.held
        self.events.append("read")
        return self.read_hook() if self.read_hook else self.active

    def write(self, target, expected):
        assert self.held
        self.events.append("write")
        self.writes.append((target, expected))
        if self.write_hook:
            return self.write_hook(target, expected)
        self.active = target


class RuleDriverTests(unittest.TestCase):
    def test_expected_read_write_readback_are_ordered_and_no_repeat(self):
        port = Ports()
        outcome = port.driver.tick()
        self.assertEqual((outcome.status, outcome.reason), ("applied", "first_winner"))
        self.assertEqual(port.events, ["guard-enter", "source", "read", "write", "read", "guard-exit"])
        self.assertEqual(port.writes, [(B, A)])
        self.assertEqual(port.driver.state.round.last_confirmed_active, B)
        self.assertEqual(port.driver.tick().status, "keep")
        port.running = []
        self.assertEqual(port.driver.tick().status, "cooldown")
        port.now = 8
        self.assertEqual(port.driver.tick().reason, "restore")
        self.assertEqual(port.writes, [(B, A), (A, B)])
        self.assertIsNone(port.driver.state.round)

    def test_guard_refusal_is_no_write_and_interrupts_old_cooldown(self):
        port = Ports()
        self.assertEqual(port.driver.tick().status, "applied")
        port.running = []
        self.assertEqual(port.driver.tick().state.round.absent_since, 0)
        port.events.clear()
        port.allowed = False
        port.now = 20
        outcome = port.driver.tick()
        self.assertEqual((outcome.status, outcome.reason), ("blocked", "guard_rejected"))
        self.assertEqual(port.events, ["guard-enter", "guard-exit"])
        self.assertIsNone(outcome.state.round.absent_since)
        port.allowed = True
        self.assertEqual(port.driver.tick().state.round.absent_since, 20)
        self.assertEqual(port.writes, [(B, A)])

    def test_failed_prewrite_read_is_not_a_write_or_unknown_outcome(self):
        port = Ports()
        port.read_hook = lambda: None
        result = port.driver.tick()
        self.assertEqual((result.status, result.reason), ("blocked", "prewrite_active_unavailable"))
        self.assertEqual(port.writes, [])
        port.read_hook = None
        self.assertEqual(port.driver.tick().status, "applied")

    def test_external_change_between_snapshot_and_first_write_pauses(self):
        port = Ports()
        def external_switch():
            port.active = C
            return port.active
        port.read_hook = external_switch
        result = port.driver.tick()
        self.assertEqual((result.status, result.reason), ("paused", "prewrite_active_changed"))
        self.assertEqual(port.driver.tick(), result)
        self.assertEqual(port.writes, [])
        self.assertIsNone(port.driver.state.round)

    def test_external_change_between_snapshot_and_restore_is_latched(self):
        port = Ports()
        port.driver.tick()
        port.running = []
        port.driver.tick()
        port.now = 8
        def external_switch():
            port.active = C
            return port.active
        port.read_hook = external_switch
        result = port.driver.tick()
        self.assertEqual((result.status, result.reason), ("held", "prewrite_active_changed"))
        self.assertTrue(result.state.round.policy.overridden)
        self.assertEqual(port.writes, [(B, A)])

    def test_explicit_no_effect_refusal_pauses_but_does_not_freeze_unknown(self):
        port = Ports()
        def rejected(*_):
            raise WriteRejectedBeforeEffect("opaque provider reason")
        port.write_hook = rejected
        result = port.driver.tick()
        self.assertEqual((result.status, result.reason), ("paused", "write_rejected_before_effect"))
        self.assertEqual(port.active, A)
        self.assertIsNone(port.driver.state.round)
        self.assertEqual(port.driver.tick(), result)
        self.assertEqual(port.writes, [(B, A)])

    def test_unconfirmed_write_and_readback_never_commit_or_replay(self):
        for mode, reason in (
            ("write_timeout_after_effect", "write_outcome_unknown"),
            ("nonempty_ack", "write_response_unknown"),
            ("postread_mismatch", "write_readback_unconfirmed"),
            ("postread_exception", "write_readback_unconfirmed"),
        ):
            with self.subTest(mode=mode):
                port = Ports()
                def write(target, _):
                    port.active = target
                    if mode == "write_timeout_after_effect":
                        raise TimeoutError("opaque provider reason")
                    if mode == "nonempty_ack":
                        return False
                    if mode == "postread_mismatch":
                        port.read_hook = lambda: C
                    if mode == "postread_exception":
                        def fail():
                            raise OSError("opaque provider reason")
                        port.read_hook = fail
                port.write_hook = write
                result = port.driver.tick()
                self.assertEqual((result.status, result.reason), ("frozen", reason))
                self.assertIsNone(port.driver.state.round)
                self.assertEqual(port.driver.tick(), result)
                self.assertEqual(port.driver.note_user_override(), result)
                self.assertEqual(port.writes, [(B, A)])
                self.assertEqual(port.events.count("guard-enter"), 1)

    def test_reentrant_callback_cannot_start_a_second_tick_or_override(self):
        port = Ports()
        seen = []
        def inside_write(target, _):
            seen.extend((port.driver.tick().status, port.driver.note_user_override().status))
            port.active = target
        port.write_hook = inside_write
        result = port.driver.tick()
        self.assertEqual(seen, ["busy", "busy"])
        self.assertEqual(result.status, "applied")
        self.assertFalse(result.state.round.policy.overridden)
        self.assertEqual(port.writes, [(B, A)])

    def test_concurrent_caller_is_busy_while_first_snapshot_is_under_guard(self):
        port = Ports()
        entered, proceed = Event(), Event()
        observed = []
        def inside_snapshot():
            entered.set()
            if not proceed.wait(3):
                raise RuntimeError("test barrier")
        port.snapshot_hook = inside_snapshot
        worker = Thread(target=lambda: observed.append(port.driver.tick()))
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(port.driver.tick().status, "busy")
            self.assertEqual(port.driver.note_user_override().status, "busy")
        finally:
            proceed.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual([result.status for result in observed], ["applied"])
        self.assertEqual(port.writes, [(B, A)])

    def test_guard_failure_after_completed_write_does_not_retry(self):
        port = Ports()
        def failure():
            raise RuntimeError("external lock failed returning")
        port.exit_hook = failure
        result = port.driver.tick()
        self.assertEqual((result.status, result.reason), ("frozen", "guard_failed_after_write"))
        self.assertEqual(result.state.round.last_confirmed_active, B)
        self.assertEqual(port.driver.tick(), result)
        self.assertEqual(port.writes, [(B, A)])


if __name__ == "__main__":
    unittest.main()
