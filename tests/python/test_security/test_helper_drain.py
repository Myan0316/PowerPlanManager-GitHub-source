"""Helper exit proof, not actual Windows writes or elevation."""
from contextlib import ExitStack
import ctypes
import os
import sys
import threading
import types
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

import support
from core.platform import elevation
from core.power import power_plans


class HelperDrainTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(elevation, "_DEFERRED_HELPERS", {}))
        self.stack.enter_context(patch.object(elevation, "_helper_handle_unavailable", False))
        self.local = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": self.local}))
        self.stack.enter_context(patch.object(elevation, "is_process_elevated", return_value=False))

    def client(self, process=None):
        result = elevation.ElevationClient(elevation.SessionConfig(operation="activate", plan_id=support.PLAN_A))
        result._process = process
        return result

    def test_neither_wait_success_retains_exact_handle_until_signalled(self):
        process = Mock()
        process.wait.side_effect = [False, False, False, True]
        client = self.client(process)
        self.assertFalse(client.close())
        self.assertIsNone(client._process)
        process.close.assert_not_called()
        self.assertFalse(elevation.helper_drain_confirmed())
        self.assertTrue(elevation.helper_drain_confirmed())
        process.terminate.assert_called_once_with()
        process.close.assert_called_once_with()
        self.assertEqual([args.args for args in process.wait.call_args_list], [(2000,), (1000,), (0,), (0,)])
        self.assertTrue(elevation.helper_drain_confirmed())
        self.assertTrue(client.close())  # Exact ownership token observed the reap.

    def test_native_wait_failure_or_ambiguous_values_never_count_as_proof(self):
        for error in (OSError("no wait access"), None, 1):
            with self.subTest(error=error):
                process = Mock()
                process.wait.side_effect = [error, error, error, True]
                process.terminate.side_effect = OSError("termination not proved")
                self.assertFalse(self.client(process).close())
                self.assertFalse(elevation.helper_drain_confirmed())
                process.close.assert_not_called()
                self.assertTrue(elevation.helper_drain_confirmed())

    def test_proved_ordinary_and_terminated_paths_close_once(self):
        for waits, terminate in (([True], 0), ([False, True], 1)):
            with self.subTest(waits=waits):
                helper = Mock()
                helper.wait.side_effect = waits
                client = self.client(helper)
                self.assertTrue(client.close())
                self.assertTrue(client.close())
                self.assertTrue(elevation.helper_drain_confirmed())
                helper.close.assert_called_once_with()
                self.assertEqual(helper.terminate.call_count, terminate)

    def test_connect_failure_uses_same_tracked_exit_proof_and_blocks_new_helper(self):
        for error in (elevation.ElevationConnectTimeout("connect"), elevation.ElevationProtocolError("pipe")):
            with self.subTest(error=error):
                process = Mock(pid=12)
                process.wait.side_effect = [False, False, False, True]
                with patch.object(elevation, "launch_helper", return_value=process) as launch, \
                        patch.object(elevation, "connect_pipe", side_effect=error):
                    with self.assertRaises(type(error)):
                        self.client().start()
                    with self.assertRaisesRegex(elevation.ElevationStartFailed, "尚未确认退出"):
                        self.client().start()
                    launch.assert_called_once()
                self.assertTrue(elevation.helper_drain_confirmed())
                process.close.assert_called_once()

    def test_ordinary_cancel_creates_neither_retained_child_nor_blocker(self):
        with patch.object(elevation, "launch_helper", side_effect=elevation.ElevationCancelled("cancelled")):
            with self.assertRaises(elevation.ElevationCancelled):
                self.client().start()
        self.assertTrue(elevation.helper_drain_confirmed())

    def test_no_valid_process_id_does_not_discard_owned_handle(self):
        handle = 1234

        def launches(pointer):
            ctypes.cast(pointer, ctypes.POINTER(elevation.SHELLEXECUTEINFOW)).contents.hProcess = handle
            return True

        with patch.object(elevation, "current_identity", return_value={"created": 1}), \
                patch.object(elevation.ctypes, "set_last_error", create=True), \
                patch.object(elevation._shell32, "ShellExecuteExW", side_effect=launches), \
                patch.object(elevation._kernel32, "GetProcessId", return_value=0), \
                patch.object(elevation.HelperProcess, "terminate"), \
                patch.object(elevation._kernel32, "WaitForSingleObject", side_effect=[258, 258, 0]) as wait, \
                patch.object(elevation._kernel32, "CloseHandle", return_value=True) as close:
            with self.assertRaisesRegex(elevation.ElevationStartFailed, "进程标识"):
                self.client().start()
            close.assert_not_called()
            self.assertTrue(elevation.helper_drain_confirmed())
            close.assert_called_once_with(handle)
        self.assertEqual([args.args[0] for args in wait.call_args_list], [handle] * 3)

    def test_success_without_process_handle_is_not_cancellation_or_drained(self):
        with patch.object(elevation, "current_identity", return_value={"created": 1}), \
                patch.object(elevation.ctypes, "set_last_error", create=True), \
                patch.object(elevation.ctypes, "get_last_error", return_value=elevation.ERROR_CANCELLED, create=True) as stale_error, \
                patch.object(elevation._shell32, "ShellExecuteExW", return_value=True):
            with self.assertRaisesRegex(elevation.ElevationStartFailed, "有效句柄"):
                self.client().start()
        self.assertFalse(elevation.helper_drain_confirmed())
        stale_error.assert_not_called()

    def test_close_handle_failure_retries_the_same_signalled_handle(self):
        helper = elevation.HelperProcess(1234, 99)
        with patch.object(elevation._kernel32, "WaitForSingleObject", return_value=0), \
                patch.object(elevation._kernel32, "CloseHandle", side_effect=[False, True]) as close:
            self.assertFalse(self.client(helper).close())
            self.assertEqual(helper.handle, 1234)
            self.assertTrue(elevation.helper_drain_confirmed())
            self.assertIsNone(helper.handle)
        self.assertEqual([call.args for call in close.call_args_list], [(1234,), (1234,)])

    def test_parameter_grant_revocation_tracks_real_close_and_reaps_later(self):
        from desktop.power.authorization import ParameterGrant

        grant = ParameterGrant()
        process = Mock()
        process.wait.side_effect = [False, False, False, True]
        grant._client = self.client(process)
        grant.expires = 10**15
        grant.close()
        self.assertFalse(grant.active)
        self.assertIsNone(grant._client)
        self.assertFalse(elevation.helper_drain_confirmed())
        self.assertTrue(elevation.helper_drain_confirmed())

    def test_desktop_entry_proves_or_retains_lease_with_existing_real_client_close(self):
        from desktop.rules import rule_runtime_ports
        from desktop.app import window

        for waits, released in (([True], True), ([False, False, False], False)):
            with self.subTest(waits=waits):
                owned = Mock()
                process = Mock()
                process.wait.side_effect = waits
                client = self.client(process)
                with patch.object(rule_runtime_ports.DesktopWriterLease, "acquire", return_value=owned), \
                        patch.object(window, "create_main_window", return_value=MagicMock()), \
                        patch.object(window.webview, "start", side_effect=lambda **_: client.close(), create=True):
                    if released:
                        window.run()
                        owned.close_after_shutdown.assert_called_once()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "授权进程尚未确认停止"):
                            window.run()
                        owned.close_after_shutdown.assert_not_called()
                        process.close.assert_not_called()

    def test_refresh_cannot_clear_live_helper_gate_and_no_windows_write_occurs(self):
        from desktop.app.api import PlanApi

        process = Mock()
        process.wait.return_value = False
        self.assertFalse(self.client(process).close())
        api = PlanApi()
        api._mark_unknown({"kind": "active"})
        plans = [{"id": support.PLAN_A, "name": "Balanced", "active": True}]
        with patch.object(power_plans, "list_plans", return_value=plans), \
                patch.object(power_plans, "get_active_plan_id", return_value=support.PLAN_A), \
                patch.object(power_plans, "activate") as activate:
            result = api.plan_overview()
            self.assertEqual(result["status"], "partial")
            self.assertIn("授权进程", result["message"])
            self.assertTrue(api.home_status()["unknown"])
            with self.assertRaisesRegex(RuntimeError, "授权进程"):
                api.activate(support.PLAN_A)
            with api._background_guard() as allowed:
                self.assertFalse(allowed)
            activate.assert_not_called()
            process.wait.return_value = True
            self.assertEqual(api.plan_overview()["status"], "ready")
            self.assertFalse(api.home_status()["unknown"])

    def test_async_revocation_registers_before_pipe_close_and_wait(self):
        from desktop.app.api import PlanApi
        from desktop.power.authorization import ParameterGrant

        in_pipe, release_pipe = threading.Event(), threading.Event()
        in_wait, release_wait = threading.Event(), threading.Event()
        grant = ParameterGrant()
        process = Mock()
        client = self.client(process)
        client._pipe = 17
        grant._client = client
        grant.expires = 10**15

        def closing_pipe(handle):
            self.assertEqual(handle, 17)
            in_pipe.set()
            self.assertTrue(release_pipe.wait(2))

        def initial_wait(timeout):
            self.assertEqual(timeout, 2000)
            in_wait.set()
            self.assertTrue(release_wait.wait(2))
            return True

        api = PlanApi()
        api._mark_unknown({"kind": "active"})
        plans = [{"id": support.PLAN_A, "name": "Balanced", "active": True}]
        process.wait.side_effect = initial_wait
        with patch.object(elevation, "_close", side_effect=closing_pipe), \
                patch.object(power_plans, "list_plans", return_value=plans), \
                patch.object(power_plans, "get_active_plan_id", return_value=support.PLAN_A):
            grant.revoke()
            self.assertFalse(grant.active)
            # The polling thread must neither call wait(0) on this owned
            # closing record nor admit a refresh/foreground write.
            try:
                self.assertTrue(in_pipe.wait(2))
                self.assertEqual(elevation.helper_drain_status(), "pending")
                process.wait.assert_not_called()
                self.assertEqual(api.plan_overview()["status"], "partial")
                release_pipe.set()
                self.assertTrue(in_wait.wait(2))
                self.assertEqual(elevation.helper_drain_status(), "pending")
                process.wait.assert_called_once_with(2000)
                with self.assertRaisesRegex(RuntimeError, "授权进程"):
                    api.activate(support.PLAN_A)
                process.close.assert_not_called()
            finally:
                release_pipe.set()
                release_wait.set()
                grant.close()  # Wait for async grant lock; it cannot recreate a client.
            self.assertTrue(elevation.helper_drain_confirmed())
            self.assertTrue(client.close())
            self.assertEqual(api.plan_overview()["status"], "ready")
        process.close.assert_called_once_with()

    def test_real_plan_api_and_tray_keep_window_until_existing_helper_signals(self):
        from desktop.app.api import PlanApi
        from desktop.app.tray import Tray

        forms = types.ModuleType("System.Windows.Forms")
        forms.CloseReason = SimpleNamespace(UserClosing="user")
        api = PlanApi()
        api._mark_unknown({"kind": "active"})
        tray = Tray(None, api)
        api._tray = tray
        tray.attached = True
        tray._confirm_drafts = Mock(return_value=True)
        tray._confirm_exit = Mock(return_value="keep")
        tray._show = Mock()
        tray._send = Mock()
        process = Mock()
        process.wait.return_value = False
        self.assertFalse(self.client(process).close())
        with patch.dict(sys.modules, {"System.Windows.Forms": forms}):
            first = SimpleNamespace(Cancel=False, CloseReason="user")
            tray._closing(None, first)
            self.assertTrue(first.Cancel)
            self.assertFalse(api._closing)
            tray._confirm_drafts.assert_not_called()
            tray._confirm_exit.assert_not_called()
            tray._show.assert_called_once()
            self.assertIn("稍后再次关闭", tray._send.call_args.args[0]["message"])
            process.close.assert_not_called()

            process.wait.return_value = True
            retry = SimpleNamespace(Cancel=False, CloseReason="user")
            tray._closing(None, retry)
            self.assertFalse(retry.Cancel)
            self.assertTrue(api._closing)
            self.assertTrue(api._shutdown())
        tray._confirm_exit.assert_called_once_with(True)
        self.assertEqual([call.args for call in process.wait.call_args_list if call.args == (0,)], [(0,), (0,)])
        process.close.assert_called_once_with()

    def test_plan_api_rechecks_close_after_exit_choice_or_restore(self):
        from desktop.app.api import HelperCloseBlocked, PlanApi

        api = PlanApi()
        api._mark_unknown({"kind": "active"})
        process = Mock()
        process.wait.return_value = False

        def finish_close_choice(unknown):
            self.assertTrue(unknown)
            self.assertFalse(self.client(process).close())
            return "keep"

        with self.assertRaisesRegex(HelperCloseBlocked, "稍后再次关闭"):
            api._begin_close(finish_close_choice)
        self.assertFalse(api._closing)
        # The fallback closing hook (no live tray attached) must refuse too.
        self.assertFalse(api._can_close())
        process.wait.return_value = True
        self.assertTrue(api._begin_close(lambda _: "keep"))
        self.assertTrue(api._shutdown())
