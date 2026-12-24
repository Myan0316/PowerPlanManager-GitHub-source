"""Desktop startup/recovery gate, with real journal files and no OS writes."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.common import app_settings
from core.power import power_plans
from core.rules.rule_write_journal import FILENAME, LocalJournalChoice, PlanObservation, RuleWriteJournal
from desktop.rules import rule_startup_guard
from desktop.app import window
from desktop.app.api import PlanApi

A, B = support.PLAN_A, support.PLAN_B


class FakeEvent:
    def __iadd__(self, handler):
        return self


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.local = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.local / "PowerPlanManager"
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)}))
        self.inventory = [{"id": A, "name": "Balanced", "active": True},
                          {"id": B, "name": "Game", "active": False}]
        self.active_read = self.enterContext(patch.object(power_plans, "list_plans", return_value=self.inventory))
        self.active_write = self.enterContext(patch.object(power_plans, "activate", side_effect=AssertionError))
        self.enterContext(patch.object(window, "Tray", return_value=Mock()))
        fake = SimpleNamespace(events=SimpleNamespace(closing=FakeEvent(), loaded=FakeEvent(),
                                                    shown=FakeEvent()))
        self.webview = self.enterContext(patch.object(window.webview, "create_window", return_value=fake,
                                                      create=True))
        self.config = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": B}
        app_settings.save_settings({**app_settings.defaults(), "AutoSwitch": self.config})

    def journal(self, state):
        log = RuleWriteJournal(self.root / FILENAME)
        log.initialize(lambda: PlanObservation.from_plans(self.inventory, 1),
                       known_active=False, choice=LocalJournalChoice.INITIALIZE_NEW)
        if state in ("pending", "confirmed"):
            receipt = log.begin(A, B)  # current A intentionally matches pending target
            if state == "confirmed":
                log.confirm(receipt, A)
        return log.path

    def open(self, *, hidden=False):
        # Same constructor and window attachment used by desktop.app.window.run;
        # real PlanApi handles the renderer's initial plan_overview request.
        api = PlanApi()
        self.addCleanup(api._shutdown)
        window.create_main_window(api=api, hidden=hidden)
        start = self.enterContext(patch.object(api._switcher, "start"))
        # Keep genuine start ordering but do not create an autonomous worker.
        start.side_effect = lambda: self.assertTrue(self.active_read.called)
        process_scan = Mock(return_value={"game.exe"})
        api._switcher._list_processes = process_scan
        api._switcher._get_active = lambda: A
        api._switcher._set_active = Mock(side_effect=AssertionError)
        return api, start, process_scan

    def test_legacy_normal_visible_first_read_and_empty_evidence(self):
        api, start, _ = self.open()
        start.assert_not_called()
        self.assertEqual(api.plan_overview()["status"], "ready")
        start.assert_called_once_with()
        self.assertFalse(api.home_status()["unknown"])
        self.assertFalse((self.root / FILENAME).exists())
        self.assertFalse((self.root / rule_startup_guard.PROVENANCE_FILENAME).exists())
        with patch.object(power_plans, "activate", return_value=self.inventory) as write:
            api.activate(B, expected_active=A)
            write.assert_called_once_with(B, expected_active=A)

    def test_hidden_and_failed_inventory_never_start_writer(self):
        api, start, _ = self.open(hidden=True)
        self.assertEqual(api.plan_overview()["status"], "ready")
        start.assert_not_called()
        second, second_start, _ = self.open()
        self.active_read.side_effect = OSError("test inventory failure")
        self.assertEqual(second.plan_overview()["status"], "failed")
        second_start.assert_not_called()

    def test_pending_matching_current_never_starts_or_unblocks_on_ordinary_refresh(self):
        path = self.journal("pending")
        raw = path.read_bytes()
        api, start, scan = self.open()
        self.assertEqual(api.plan_overview()["plans"], self.inventory)
        self.assertEqual(api.list_plans(), self.inventory)
        self.assertTrue(api.home_status()["unknown"])
        self.assertIn("启动写入保护", api.home_status()["summary"])
        self.assertEqual(api.review_multi_rule_runtime_readiness(True)["journal"], "reconciliation_required")
        api._switcher.tick()  # Even direct tick through a cooperating worker guard is blocked.
        scan.assert_not_called()
        for action in (
            lambda: api.switch_control("resume"),
            lambda: api.activate(B, expected_active=A),
            lambda: api.save_behavior({"AutoSwitch": self.config}),
            lambda: api.operation("delete", {"id": B}),
        ):
            with self.assertRaisesRegex(RuntimeError, "多规则写入记录"):
                action()
        start.assert_not_called()
        self.active_write.assert_not_called()
        self.assertEqual(path.read_bytes(), raw)
        self.assertFalse(api.save_behavior({"AutoSwitch": {"Enabled": False}})["AutoSwitch"]["Enabled"])
        self.assertEqual(path.read_bytes(), raw)

    def test_missing_previously_armed_or_malformed_and_confirmed_records_fail_closed(self):
        for case in ("marker_only", "broken_journal", "confirmed", "reconciled"):
            with self.subTest(case=case):
                marker = self.root / rule_startup_guard.PROVENANCE_FILENAME
                path = self.root / FILENAME
                marker.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
                if case == "marker_only":
                    marker.write_bytes(b"independent provenance")
                elif case == "broken_journal":
                    path.write_bytes(b"{incomplete")
                else:
                    self.journal(case)
                api, start, _ = self.open()
                self.assertEqual(api.plan_overview()["status"], "ready")
                self.assertTrue(api.home_status()["unknown"])
                start.assert_not_called()

    def test_unreadable_startup_is_latched_even_after_later_read_succeeds(self):
        with patch.object(rule_startup_guard.RuleWriteJournal, "_read", side_effect=PermissionError):
            api, start, _ = self.open()
        self.assertEqual(api.plan_overview()["status"], "ready")
        self.assertTrue(api.home_status()["unknown"])
        start.assert_not_called()

    def test_journal_appearing_before_first_complete_read_is_detected(self):
        api, start, _ = self.open()
        self.journal("pending")
        self.assertEqual(api.plan_overview()["status"], "ready")
        self.assertTrue(api.home_status()["unknown"])
        start.assert_not_called()

    def test_journal_appearing_after_start_blocks_background_before_process_scan(self):
        api, start, scan = self.open()
        api.plan_overview()
        start.assert_called_once_with()
        self.journal("pending")
        api._switcher.tick()
        scan.assert_not_called()
        api._switcher._set_active.assert_not_called()
        self.assertTrue(api.home_status()["unknown"])

    def test_real_desktop_run_entry_does_not_start_with_pending_journal(self):
        self.journal("pending")
        seen = []

        def render(*args, **kwargs):
            api = self.webview.call_args.kwargs["js_api"]
            seen.append(api.plan_overview())
            self.assertTrue(api.home_status()["unknown"])

        lease = Mock()
        with patch.object(window.webview, "start", side_effect=render, create=True), \
                patch("desktop.rules.rule_runtime_ports.DesktopWriterLease.acquire", return_value=lease) as acquire, \
                patch("desktop.rules.autoswitch.AutoSwitcher.start") as start:
            window.run()
        self.assertEqual(seen[0]["plans"], self.inventory)
        acquire.assert_called_once_with()
        lease.close_after_shutdown.assert_called_once_with()
        start.assert_not_called()
        self.active_write.assert_not_called()

    def test_artifact_arriving_during_scan_blocks_final_background_write_guard(self):
        api, start, _ = self.open()
        api.plan_overview()
        start.assert_called_once_with()

        def scan():
            self.journal("pending")
            return {"game.exe"}

        api._switcher._list_processes = scan
        api._switcher.tick()
        api._switcher._set_active.assert_not_called()
        self.assertTrue(api.home_status()["unknown"])
