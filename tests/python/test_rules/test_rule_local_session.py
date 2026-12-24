"""Real desktop routes and journal/candidate files; Windows writes are fakes."""
from contextlib import contextmanager
import ctypes
import os
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from core.common import paths
from core.power import power_plans
from core.scheduling import processes
from core.platform import system
from core.rules.rule_candidate_store import FILENAME as CANDIDATE_FILENAME, RuleCandidateStore
from core.rules.rule_write_journal import FILENAME, LocalJournalChoice, RuleWriteJournal
from desktop.app import api as api_module
from desktop.rules.rule_local_session import LocalRuleSession
from desktop.rules.rule_runtime_ports import DesktopWriterLease, JournaledRuleRuntime

A, B = support.PLAN_A, support.PLAN_B
C = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class ControlledWorker:
    def __init__(self, **spec):
        self.spec = spec
        self.alive = False

    def start(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def join(self, timeout):
        self.alive = False


class LocalRuleSessionTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": directory}))
        self.active, self.now, self.apps = A, 0, {"game.exe"}
        self.admitted, self.ever_armed = True, False
        self.dialog = Mock(return_value=True)
        self.enterContext(patch.object(api_module, "webview", SimpleNamespace(
            windows=[SimpleNamespace(create_confirmation_dialog=self.dialog)])))
        self.enterContext(patch.object(api_module.elevation, "helper_drain_confirmed", return_value=True))
        self.enterContext(patch.object(api_module.elevation, "helper_drain_status", return_value="drained"))
        self.enterContext(patch.object(power_plans, "list_plans", side_effect=self.inventory))
        self.enterContext(patch.object(power_plans, "get_active_plan_id", side_effect=lambda: self.active))
        self.enterContext(patch.object(processes, "process_names", side_effect=lambda: self.apps))
        self.commands = self.enterContext(patch.object(system, "powercfg", side_effect=self.simulated_powercfg))
        self.api = api_module.PlanApi()
        self.root = paths.data_directory()
        self.journal_path = self.root / FILENAME
        self.journal = RuleWriteJournal(self.journal_path)
        self.candidate = RuleCandidateStore(self.root / CANDIDATE_FILENAME)

    def inventory(self):
        return [{"id": key, "active": key == self.active, "name": label}
                for key, label in ((A, "日常"), (B, "游戏"), (C, "其他"))]

    def simulated_powercfg(self, command, target):
        self.assertTrue(self.api._lock.locked())
        pending = self.journal.startup(known_active=self.ever_armed).record
        self.assertEqual((command, pending.state, pending.expected, pending.target),
                         ("/setactive", "pending", self.active, target))
        self.active = target

    @contextmanager
    def mock_attested_shared_guard(self):
        with self.api._lock:
            # This attestation is available only in the isolated fixture. The
            # released construction never binds a LocalRuleSession from V1.
            yield self.admitted and not self.api._closing and not self.api._unknown_state

    def arm_fixture(self):
        self.ever_armed = True

    def test_native_path_binding_is_private_not_portable_or_runtime_authority(self):
        from core.rules.rule_draft_backup import prepare_backup, parse_backup
        from core.rules.rule_book import DraftRuleStore
        from desktop.rules import rule_path_binding

        path = r"C:\Local\Game.exe"
        draft = {"Paths": [path], "FileNames": [], "TargetPlan": B,
                 "Restore": "previous", "RestorePlan": None, "CooldownSeconds": 8, "IntervalSeconds": 4}
        saved = self.api.save_auto_rule_path_draft("精确游戏", draft)
        row = saved["rules"][0]
        file_dialog = Mock(return_value=[path])
        api_module.webview.windows[0].create_file_dialog = file_dialog
        api_module.webview.FileDialog = SimpleNamespace(OPEN=1)
        digest = ["a" * 64]

        @contextmanager
        def picked(_):
            image = SimpleNamespace(path=path, fingerprint=digest[0])
            yield image, lambda: True

        with patch.object(rule_path_binding, "hold_picked_executable", picked):
            before = self.api._rule_backup_source().read_bytes()
            self.dialog.side_effect = lambda *_: False
            result = self.api.bind_auto_rule_path_locally(row["id"], saved["revision"], 0)
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(self.api._rule_backup_source().read_bytes(), before)
            def replaced(*_):
                digest[0] = "b" * 64
                return True
            self.dialog.side_effect = replaced
            result = self.api.bind_auto_rule_path_locally(row["id"], saved["revision"], 0)
            self.assertEqual(result["status"], "changed")
            self.assertEqual(self.api._rule_backup_source().read_bytes(), before)
            self.dialog.side_effect = lambda *_: True
            result = self.api.bind_auto_rule_path_locally(row["id"], saved["revision"], 0)
            self.assertEqual(result["status"], "bound")
            self.assertEqual(result["book"]["rules"][0]["matches"], [
                {"kind": "path", "value": path.lower(), "bound": True}])
            self.assertNotIn(digest[0], str(result))
            _, stored = DraftRuleStore(self.api._rule_backup_source()).read()
            self.assertEqual(stored.rules[0].matches[0].binding, (path, digest[0]))
            portable = prepare_backup(stored, "complete").payload
            self.assertIsNone(parse_backup(portable).book.rules[0].matches[0].binding)
            self.assertNotIn(digest[0].encode(), portable)
            review = self.api.review_saved_auto_rule_configuration(True)
            self.assertNotIn(digest[0], str(review))
            self.assertFalse(review["activation_available"])
            self.commands.assert_not_called()

    def test_bound_paths_in_native_enable_dialog_not_renderer_review(self):
        from core.rules.rule_book import parse_book

        path = r"C:\Local\Game.exe"
        rule = {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "name": "Game", "order": 1,
                 "enabled": False, "matches": [{"kind": "path", "value": path.lower(),
                   "binding": {"spelling": path, "fingerprint": "a"*64}}],
                 "target": B, "restore": "previous", "restore_plan": None, "cooldown": 8}
        book = parse_book({"version": 1, "interval_seconds": 4, "rules": [rule]})
        controller = Mock(phase="selected_disabled")
        controller.review_enable.return_value = SimpleNamespace(status="review_ready", reason="read_only_review",
            review=SimpleNamespace(observation=SimpleNamespace(drafts=book)))
        confirm = Mock(return_value=False)
        session = LocalRuleSession(SimpleNamespace(controller=controller), admitted=lambda: True,
                                   visible=lambda: True, native_confirm=confirm)
        view = session.review("enable")
        self.assertNotIn(path, str(view))
        self.assertNotIn("a"*64, str(view))
        self.assertEqual(session.confirm(view["review_id"])["status"], "cancelled")
        self.assertIn(path, confirm.call_args.args[1])
        self.assertNotIn("a"*64, confirm.call_args.args[1])
        controller.enable_session.assert_not_called()

    def attach_fixture(self):
        self.api.save_auto_rule_draft("启动游戏", {"Enabled": False, "Processes": ["game.exe"],
                                                "TargetPlan": B, "CooldownSeconds": 8})
        reviewed = self.api.review_saved_auto_rule_configuration(True)
        staged = self.api.stage_saved_auto_rule_configuration(reviewed["stage_review_id"])
        self.assertEqual((staged["status"], staged["armed"]), ("staged", False))
        self.fixture_candidate = self.candidate.path.read_bytes()
        self.runtime = JournaledRuleRuntime(
            journal_path=self.journal_path, lease=DesktopWriterLease(Mock(), 7),
            app_guard=self.mock_attested_shared_guard, legacy=self.api._switcher,
            read_candidate=self.candidate.read, read_interlock=lambda: (False, self.api._unknown_state),
            read_ever_armed=lambda: self.ever_armed, persist_ever_armed=self.arm_fixture,
            mark_unknown=lambda target: self.api._mark_unknown({"kind": "active"}), clock=lambda: self.now)
        self.runtime.prepare(choice=LocalJournalChoice.INITIALIZE_NEW)
        self.session = LocalRuleSession(
            self.runtime, admitted=lambda: self.admitted and not self.api._closing,
            visible=lambda: self.api._desktop_visible and not self.api._closing,
            native_confirm=self.api._native_rule_session_confirmation, clock=lambda: self.now,
            thread_factory=ControlledWorker)
        self.api._local_rule_session = self.session

    def review(self, action):
        view = self.api.review_local_rule_session(action)
        self.assertEqual(view["status"], "review_ready", view)
        return view["review_id"]

    def confirm(self, action):
        return self.api.confirm_local_rule_session(self.review(action))

    def select_enable(self):
        self.assertEqual(self.confirm("select")["status"], "selected_disabled")
        self.assertTrue(self.api._switcher.handoff_quiescent())
        self.assertEqual(self.confirm("enable")["status"], "enabled_session")
        if type(self.session._worker) is ControlledWorker:
            self.assertEqual(self.session._worker.spec["args"], (4,))
        self.commands.assert_not_called()

    def test_release_has_no_applicable_runtime_or_renderer_shortcut(self):
        for view in (self.api.local_rule_session_status(), self.api.review_local_rule_session("select"),
                     self.api.confirm_local_rule_session("a" * 32), self.api.cancel_local_rule_session("a" * 32)):
            self.assertEqual((view["status"], view["reason"], view["activation_available"]),
                             ("blocked", "runtime_not_admitted", False))
        self.dialog.assert_not_called()
        self.commands.assert_not_called()
        self.assertFalse(self.journal_path.exists())

    def test_staged_local_select_separate_enable_tick_restore_stop_and_exit(self):
        self.attach_fixture()
        self.assertEqual(self.api.review_local_rule_session("enable")["status"], "blocked")
        self.select_enable()
        with self.assertRaisesRegex(api_module.HelperCloseBlocked, "多规则会话"):
            self.api._begin_close()
        with self.assertRaisesRegex(RuntimeError, "多规则会话"):
            self.api.activate(C, A)
        self.assertFalse(self.api._can_close())
        self.session._tick()
        self.assertEqual(self.active, B)
        self.session._tick()
        self.assertEqual(self.commands.call_count, 1)
        shown = self.api.review_local_rule_session("stop_restore")
        self.assertIn("游戏", shown["summary"])
        self.assertIn("日常", shown["summary"])
        self.assertEqual(self.api.confirm_local_rule_session(shown["review_id"])["reason"], "restored_and_stopped")
        self.session._tick()
        self.assertEqual([call.args for call in self.commands.call_args_list], [("/setactive", B), ("/setactive", A)])
        self.assertEqual(self.candidate.path.read_bytes(), self.fixture_candidate)
        self.assertEqual(self.dialog.call_count, 3)
        self.assertTrue(self.api._begin_close())
        self.assertTrue(self.api._shutdown())
        self.assertFalse(self.session._worker.is_alive())

    def test_native_cancel_expiry_hidden_and_replay_do_not_change_plan_or_arm(self):
        self.attach_fixture()
        doomed = self.review("select")
        self.assertEqual(self.api.cancel_local_rule_session(doomed)["status"], "cancelled")
        self.assertEqual(self.api.confirm_local_rule_session(doomed)["reason"], "review_stale")
        self.dialog.assert_not_called()
        denied = self.review("select")
        self.dialog.return_value = False
        self.assertEqual(self.api.confirm_local_rule_session(denied)["status"], "cancelled")
        self.assertEqual(self.api.confirm_local_rule_session(denied)["reason"], "review_stale")
        expired = self.review("select")
        self.dialog.return_value = True
        self.now = 121
        self.assertEqual(self.api.confirm_local_rule_session(expired)["reason"], "review_expired")
        hidden = self.review("select")
        self.api._desktop_visible = False
        self.assertEqual(self.api.confirm_local_rule_session(hidden)["reason"], "visible_local_window_required")
        self.assertEqual(self.runtime.controller.phase, "legacy")
        self.assertEqual(self.dialog.call_count, 1)
        self.commands.assert_not_called()

    def test_status_observes_loss_before_first_tick_and_stops_real_worker(self):
        self.attach_fixture()
        self.addCleanup(self.session.shutdown)
        self.session._thread_factory = Thread
        self.select_enable()
        before = self.journal_path.read_bytes()
        self.admitted = False
        status = self.api.local_rule_session_status()
        self.assertEqual((status["status"], status["reason"], status["keep_current_available"]),
                         ("paused", "runtime_admission_lost", True))
        self.admitted = True
        self.session._worker.join(2)
        self.assertFalse(self.session._worker.is_alive())
        self.session._tick()
        self.assertEqual(self.api.review_local_rule_session("stop_restore")["reason"], "runtime_admission_lost")
        self.assertEqual(self.confirm("stop_keep")["status"], "stopped")
        self.assertEqual((self.active, self.journal_path.read_bytes()), (A, before))
        self.commands.assert_not_called()

    def test_status_observed_loss_after_write_cannot_restore_or_resume_after_gate_returns(self):
        self.attach_fixture()
        self.select_enable()
        self.session._tick()
        before = self.journal_path.read_bytes()
        self.admitted = False
        self.assertEqual(self.api.local_rule_session_status()["reason"], "runtime_admission_lost")
        self.admitted = True
        self.apps = set()
        for seconds in (1, 9, 60):
            self.now = seconds
            self.session._tick()
        self.assertEqual(self.confirm("stop_keep")["status"], "stopped")
        self.assertEqual((self.active, self.journal_path.read_bytes()), (B, before))
        self.commands.assert_called_once_with("/setactive", B)

    def test_status_observed_loss_revokes_unused_enable_and_restore_confirmations(self):
        for action in ("enable", "stop_restore"):
            with self.subTest(action=action):
                # Each row exercises a new admitted, isolated session.
                self.attach_fixture()
                if action == "enable":
                    self.assertEqual(self.confirm("select")["status"], "selected_disabled")
                else:
                    self.select_enable()
                    self.session._tick()
                token = self.review(action)
                dialogs = self.dialog.call_count
                before = self.journal_path.read_bytes()
                self.admitted = False
                self.assertEqual(self.api.local_rule_session_status()["reason"], "runtime_admission_lost")
                self.admitted = True
                self.assertEqual(self.api.confirm_local_rule_session(token)["reason"], "review_stale")
                self.assertEqual(self.api.review_local_rule_session(action)["reason"], "runtime_admission_lost")
                self.assertEqual(self.dialog.call_count, dialogs)
                self.session._tick()
                self.assertEqual(self.confirm("stop_keep")["status"], "stopped")
                self.assertEqual(self.journal_path.read_bytes(), before)
                if action == "enable":
                    self.commands.assert_not_called()
                else:
                    self.commands.assert_called_once_with("/setactive", B)
                self.assertTrue(self.api._shutdown())
                if action == "enable":
                    self.candidate.path.unlink()
                    (self.root / "auto-rule-drafts.json").unlink()
                    self.journal_path.unlink()
                    self.ever_armed = False
                    self.api = api_module.PlanApi()

    def test_external_takeover_and_revoked_admission_can_only_keep_current(self):
        self.attach_fixture()
        self.select_enable()
        self.session._tick()
        restore = self.review("stop_restore")
        self.dialog.side_effect = lambda *_: setattr(self, "active", C) or True
        self.assertEqual(self.api.confirm_local_rule_session(restore)["status"], "held")
        self.dialog.side_effect = None
        self.admitted = False
        self.session._tick()
        self.admitted = True
        self.session._tick()
        self.assertEqual(self.api.review_local_rule_session("stop_restore")["reason"], "runtime_admission_lost")
        continued = self.confirm("stop_keep")
        self.assertEqual((continued["status"], continued["reason"]), ("stopped", "kept_without_plan_change"))
        self.assertEqual(self.api.local_rule_session_status()["status"], "stopped")
        self.assertEqual(self.active, C)
        self.commands.assert_called_once_with("/setactive", B)
        self.assertTrue(self.api._shutdown())

    def test_real_worker_waits_for_interval_then_drains_on_shutdown(self):
        self.attach_fixture()
        self.addCleanup(self.session.shutdown)
        self.session._thread_factory = Thread
        command = Event()

        def submit(*args):
            self.simulated_powercfg(*args)
            command.set()

        self.commands.side_effect = submit
        self.select_enable()
        self.assertFalse(command.is_set())
        self.assertTrue(command.wait(10), "the worker did not perform the scheduled simulated tick")
        # The command signals from inside the guarded transaction. Wait on
        # the same lock before reviewing the completed local state.
        self.assertTrue(self.session._lock.acquire(timeout=2))
        self.session._lock.release()
        self.assertEqual(self.active, B)
        self.assertEqual(self.confirm("stop_keep")["status"], "stopped")
        self.assertTrue(self.api._shutdown())
        self.assertFalse(self.session._worker.is_alive())
        self.commands.assert_called_once_with("/setactive", B)

    def test_unconfirmed_restore_never_retries_and_keep_leaves_journal_pending(self):
        self.attach_fixture()
        self.select_enable()
        self.session._tick()

        def uncertain(*args):
            self.simulated_powercfg(*args)
            raise TimeoutError("result not confirmed")

        self.commands.side_effect = uncertain
        stopped = self.confirm("stop_restore")
        self.assertEqual((stopped["status"], stopped["reason"]), ("frozen", "write_outcome_unknown"))
        pending = self.journal_path.read_bytes()
        self.session._tick()
        self.assertEqual(self.api.review_local_rule_session("stop_restore")["status"], "frozen")
        self.assertEqual(self.confirm("stop_keep")["status"], "stopped_recovery_required")
        self.assertEqual(self.journal_path.read_bytes(), pending)
        self.assertEqual(self.journal.startup(known_active=True).record.state, "pending")
        self.assertEqual(self.commands.call_count, 2)
        self.assertTrue(self.api._shutdown())
