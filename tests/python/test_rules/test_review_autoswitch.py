"""Write-result and shutdown regressions; no real power-plan writes."""

import copy
import sys
import threading
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import support
from core.common import app_settings
from core.monitoring import hardware
from core.power import power_plans
from core.platform import system
from desktop.app.api import PlanApi
from desktop.rules.autoswitch import (
    AutoSwitcher, AutoSwitchDenied, AutoSwitchUnconfirmed, activate_unprivileged,
)
from desktop.app.tray import Tray

A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"
VERIFIED_PLANS = [{"id": A, "active": True}, {"id": B, "active": False}]


class UnprivilegedResultTests(unittest.TestCase):
    def setUp(self):
        self.inventory = self.enterContext(
            patch.object(power_plans, "list_plans", return_value=VERIFIED_PLANS))

    def test_success_reads_back_without_elevation(self):
        with patch.object(system, "powercfg") as command, \
                patch.object(power_plans, "get_active_plan_id", return_value=B), \
                patch("core.platform.privileged.open_session") as elevate:
            activate_unprivileged(B)
        command.assert_called_once_with("/setactive", B)
        elevate.assert_not_called()

    def test_post_write_failure_and_mismatch_are_unknown(self):
        for result in (ValueError("cannot read active GUID"), A):
            with self.subTest(result=result), patch.object(system, "powercfg"), \
                    patch.object(power_plans, "get_active_plan_id") as read:
                if isinstance(result, Exception):
                    read.side_effect = result
                else:
                    read.return_value = result
                with self.assertRaises(AutoSwitchUnconfirmed) as caught:
                    activate_unprivileged(B)
                self.assertTrue(caught.exception.unconfirmed)

    def test_timeout_is_unknown_even_if_access_flag_is_also_present(self):
        error = system.PowerCfgError("timeout", unconfirmed=True, access_denied=True)
        with patch.object(system, "powercfg", side_effect=error), \
                patch.object(power_plans, "get_active_plan_id") as read:
            with self.assertRaises(AutoSwitchUnconfirmed):
                activate_unprivileged(B)
        read.assert_not_called()

    def test_clear_permission_denials_are_not_unknown_and_never_elevate(self):
        for flags in ({"access_denied": True}, {"policy_denied": True}):
            with self.subTest(flags=flags), patch.object(
                    system, "powercfg", side_effect=system.PowerCfgError("denied", **flags)), \
                    patch("core.platform.privileged.open_session") as elevate:
                with self.assertRaises(AutoSwitchDenied) as caught:
                    activate_unprivileged(B)
                self.assertFalse(caught.exception.unconfirmed)
                elevate.assert_not_called()

    def test_incomplete_or_stale_preflight_blocks_setactive(self):
        with patch.object(system, "powercfg") as command:
            with self.assertRaisesRegex(AutoSwitchDenied, "当前启用的计划已改变"):
                activate_unprivileged(B, expected_active=C)
            with self.assertRaisesRegex(AutoSwitchDenied, "目标计划已不存在"):
                activate_unprivileged(C, expected_active=A)
            self.inventory.side_effect = power_plans.PlanListError([B + "：名称无效"],
                                                                  VERIFIED_PLANS[:1])
            with self.assertRaisesRegex(power_plans.PlanListError, B):
                activate_unprivileged(B, expected_active=A)
            command.assert_not_called()


class DesktopLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(hardware, "Monitor"))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.api = PlanApi()
        self.switch = self.api._switcher
        self.switch._list_processes = lambda: {"game.exe"}
        self.switch.configure({"Enabled": True, "Processes": ["game.exe"], "TargetPlan": B})
        self.tray = Tray(None, self.api)
        self.tray.form = Mock()
        self.tray._send = Mock()
        self.enterContext(patch.object(self.tray, "_confirm_drafts", return_value=True))
        forms = types.ModuleType("System.Windows.Forms")
        forms.CloseReason = SimpleNamespace(UserClosing="user")
        self.enterContext(patch.dict(sys.modules, {"System.Windows.Forms": forms}))

    def arguments(self, cancel=False):
        return SimpleNamespace(Cancel=cancel, CloseReason="user")

    def test_idle_process_scan_leaves_foreground_diagnostics_available(self):
        entered, proceed = threading.Event(), threading.Event()

        def scan():
            entered.set()
            proceed.wait(3)
            return set()

        self.switch._list_processes = scan
        worker = threading.Thread(target=self.switch.tick)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            with patch("desktop.app.api.execute", return_value={"value": {}}) as run:
                self.api.operation("diagnostics", {})
                run.assert_called_once_with("diagnostics")
        finally:
            proceed.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_stale_process_scan_cannot_activate_after_user_intervention(self):
        for operation in ("manual", "reconfigure", "unknown", "close", "stop"):
            with self.subTest(operation=operation):
                api = PlanApi()
                switch = api._switcher
                config = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": B}
                switch.configure(config)
                switch._get_active = Mock(return_value=A)
                switch._set_active = Mock()
                closed = []

                def scan():
                    if operation == "manual":
                        switch.note_manual_switch(C)
                    elif operation == "reconfigure":
                        switch.configure({**config, "TargetPlan": C})
                    elif operation == "unknown":
                        api._mark_unknown({"kind": "active"})
                    elif operation == "close":
                        closed.append(api._begin_close())
                    else:
                        switch.stop()
                    return {"game.exe"}

                switch._list_processes = scan
                switch.tick()
                if operation == "close":
                    self.assertEqual(closed, [True])
                switch._get_active.assert_not_called()
                switch._set_active.assert_not_called()

    def test_unknown_background_result_blocks_frontend_until_reconciled(self):
        self.switch._get_active = lambda: power_plans.get_active_plan_id()
        with patch.object(power_plans, "list_plans", return_value=VERIFIED_PLANS), \
                patch.object(system, "powercfg"), patch.object(
                power_plans, "get_active_plan_id", side_effect=[A, ValueError("unreadable")]):
            self.switch.tick()
        self.assertTrue(self.switch.status()["paused"])
        self.assertTrue(self.api._unknown_state)
        with patch.object(power_plans, "activate") as activate:
            with self.assertRaises(RuntimeError):
                self.api.activate(C)
        activate.assert_not_called()

    def test_explicit_background_denial_does_not_freeze_frontend(self):
        self.switch._get_active = lambda: A
        with patch.object(power_plans, "list_plans", return_value=VERIFIED_PLANS), \
                patch.object(system, "powercfg", side_effect=system.PowerCfgError(
                    "denied", access_denied=True)):
            self.switch.tick()
        self.assertTrue(self.switch.status()["paused"])
        self.assertFalse(self.api._unknown_state)
        with patch.object(power_plans, "activate", return_value=[]) as activate:
            self.api.activate(C)
        activate.assert_called_once_with(C)

    def test_final_close_rechecks_work_started_during_draft_confirmation(self):
        entered, proceed = threading.Event(), threading.Event()
        writes = []
        def read():
            entered.set()
            if not proceed.wait(3):
                raise RuntimeError("test barrier timeout")
            return A
        self.switch._get_active = read
        self.switch._set_active = lambda plan: writes.append((plan, self.api._closing))
        self.assertTrue(self.api._can_close())
        worker = threading.Thread(target=self.switch.tick)

        def confirm_drafts():
            worker.start()
            return entered.wait(3)

        try:
            args = self.arguments()
            with patch.object(self.tray, "_confirm_drafts", side_effect=confirm_drafts) as prompt:
                self.tray._closing(None, args)
            prompt.assert_called_once_with()
            self.assertTrue(entered.is_set(), "guarded operation did not enter during the prompt")
            self.assertTrue(args.Cancel)
            self.assertFalse(self.api._closing)
            self.tray._send.assert_called_once()
        finally:
            proceed.set()
            if worker.ident is not None:
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual([(B, False)], writes)
        args = self.arguments()
        with patch.object(self.tray, "_confirm_exit", return_value="keep") as prompt:
            self.tray._closing(None, args)
            prompt.assert_called_once_with(False)
        self.assertFalse(args.Cancel)
        self.assertTrue(self.api._closing)
        self.switch.tick()
        self.assertEqual([(B, False)], writes)

    def test_cancelled_draft_prompt_does_not_mark_closing(self):
        self.api._draft_summary = ["unsaved draft"]
        args = self.arguments()
        with patch.object(self.api, "_begin_close", wraps=self.api._begin_close) as begin, \
                patch.object(self.tray, "_confirm_drafts", return_value=False) as prompt, \
                patch.object(self.tray, "_show") as show:
            self.tray._closing(None, args)
        prompt.assert_called_once_with()
        show.assert_called_once_with()
        begin.assert_not_called()
        self.tray.form.Hide.assert_not_called()
        self.assertTrue(args.Cancel)
        self.assertEqual(["unsaved draft"], self.api._draft_summary)
        self.assertFalse(self.api._closing)
        with self.api._background_guard() as allowed:
            self.assertTrue(allowed)

    def test_hide_to_tray_does_not_stop_background(self):
        self.api._settings["CloseAction"] = "tray"
        self.tray.available = True
        self.tray.icon = SimpleNamespace(Visible=True)
        args = self.arguments()
        with patch.object(self.api, "_begin_close", wraps=self.api._begin_close) as begin, \
                patch.object(self.tray, "_shell_ready", return_value=True) as registered:
            self.tray._closing(None, args)
        registered.assert_called_once_with()
        self.assertTrue(args.Cancel)
        self.tray.form.Hide.assert_called_once()
        begin.assert_not_called()
        self.assertFalse(self.api._closing)
        self.switch._get_active = lambda: A
        self.switch._set_active = Mock()
        self.switch.tick()
        self.switch._set_active.assert_called_once_with(B)

    def test_draft_hide_cancels_then_preserves_draft_when_confirmed(self):
        self.api._settings["CloseAction"] = "tray"
        self.api._draft_summary = ["unsaved draft"]
        self.tray.available = True
        self.tray.icon = SimpleNamespace(Visible=True)
        first, second = self.arguments(), self.arguments()
        with patch.object(self.tray, "_shell_ready", return_value=True) as shell, \
                patch.object(self.tray, "_confirm_hide", side_effect=[False, True]) as prompt, \
                patch.object(self.api, "_begin_close", wraps=self.api._begin_close) as begin:
            self.tray._closing(None, first)
            self.tray.form.Hide.assert_not_called()
            self.tray._closing(None, second)
        self.assertTrue(first.Cancel and second.Cancel)
        self.assertEqual(prompt.call_count, 2)
        self.assertEqual(shell.call_count, 3)
        self.tray.form.Hide.assert_called_once_with()
        self.tray._confirm_drafts.assert_not_called()
        begin.assert_not_called()
        self.assertEqual(["unsaved draft"], self.api._draft_summary)
        self.assertFalse(self.api._closing)

    def test_reentrant_exit_is_ignored_and_tray_is_rechecked_after_prompt(self):
        self.api._settings["CloseAction"] = "tray"
        self.api._draft_summary = ["unsaved draft"]
        self.tray.available = True
        self.tray.icon = SimpleNamespace(Visible=True)
        nested = self.arguments()

        def confirm():
            self.tray.exiting = True
            try:
                self.tray._closing(None, nested)
            finally:
                self.tray.exiting = False
            return True

        with patch.object(self.tray, "_shell_ready", side_effect=[True, False]), \
                patch.object(self.tray, "_show") as show, \
                patch.object(self.tray, "_confirm_hide", side_effect=confirm):
            self.tray._closing(None, self.arguments())
        show.assert_called_once_with()
        self.tray.form.Hide.assert_not_called()
        self.tray._confirm_drafts.assert_not_called()
        self.assertTrue(nested.Cancel)
        self.assertFalse(self.tray._hide_prompt_open)
        self.assertEqual(["unsaved draft"], self.api._draft_summary)

    def test_unregistered_tray_keeps_window_and_drafts(self):
        self.api._settings["CloseAction"] = "tray"
        self.api._draft_summary = ["unsaved draft"]
        self.tray.available = True
        self.tray.icon = SimpleNamespace(Visible=True)
        args = self.arguments()
        with patch.object(self.tray, "_shell_ready", return_value=False) as registered, \
                patch.object(self.tray, "_show") as show, \
                patch.object(self.api, "_begin_close", wraps=self.api._begin_close) as begin:
            self.tray._closing(None, args)
        registered.assert_called_once_with()
        show.assert_called_once_with()
        self.tray.form.Hide.assert_not_called()
        begin.assert_not_called()
        self.tray._confirm_drafts.assert_not_called()
        self.assertTrue(args.Cancel)
        self.assertFalse(self.api._closing)
        self.assertEqual(["unsaved draft"], self.api._draft_summary)

    def test_explicit_tray_exit_finishes_instead_of_hiding(self):
        self.api._settings["CloseAction"] = "tray"
        self.tray.exiting = True
        args = self.arguments()
        self.tray._closing(None, args)
        self.assertFalse(args.Cancel)
        self.assertTrue(self.api._closing)
        self.tray.form.Hide.assert_not_called()

    def test_shutdown_orders_closing_after_existing_guarded_operation(self):
        entered, proceed = threading.Event(), threading.Event()
        writes = []
        def read():
            entered.set()
            if not proceed.wait(3):
                raise RuntimeError("test barrier timeout")
            return A
        self.switch._get_active = read
        self.switch._set_active = lambda plan: writes.append(self.api._closing)
        worker = threading.Thread(target=self.switch.tick)
        self.switch._thread = worker
        worker.start()
        self.assertTrue(entered.wait(3))
        shutdown = threading.Thread(target=self.api._shutdown)
        shutdown.start()
        try:
            # The shared guard owns the operation: shutdown cannot mark the
            # window closed while its pending write is still permitted.
            self.assertFalse(self.api._closing)
        finally:
            proceed.set()
            worker.join(3)
            shutdown.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(shutdown.is_alive())
        self.assertNotIn(True, writes)
        self.assertTrue(self.api._closing)


class StopOrderingTests(unittest.TestCase):
    def test_stop_suppresses_a_write_waiting_for_readback_and_retains_live_worker(self):
        entered, proceed = threading.Event(), threading.Event()
        def read():
            entered.set()
            if not proceed.wait(3):
                raise RuntimeError("test barrier timeout")
            return A
        write = Mock()
        switch = AutoSwitcher(list_processes=lambda: {"game.exe"}, get_active=read,
                              set_active=write)
        switch.configure({"Enabled": True, "Processes": ["game.exe"], "TargetPlan": B})
        worker = threading.Thread(target=switch.tick)
        switch._thread = worker
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertFalse(switch.stop(timeout=0))
            self.assertIs(worker, switch._thread)
            switch.start()
            self.assertIs(worker, switch._thread)
            self.assertTrue(switch._stop.is_set())
        finally:
            proceed.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        write.assert_not_called()
        self.assertTrue(switch.stop())
        self.assertIsNone(switch._thread)


if __name__ == "__main__":
    unittest.main()
