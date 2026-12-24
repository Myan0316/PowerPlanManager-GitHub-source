import ctypes
from ctypes import wintypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import processes
from core.scheduling import process_default_cpu_sets, process_hard_affinity
from desktop.scheduling.app_priority_inspector import PriorityInspector, _Windows


class AppPriorityTests(unittest.TestCase):
    def setUp(self):
        self.win = Mock()
        self.win.open.side_effect = lambda access, inherit, pid: pid * 10
        self.win.identity.side_effect = lambda handle, row: (row[2], 100)
        self.win.priority.return_value = 0x4000
        self.scan = Mock(return_value=[(10, 11, 1, "same.exe", "First"), (20, 21, 2, "same.exe", "Second")])
        self.clock = Mock(return_value=20)
        self.timers = []

        def make_timer(delay, callback, args):
            timer = Mock()
            timer.fire = lambda: callback(*args)
            self.timers.append(timer)
            self.assertEqual(delay, 60)
            return timer

        self.make_timer = Mock(side_effect=make_timer)
        self.port = PriorityInspector(native=lambda: self.win, enumerate_windows=self.scan, clock=self.clock,
                                      make_timer=self.make_timer)

    def refresh(self, **kwargs):
        return self.port.refresh(self.port.prepare()["ticket"], **kwargs)

    def test_visible_same_name_instances_keep_separate_read_only_handles(self):
        result = self.refresh()
        self.scan.assert_called_once_with(limit=32, strict=True)
        self.assertEqual([call.args for call in self.win.open.call_args_list],
                         [(0x101000, False, 1), (0x101000, False, 2)])
        self.assertEqual([row["title"] for row in result["choices"]], ["First", "Second"])
        self.assertEqual(set(result["choices"][0]), {"index", "name", "title", "readable"})
        self.win.priority.assert_not_called()
        self.assertEqual(self.port.observe(result["view"], 1), {"status": "available", "priority": "below_normal"})
        self.win.priority.assert_called_once_with(20)
        self.port.close(result["view"])
        self.assertEqual([call.args[0] for call in self.win.close.call_args_list], [10, 20])

    def test_changed_or_exited_identity_before_or_after_read_is_never_reported(self):
        for identities, calls in (([(1, 101)], 0), ([(1, 100), None], 1)):
            self.setUp()
            view = self.refresh()["view"]
            self.win.identity.side_effect = identities
            self.assertEqual(self.port.observe(view, 0), {"status": "unavailable"})
            self.assertEqual(self.win.priority.call_count, calls)
            self.assertEqual(self.port.observe(view, 0), {"status": "unavailable"})
            self.win.close.assert_called_once_with(10)
            self.assertEqual(self.win.open.call_count, 2)

    def test_default_read_uses_exact_existing_handle_and_unknown_does_not_retire_it(self):
        scope = object()
        view = self.refresh(scope=scope)["view"]
        selected = {"status": "available", "selection": "selected",
                    "coordinates": [{"group_id": 1, "processor_number": 3}]}
        with patch.object(process_default_cpu_sets, "observe_defaults",
                          side_effect=[{"status": "unavailable"}, selected]) as read:
            for expected in ({"status": "unavailable"}, selected):
                self.assertEqual(self.port.observe_cpu_sets(view, 1, scope=scope), expected)
            self.assertEqual([call.args for call in read.call_args_list], [(20,), (20,)])
        self.assertEqual(self.port.observe(view, 1)["status"], "available")
        self.assertEqual(self.win.open.call_count, 2)
        self.win.close.assert_not_called()

    def test_hard_mask_read_uses_only_selected_retained_handle_and_rechecks_identity(self):
        scope, allowed = object(), Mock(return_value=True)
        view = self.refresh(scope=scope)["view"]
        unavailable = {"status": "unavailable", "reason": "multiple_groups"}
        available = {"status": "available", "scope": "single_group_process_mask", "group_id": 0,
                     "active_logical_processor_count": 2, "allowed_logical_processors": [1]}
        with patch.object(process_hard_affinity, "observe_hard_affinity", return_value=unavailable) as read:
            for token, index, epoch in ((view, True, scope), (view, {"pid": 2}, scope),
                                        ("old", 0, scope), (view, 0, object())):
                self.assertEqual(self.port.observe_hard_affinity(token, index, scope=epoch, allowed=allowed),
                                 {"status": "unavailable"})
            read.assert_not_called()
            self.assertEqual(self.port.observe_hard_affinity(view, 1, scope=scope, allowed=allowed), unavailable)
            read.assert_called_once_with(20)
            self.assertEqual(self.port.observe(view, 1, scope=scope)["priority"], "below_normal")
            read.return_value = available
            self.assertEqual(self.port.observe_hard_affinity(view, 1, scope=scope), available)
            allowed.side_effect = [True, False]
            self.assertEqual(self.port.observe_hard_affinity(view, 1, scope=scope, allowed=allowed),
                             {"status": "unavailable"})
            self.win.identity.side_effect = [(2, 100), (2, 102)]
            self.assertEqual(self.port.observe_hard_affinity(view, 1, scope=scope), {"status": "unavailable"})
            self.assertEqual(self.port.observe_hard_affinity(view, 1, scope=scope), {"status": "unavailable"})
            self.assertEqual([call.args for call in read.call_args_list], [(20,)] * 4)
        self.win.close.assert_called_once_with(20)
        self.assertEqual(self.scan.call_count, 1)
        self.assertEqual(self.win.open.call_count, 2)

    def test_default_read_refuses_stale_scope_hidden_or_new_window_identity(self):
        scope = object()
        view = self.refresh(scope=scope)["view"]
        selected = {"status": "available", "selection": "unselected", "coordinates": []}
        with patch.object(process_default_cpu_sets, "observe_defaults", return_value=selected) as read:
            for option in ({"scope": object()}, {"scope": scope, "allowed": lambda: False}):
                self.assertEqual(self.port.observe_cpu_sets(view, 0, **option), {"status": "unavailable"})
            read.assert_not_called()
            allowed = Mock(side_effect=[True, False])
            self.assertEqual(self.port.observe_cpu_sets(view, 0, scope=scope, allowed=allowed),
                             {"status": "unavailable"})
            self.win.identity.side_effect = [(1, 100), (1, 101)]
            self.assertEqual(self.port.observe_cpu_sets(view, 0, scope=scope), {"status": "unavailable"})
            self.assertEqual(read.call_count, 2)
        self.assertEqual(self.win.open.call_count, 2)
        self.win.close.assert_called_once_with(10)

    def test_read_finishing_after_deadline_releases_entire_view(self):
        view = self.refresh()["view"]

        def elapsed(_):
            self.clock.return_value = 80
            return {"status": "available", "selection": "unselected", "coordinates": []}

        with patch.object(process_default_cpu_sets, "observe_defaults", side_effect=elapsed) as read:
            self.assertEqual(self.port.observe_cpu_sets(view, 0), {"status": "unavailable"})
            self.assertEqual(self.port.observe_cpu_sets(view, 0), {"status": "unavailable"})
            read.assert_called_once_with(10)
        self.assertEqual([call.args for call in self.win.close.call_args_list], [(10,), (20,)])

    def test_old_view_and_expired_handles_cannot_be_used(self):
        older = self.refresh()["view"]
        newer = self.refresh()["view"]
        self.port.close(older)
        for view, index in ((older, 0), (newer, 42), (newer, True), (newer, {"pid": 42})):
            self.assertEqual(self.port.observe(view, index), {"status": "unavailable"})
        self.clock.return_value = 81
        self.assertEqual(self.port.observe(newer, 0), {"status": "unavailable"})
        self.win.priority.assert_not_called()
        self.assertEqual(self.win.close.call_count, 4)

    def test_no_access_and_unsupported_priority_codes_are_unknown(self):
        self.win.open.side_effect = [None, 20]
        result = self.refresh()
        self.assertFalse(result["choices"][0]["readable"])
        self.win.priority.return_value = 0xDEADBEEF
        for index in (0, 1):
            self.assertEqual(self.port.observe(result["view"], index), {"status": "unavailable"})
        self.win.priority.assert_called_once_with(20)
        self.win.close.assert_called_once_with(20)

    def test_defensively_bounds_opened_handles_even_if_enumerator_overproduces(self):
        self.scan.return_value = [(100 + i, 200 + i, 1 + i, "same.exe", str(i)) for i in range(40)]
        result = self.refresh()
        self.assertEqual((len(result["choices"]), self.win.open.call_count), (32, 32))
        self.port.close(result["view"])
        self.assertEqual(self.win.close.call_count, 32)

    def test_timer_releases_without_observe_and_stale_callback_cannot_release_newer_view(self):
        old = self.refresh()["view"]
        newer = self.refresh()["view"]
        self.timers[0].cancel.assert_called_once_with()
        self.timers[1].start.assert_called_once_with()
        self.timers[0].fire()
        self.port.close(old)
        self.assertEqual(self.win.close.call_count, 2)
        self.clock.return_value = 80
        self.timers[1].fire()
        self.assertEqual(self.win.close.call_count, 4)
        self.win.priority.assert_not_called()
        self.assertEqual(self.port.observe(newer, 0), {"status": "unavailable"})
        self.port.close()  # shutdown must be idempotent
        self.assertEqual(self.win.close.call_count, 4)

    def test_timer_creation_start_loss_and_lifecycle_race_refuse_and_close(self):
        for failure in ("factory", "start", "hidden"):
            with self.subTest(failure=failure):
                self.setUp()
                allow = Mock(side_effect=[True, failure != "hidden"])
                if failure == "factory":
                    self.make_timer.side_effect = OSError("no timer")
                elif failure == "start":
                    self.make_timer.side_effect = None
                    self.make_timer.return_value.start.side_effect = RuntimeError("no thread")
                self.assertEqual(self.refresh(allowed=allow), {"status": "unavailable"})
                self.assertEqual(self.win.close.call_count, 2)
                self.port.close()
                self.assertEqual(self.win.close.call_count, 2)

    def test_native_admission_rejects_delayed_replay_without_replacing_newer_view(self):
        old = self.port.prepare()["ticket"]
        new = self.port.prepare()["ticket"]
        self.win.open.assert_not_called()
        newer = self.port.refresh(new)["view"]
        late_prepare = self.port.prepare()["ticket"]
        self.assertEqual(self.port.refresh(old), {"status": "unavailable"})
        self.assertEqual(self.port.refresh(new), {"status": "unavailable"})
        self.port.cancel(late_prepare)
        self.port.close("stale-view")
        self.assertEqual(self.port.observe(newer, 0)["status"], "available")
        self.assertEqual(self.win.open.call_count, 2)
        self.win.close.assert_not_called()

    def test_ticket_expiry_bound_cancel_and_native_invalidation_open_nothing(self):
        self.assertEqual(self.port.prepare(allowed=lambda: False), {"status": "unavailable"})
        tickets = [self.port.prepare()["ticket"] for _ in range(16)]
        self.assertEqual(self.port.prepare(), {"status": "unavailable"})
        self.port.cancel(tickets[0])
        self.assertEqual(self.port.refresh(tickets[0]), {"status": "unavailable"})
        self.clock.return_value = 35
        self.assertEqual(self.port.refresh(tickets[1]), {"status": "unavailable"})
        ready = self.port.prepare()["ticket"]
        self.port.close()  # native hide, exit or leaving professional mode
        self.assertEqual(self.port.refresh(ready), {"status": "unavailable"})
        self.win.open.assert_not_called()

    def test_close_failure_keeps_releasing_other_handles_and_blocks_new_acquisition(self):
        for error in (0, OSError("private native failure")):
            with self.subTest(error=error):
                self.setUp()
                result = self.refresh()
                contender = self.port.prepare()["ticket"]
                self.win.close.side_effect = [error, 1]
                self.assertEqual(self.port.refresh(contender), {"status": "unavailable", "reason": "cleanup_unconfirmed"})
                self.assertEqual([call.args[0] for call in self.win.close.call_args_list], [10, 20])
                self.assertEqual(self.win.open.call_count, 2)
                self.assertEqual(self.port.prepare()["reason"], "cleanup_unconfirmed")
                self.assertEqual(self.port.observe(result["view"], 0)["reason"], "cleanup_unconfirmed")
                self.assertEqual(self.port.close()["reason"], "cleanup_unconfirmed")
                self.assertEqual(self.win.close.call_count, 2)

    def test_strict_enum_failure_is_not_a_successful_empty_list(self):
        api = {"user32": Mock(), "dwmapi": None, "get_long": Mock(return_value=0), "enum_proc": lambda fn: fn}
        user = api["user32"]
        user.EnumWindows.return_value = 0
        with patch.object(processes, "_load", return_value=api), patch.object(processes, "_snapshot", return_value={}):
            with self.assertRaises(OSError):
                processes._desktop_windows(strict=True, limit=32)
            self.assertEqual(processes.desktop_apps(), [])  # unchanged legacy behavior
            user.EnumWindows.return_value = 1
            self.assertEqual(processes._desktop_windows(strict=True, limit=32), [])

    def test_intentional_native_stop_at_limit_is_not_a_failure(self):
        user = Mock()
        user.GetWindow.return_value = 0
        user.GetWindowTextLengthW.return_value = 4
        user.GetWindowTextW.side_effect = lambda _, buffer, ___: setattr(buffer, "value", "view")

        def owner(_, output):
            ctypes.cast(output, ctypes.POINTER(wintypes.DWORD)).contents.value = 123
            return 456

        user.GetWindowThreadProcessId.side_effect = owner
        user.EnumWindows.side_effect = lambda callback, _: callback(7, 0)
        api = {"user32": user, "dwmapi": None, "get_long": lambda *_: 0, "enum_proc": lambda fn: fn}
        with patch.object(processes, "_load", return_value=api), patch.object(processes, "_snapshot", return_value={123: "app.exe"}):
            self.assertEqual(processes._desktop_windows(strict=True, limit=1), [(7, 456, 123, "app.exe", "view")])

    def test_native_bindings_are_limited_to_queries(self):
        names = []

        class Dll:
            def __getattr__(self, name):
                names.append(name)
                return Mock()

        with patch.object(ctypes, "WinDLL", return_value=Dll(), create=True) as library:
            _Windows()
        self.assertEqual(set(names), {"OpenProcess", "CloseHandle", "WaitForSingleObject", "GetProcessId",
                                      "GetProcessTimes", "QueryFullProcessImageNameW", "GetPriorityClass",
                                      "GetWindowThreadProcessId", "IsWindowVisible"})
        self.assertEqual(library.call_count, 2)
