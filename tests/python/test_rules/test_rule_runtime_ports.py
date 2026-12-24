"""Native bridge orchestration: all Windows boundaries are substituted."""
from contextlib import contextmanager, ExitStack
import ctypes
import unittest
from unittest.mock import Mock, patch

import support
from core.rules.rule_book import parse_book
from core.rules.rule_mode_change import LocalChoice
from desktop.rules.rule_mode_controller import EnableChoice

A, B = support.PLAN_A, support.PLAN_B


if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.rules.autoswitch import AutoSwitcher, activate_unprivileged
from desktop.rules import rule_runtime_ports as ports


class SharedSchedulingWorkerTests(unittest.TestCase):
    def test_auxiliary_runs_on_existing_worker_with_legacy_power_disabled(self):
        from threading import Event, current_thread

        ran = Event()
        workers = []

        class Auxiliary:
            active = True
            def tick(self):
                workers.append(current_thread().name)
                self.active = False
                ran.set()

        read = Mock()
        write = Mock()
        switcher = AutoSwitcher(list_processes=read, set_active=write, auxiliary=Auxiliary())
        self.addCleanup(switcher.stop)
        switcher.start()
        self.assertTrue(ran.wait(2))
        self.assertTrue(switcher.stop(timeout=2))
        self.assertEqual(workers, ["AutoSwitcher"])
        read.assert_not_called()
        write.assert_not_called()


class RuntimePortTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self._cleanup)
        self.stack = ExitStack()
        self.native = Mock()
        self.stack.enter_context(patch.object(ports, "_kernel32", return_value=self.native))
        self.last_error = 0

        def create(*args):
            self.last_error = 183 if self.native.Open else 0
            self.native.Open = True
            return 23 if self.last_error else 11

        def close(handle):
            if handle == 11:
                self.native.Open = False
            return True

        self.native.Open = False
        self.native.CreateEventW.side_effect = create
        self.native.CloseHandle.side_effect = close
        self.stack.enter_context(patch.object(ports.ctypes, "get_last_error",
                                              side_effect=lambda: self.last_error, create=True))
        self.stack.enter_context(patch.object(ports.ctypes, "set_last_error", create=True))
        self.lease = ports.DesktopWriterLease.acquire()
        self.config = dict(Enabled=True, Processes=["game.exe"], TargetPlan=B,
                           Restore="previous", RestorePlan=None, CooldownSeconds=8, IntervalSeconds=4)
        self.calls = []
        self.pending = self.unknown = self.held = False
        self.allowed = True
        self.active = A
        self.legacy = AutoSwitcher(guard=self.guard, list_processes=lambda: {"game.exe"},
                                   get_active=lambda: self.active, set_active=self.legacy_write)
        self.legacy.configure(self.config)
        self.book = parse_book({"version": 1, "interval_seconds": 4, "rules": [
            {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "name": "Game", "order": 1, "enabled": False,
             "matches": [{"kind": "name", "value": "game.exe"}],
             "target": B, "restore": "previous", "restore_plan": None, "cooldown": 8}]})
        self.list = self.stack.enter_context(patch.object(ports.power_plans, "list_plans", side_effect=self.rows))
        self.read = self.stack.enter_context(patch.object(ports.power_plans, "get_active_plan_id",
                                                          side_effect=lambda: self.active))
        self.scan = self.stack.enter_context(patch.object(ports.processes, "process_names", return_value={"game.exe"}))
        self.write = self.stack.enter_context(patch.object(ports, "activate_unprivileged", side_effect=self.write_native))
        self.runtime = ports.NativeRuleRuntimePorts(
            lease=self.lease, app_guard=self.guard, legacy=self.legacy,
            read_candidate=lambda: ("a" * 64, self.book),
            read_interlock=lambda: (self.pending, self.unknown),
            begin=self.begin, confirmed=self.confirmed, unknown=self.flag_unknown)
        self.controller = self.runtime.controller

    def _cleanup(self):
        if hasattr(self, "legacy"):
            self.legacy.stop(timeout=.1)
        if hasattr(self, "lease") and self.lease:
            self.lease.close_after_shutdown()
        self.stack.close()

    @contextmanager
    def guard(self):
        self.assertFalse(self.held)
        self.held = True
        try:
            yield self.allowed
        finally:
            self.held = False

    def rows(self):
        return [dict(id=guid, name=guid, active=guid == self.active) for guid in (A, B)]

    def begin(self, target, expected):
        self.assertTrue(self.held)
        self.assertFalse(self.pending)
        self.pending = True
        self.calls.append(("begin", target, expected))

    def confirmed(self, target):
        self.assertTrue(self.held and self.pending)
        self.pending = False
        self.calls.append(("confirmed", target))

    def flag_unknown(self, target):
        self.assertTrue(self.held)
        self.unknown = True
        self.calls.append(("unknown", target))

    def legacy_write(self, plan):
        self.calls.append(("legacy", plan))
        self.active = plan

    def write_native(self, target, expected, *, before_submit=None):
        self.assertTrue(self.held and self.pending and self.legacy.handoff_quiescent())
        self.assertEqual(self.active, expected)
        if before_submit is not None:
            before_submit()
        self.calls.append(("native", target, expected))
        self.active = target

    def select(self):
        review = self.controller.review_selection().review
        return self.controller.select_staged(review, local_choice=LocalChoice.SWITCH_IDLE)

    def enable(self):
        self.assertEqual(self.select().status, "selected_disabled")
        review = self.controller.review_enable().review
        self.assertEqual(self.controller.enable_session(
            review, local_choice=EnableChoice.ENABLE_THIS_SESSION).status, "enabled_session")
        self.assertEqual(self.calls, [])

    def test_lease_contender_never_releases_owner_and_restart_has_no_authority(self):
        self.assertIsNone(ports.DesktopWriterLease.acquire())
        self.native.CloseHandle.assert_called_once_with(23)
        with self.assertRaises(RuntimeError):
            self.lease.bind()
        with self.lease.operation():
            self.assertIsNone(ports.DesktopWriterLease.acquire())
            with self.assertRaises(RuntimeError):
                self.lease.close_after_shutdown()
        self.lease.close_after_shutdown()
        replacement = ports.DesktopWriterLease.acquire()
        self.assertIsNotNone(replacement)
        try:
            self.assertEqual(self.controller.review_selection().reason, "guard_rejected")
            self.assertFalse(self.write.called)
        finally:
            replacement.close_after_shutdown()

    def test_select_enable_later_guarded_native_tick_and_fenced_legacy_restart(self):
        self.enable()
        self.legacy.start()
        self.legacy.tick()
        self.assertTrue(self.legacy.handoff_quiescent())
        self.assertEqual(self.controller.tick().status, "applied")
        self.assertEqual(self.calls, [("begin", B, A), ("native", B, A), ("confirmed", B)])
        self.assertEqual(self.read.call_count, 2)

    def test_saved_foreground_and_supply_trigger_and_recheck_instance_before_effect(self):
        from core.rules.rule_book import to_object
        from desktop.rules import rule_observations as observations

        value = to_object(self.book)
        value["rules"][0]["condition"] = {"app_match": "foreground", "power": "ac"}
        self.book = parse_book(value)
        native = Mock()
        native.current.return_value = (10, 11, 12)
        native.identify.return_value = (10, 11, 12, 101)
        self.runtime._rule_observer = observations.RuleConditionReader(lambda: native)
        supply = {"source": "battery", "battery_present": True}
        now = [0.0]
        self.runtime._clock = lambda: now[0]
        with (patch.object(ports.processes, "_snapshot", return_value={12: "game.exe", 22: "other.exe"}),
              patch.object(observations.system_power, "read", side_effect=lambda: dict(supply))):
            self.enable()
            self.assertEqual(self.controller.tick().status, "idle")  # foreground alone isn't enough
            supply["source"] = "ac"
            native.current.return_value = None
            self.assertEqual(self.controller.tick().status, "blocked")  # unknown focus isn't absence
            native.current.return_value = (10, 11, 12)
            self.assertEqual(self.controller.tick().status, "applied")
            self.assertEqual(self.active, B)
            self.assertEqual(self.calls, [("begin", B, A), ("native", B, A), ("confirmed", B)])
            native.current.return_value = (20, 21, 22)
            self.assertEqual(self.controller.tick().reason, "conditions_not_met")
            now[0] = 10.0

            def read_after_inventory():
                # The previously running app comes back to the foreground
                # during the submitter's active-plan read after publication,
                # not at the earlier pre-publication check.
                if self.pending:
                    native.current.return_value = (10, 11, 12)
                    native.identify.return_value = (10, 11, 12, 202)
                return self.active

            self.read.side_effect = read_after_inventory
            self.write.side_effect = activate_unprivileged
            with patch.object(ports.system, "powercfg") as command:
                self.assertEqual(self.controller.tick().reason, "write_outcome_unknown")
            command.assert_not_called()
            self.assertEqual(self.active, B)
            self.assertEqual(self.calls[-2:], [("begin", A, B), ("unknown", A)])
            self.assertEqual(self.write.call_count, 2)

    def test_bound_path_foreground_uses_that_process_and_final_held_path_proof(self):
        from core.rules.rule_book import to_object
        from desktop.rules import rule_observations as observations
        from desktop.rules import rule_path_observation as exact

        a, b = r"C:\Game\game.exe", r"C:\Other\game.exe"
        value = to_object(self.book)
        value["rules"][0]["matches"] = [{"kind": "path", "value": a.lower(),
                                         "binding": {"spelling": a, "fingerprint": "a"*64}}]
        value["rules"][0]["condition"] = {"app_match": "foreground", "power": "ac"}
        self.book = parse_book(value)
        native = Mock()
        native.current.return_value = (20, 21, 22)
        native.open.side_effect = lambda _rights, _inherit, pid: pid + 100
        native.pid.side_effect = lambda handle: handle - 100
        native.wait.return_value = 0x102
        native.close.return_value = True
        names = {12: "game.exe", 22: "game.exe"}
        identified = {12: a, 22: b}
        identities = {a: "a"*64, b: "b"*64}
        def times(handle, created, *_):
            created._obj.dwLowDateTime = handle
            return True
        native.times.side_effect = times
        native.identify.side_effect = lambda handle, hwnd, name: (*hwnd, handle)
        self.runtime._rule_observer = observations.RuleConditionReader(lambda: native)
        eligible = Mock()
        eligible.path.side_effect = lambda handle, caller, pid: identified[pid]
        def pinned(_kernel, path):
            captured = identities[path]
            return Mock(path=path, fingerprint=captured,
                        matches_process=lambda handle: identities[path] == captured
                          and identified[handle - 100] == path, close=lambda: True)
        now = [0.0]
        self.runtime._clock = lambda: now[0]
        active = {"source": "ac", "battery_present": True}
        self.write.side_effect = activate_unprivileged
        def write(_arg, target):
            self.active = target
        with (patch.object(exact.token, "_windows_apis", return_value=Mock()),
              patch.object(exact, "ordinary_caller", return_value="verified caller"),
              patch.object(exact, "_Eligibility", return_value=eligible),
              patch.object(exact, "PinnedLocalExecutable", side_effect=pinned),
              patch.object(ports.processes, "_snapshot", side_effect=lambda: dict(names)),
              patch.object(exact.system_power, "read", side_effect=lambda: dict(active)),
              patch.object(ports.system, "powercfg", side_effect=write) as cmd):
            self.enable()
            # The foreground B is not the matched background A, even
            # though both have the same executable basename.
            self.assertEqual(self.controller.tick().status, "idle")
            cmd.assert_not_called()
            native.current.return_value = (10, 11, 12)
            identified[22] = None
            self.assertEqual(self.controller.tick().reason, "snapshot_unavailable")
            cmd.assert_not_called()
            identified[22] = b
            self.assertEqual(self.controller.tick().status, "applied")
            cmd.assert_called_once_with("/setactive", B)
            native.current.return_value = (20, 21, 22)
            self.assertEqual(self.controller.tick().reason, "conditions_not_met")
            now[0] = 20.0
            def during_active_read():
                if self.pending:
                    identities[a] = "c"*64
                return self.active
            self.read.side_effect = during_active_read
            self.assertEqual(self.controller.tick().reason, "write_outcome_unknown")
            cmd.assert_called_once_with("/setactive", B)
            self.assertEqual(self.active, B)

    def test_bridge_uses_real_unprivileged_expected_active_path(self):
        from core.platform import system

        self.enable()
        self.write.side_effect = activate_unprivileged
        with patch.object(system, "powercfg", side_effect=lambda *_: setattr(self, "active", B)) as command:
            self.assertEqual(self.controller.tick().status, "applied")
            command.assert_called_once_with("/setactive", B)
        self.assertEqual(self.calls, [("begin", B, A), ("confirmed", B)])
        self.assertEqual(self.read.call_count, 3)

    def test_unconfirmed_write_or_readback_retains_journal_and_never_retries(self):
        self.enable()
        self.read.side_effect = [A, OSError("read-back")]
        result = self.controller.tick()
        self.assertEqual(result.reason, "write_readback_unconfirmed")
        self.assertTrue(self.pending and self.unknown)
        self.assertEqual(self.calls, [("begin", B, A), ("native", B, A), ("unknown", B)])
        self.assertEqual(self.controller.tick(), result)
        self.assertEqual(self.write.call_count, 1)

    def test_failed_journal_never_submits_native_command(self):
        self.enable()
        self.runtime._begin = Mock(side_effect=OSError("journal unavailable"))
        self.assertEqual(self.controller.tick().reason, "write_outcome_unknown")
        self.assertEqual(self.calls, [("unknown", B)])
        self.assertFalse(self.write.called)

    def test_missing_recovery_or_pending_blocks_before_legacy_fence(self):
        self.pending = True
        self.assertEqual(self.controller.review_selection().reason, "legacy_operation_pending")
        self.pending, self.unknown = False, True
        self.assertEqual(self.controller.review_selection().reason, "write_unconfirmed")
        self.assertFalse(self.legacy.handoff_quiescent())
        self.assertFalse(self.write.called)

    def test_engaged_legacy_is_not_fenced_and_intent_never_runs(self):
        self.legacy.tick()
        self.assertEqual(self.calls, [("legacy", B)])
        self.assertEqual(self.controller.review_selection().reason, "legacy_round_engaged")
        self.assertEqual(self.active, B)
        self.assertFalse(self.legacy.handoff_quiescent())
        self.assertFalse(self.write.called)

    def test_config_away_and_back_invalidates_selection_even_when_idle(self):
        review = self.controller.review_selection().review
        self.legacy.configure(dict(self.config, Enabled=False))
        self.legacy.configure(self.config)
        self.assertEqual(self.controller.select_staged(
            review, local_choice=LocalChoice.SWITCH_IDLE).reason, "selection_review_stale")
        self.assertFalse(self.legacy.handoff_quiescent())

    def test_missing_process_snapshot_is_not_confirmed_absence(self):
        self.enable()
        self.scan.side_effect = OSError("Toolhelp unavailable")
        self.controller.tick()
        self.assertEqual(self.calls, [])

    def test_denied_guard_or_unavailable_inventory_never_moves_plan(self):
        self.allowed = False
        self.assertEqual(self.controller.review_selection().reason, "guard_rejected")
        self.allowed = True
        self.list.side_effect = lambda: self.rows() * 2
        self.assertEqual(self.controller.review_selection().reason, "guard_or_port_failed")
        self.assertFalse(self.write.called)

    def test_timeout_cannot_start_second_writer(self):
        worker = Mock()
        worker.is_alive.return_value = True
        self.legacy._thread = worker
        self.assertEqual(self.select().status, "frozen")
        self.assertTrue(self.legacy._stop.is_set())
        self.assertFalse(self.legacy.handoff_quiescent())
        self.legacy.start()
        self.assertIs(self.legacy._thread, worker)
        self.assertFalse(self.write.called)


if __name__ == "__main__":
    unittest.main()
