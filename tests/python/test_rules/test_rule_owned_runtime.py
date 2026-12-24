"""Closed-gate production-path checks, no native power effects on this host."""

from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import support  # noqa: F401
from core.rules.rule_v2_evidence import JournalState
from core.rules.rule_write_journal import PlanObservation
from desktop.rules.rule_native_anchor_write import OWNED_HEAD, OWNED_SLOTS
from desktop.rules.rule_native_profile import ProfileUnavailable
from desktop.rules.rule_owned_journal import OwnedV2Journal, _wire
from desktop.rules.rule_owner_anchor import _ANCHOR_VALUE, Phase
from desktop.rules import rule_owner_enrollment, rule_startup_guard


_A = "00000000-0000-0000-0000-000000000001"
_B = "00000000-0000-0000-0000-000000000002"
_OWNER, _BINDING = "e"*32, "a"*64


def _fixture():
    marker = _wire(owner_id=_OWNER, profile_binding=_BINDING)
    initial = _wire(owner_id=_OWNER, instance="d"*32, state="reconciled",
                    expected=None, target=None, observed=_A)
    values = {_ANCHOR_VALUE: _wire(phase=Phase.ENROLLED_UNARMED.value, owner_id=_OWNER,
                                  profile_binding=_BINDING, genesis_revision=sha256(initial).hexdigest())}
    writes = []
    fails = [None]

    def put(name, expected, raw):
        assert values.get(name) == expected
        if name == fails[0]:
            raise OSError("incomplete flush")
        writes.append(name)
        values[name] = raw

    journal = OwnedV2Journal(SimpleNamespace(binding=_BINDING), SimpleNamespace(marker=marker, journal=initial),
                             values.get, put)
    return journal, values, writes, fails


class OwnedRuleRuntimeTests(TestCase):
    def test_durable_transitions_choose_distinct_preserved_slots_and_never_confirm_on_mismatch(self):
        journal, values, writes, _ = _fixture()
        eligible = journal.arm(journal.observe())
        self.assertIs(eligible.phase, Phase.EVER_ELIGIBLE)
        pending = journal.begin(eligible, _B, _A)
        self.assertEqual(writes, [OWNED_HEAD, _ANCHOR_VALUE, OWNED_SLOTS[0], OWNED_HEAD])
        self.assertIs(pending.declaration.state, JournalState.PENDING)
        first = values[OWNED_SLOTS[0]]
        with self.assertRaises(ProfileUnavailable):
            journal.confirm(pending, _A)
        confirmed = journal.confirm(pending, _B)
        self.assertIs(confirmed.declaration.state, JournalState.CONFIRMED)
        self.assertEqual(values[OWNED_SLOTS[0]], first)
        self.assertEqual(writes[-2:], [OWNED_SLOTS[1], OWNED_HEAD])
        self.assertEqual(journal.observe(), confirmed)

    def test_head_update_failure_keeps_active_pending_and_can_only_acknowledge_current(self):
        journal, values, _, fails = _fixture()
        pending = journal.begin(journal.arm(journal.observe()), _B, _A)
        fails[0] = OWNED_HEAD
        with self.assertRaises(OSError):
            journal.confirm(pending, _B)
        self.assertEqual(journal.observe(), pending)
        self.assertIn(OWNED_SLOTS[1], values)
        fails[0] = None
        acknowledged = journal.acknowledge_current(pending, PlanObservation(_A, ((_A,"A"),(_B,"B")), 1))
        self.assertIs(acknowledged.declaration.state, JournalState.RECONCILED)
        self.assertEqual(acknowledged.declaration.observed, _A)

    def test_held_prior_slot_never_substitutes_for_a_lost_or_changed_current_slot(self):
        journal, values, _, _ = _fixture()
        current = journal.confirm(journal.begin(journal.arm(journal.observe()), _B, _A), _B)
        self.assertIn(OWNED_SLOTS[1-current.slot], values)
        del values[OWNED_SLOTS[current.slot]]
        with self.assertRaises(ValueError):
            journal.observe()
        del values[OWNED_HEAD]
        with self.assertRaises(ProfileUnavailable):
            journal.observe()

    def test_owned_startup_anchor_blocks_without_visit_to_either_history_file(self):
        _, values, _, _ = _fixture()
        with (patch.object(rule_owner_enrollment, "_RELEASE_ADMITTED", True),
              patch("desktop.rules.rule_native_anchor_write.NativeRuleStartupAnchor.read_value",
                    return_value=values[_ANCHOR_VALUE]),
              patch.object(rule_startup_guard, "data_directory", side_effect=AssertionError("path not consulted"))):
            self.assertEqual(rule_startup_guard.read_startup_status(), rule_startup_guard.OWNED_REVIEW)

    def test_actual_desktop_prepare_select_enable_tick_and_restore_consume_v2_slots(self):
        from contextlib import contextmanager
        from tempfile import TemporaryDirectory
        import os
        from unittest.mock import Mock

        from desktop.app import api as app
        from desktop.rules import rule_owned_runtime as production
        from test_rules.test_rule_local_session import ControlledWorker

        local = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": local}))
        active = [_A]
        dialog = Mock(return_value=True)
        self.enterContext(patch.object(app, "webview", SimpleNamespace(
            windows=[SimpleNamespace(create_confirmation_dialog=dialog)])))
        self.enterContext(patch.object(app.elevation, "helper_drain_confirmed", return_value=True))
        self.enterContext(patch.object(app.elevation, "helper_drain_status", return_value="drained"))
        self.enterContext(patch.object(production.power_plans, "list_plans", side_effect=lambda: [
            dict(id=_A, active=active[0] == _A, name="Daily"), dict(id=_B, active=active[0] == _B, name="Game")]))
        self.enterContext(patch.object(production.power_plans, "get_active_plan_id", side_effect=lambda: active[0]))
        self.enterContext(patch("core.scheduling.processes.process_names", return_value={"game.exe"}))
        api = app.PlanApi()
        self.enterContext(patch("core.platform.system_power.read",
                                return_value={"source": "ac", "battery_present": True}))
        draft = {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": _B, "CooldownSeconds": 8, "Supply": "ac"}
        with self.assertRaisesRegex(ValueError, "冲突"):
            api.save_auto_rule_draft_with_condition("Conflict", draft, {"app_match": "foreground", "power": "any"})
        self.assertEqual(api.list_auto_rule_drafts()["rules"], [])
        saved = api.save_auto_rule_draft("Game", draft)
        self.assertEqual(saved["rules"][0]["condition"], {"app_match": "running", "power": "ac"})
        staged = api.review_saved_auto_rule_configuration(True)
        api.stage_saved_auto_rule_configuration(staged["stage_review_id"])
        self.assertEqual(api.prepare_local_rule_session()["reason"], "runtime_not_admitted")

        journal, values, writes, _ = _fixture()
        profile = SimpleNamespace(snapshot=object(), binding=_BINDING, caller=object(), security=(),
                                  verify=lambda: True, verify_caller=lambda: True)

        @contextmanager
        def pin():
            yield profile

        @contextmanager
        def values_held(bound, verify):
            original = journal._set

            def write(*args):
                verify(args[0])
                return original(*args)
            journal._set = write
            try:
                yield journal
            finally:
                journal._set = original

        self.enterContext(patch.object(rule_owner_enrollment, "_RELEASE_ADMITTED", True))
        self.enterContext(patch.object(production, "hold_existing_profile", pin))
        self.enterContext(patch.object(production, "_owned_journal", values_held))
        self.enterContext(patch.object(production, "NativeEnrollmentAnchor",
                                       return_value=SimpleNamespace(absent=lambda: False)))
        self.enterContext(patch("desktop.rules.rule_native_anchor_write.NativeRuleStartupAnchor.read_value",
                                side_effect=lambda: values[_ANCHOR_VALUE]))
        calls = []

        def dispatch(action, target):
            pending = journal.observe().declaration
            self.assertEqual((action, pending.state, pending.expected, pending.target),
                             ("/setactive", JournalState.PENDING, active[0], target))
            calls.append(target)
            active[0] = target

        self.enterContext(patch.object(production.system, "powercfg", side_effect=dispatch))
        api._ready = True
        api._session_writer_lease = production.DesktopWriterLease(Mock(), 8)
        api._session_writer_lease._machine = 70
        api._connect_owned_rule_setup()
        self.assertTrue(api.local_rule_session_status()["preparation_available"])
        self.assertEqual(api.prepare_local_rule_session()["phase"], "legacy")
        self.assertEqual(calls, [])
        session = api._local_rule_session
        session._thread_factory = ControlledWorker

        def choose(action):
            reviewed = api.review_local_rule_session(action)
            self.assertEqual(reviewed["status"], "review_ready", reviewed)
            return api.confirm_local_rule_session(reviewed["review_id"])

        self.assertEqual(choose("select")["phase"], "selected_disabled")
        self.assertIs(journal.observe().phase, Phase.ENROLLED_UNARMED)
        self.assertEqual(choose("enable")["phase"], "enabled_session")
        self.assertIs(journal.observe().phase, Phase.EVER_ELIGIBLE)
        self.assertEqual(calls, [])
        session._tick()
        self.assertEqual(calls, [_B])
        self.assertEqual(journal.observe().declaration.observed, _B)
        self.assertEqual(choose("stop_restore")["reason"], "restored_and_stopped")
        self.assertEqual(calls, [_B, _A])
        self.assertEqual(journal.observe().declaration.observed, _A)
        self.assertTrue(session.shutdown())

    def test_machine_and_local_native_claims_acquire_and_release_in_fixed_order(self):
        from unittest.mock import Mock
        from desktop.rules import rule_runtime_ports as ports

        native, events = Mock(), []

        def create(_, __, ___, name):
            events.append(name)
            return 55 if name == ports._MACHINE_LEASE_NAME else 56

        native.CreateEventW.side_effect = create
        native.CloseHandle.side_effect = lambda handle: events.append(handle) or 1
        with (patch.object(ports, "_kernel32", return_value=native),
              patch.object(ports.ctypes, "set_last_error", create=True),
              patch.object(ports.ctypes, "get_last_error", side_effect=(0,0,0,183), create=True)):
            owned = ports.DesktopWriterLease.acquire(machine_wide=True)
            self.assertTrue(owned.machine_wide)
            owned.close_after_shutdown()
            self.assertFalse(owned.machine_wide)
            self.assertIsNone(ports.DesktopWriterLease.acquire(machine_wide=True))
        self.assertEqual(events, [ports._MACHINE_LEASE_NAME, ports._LEASE_NAME, 56, 55,
                                  ports._MACHINE_LEASE_NAME, ports._LEASE_NAME, 56, 55])

    def test_native_input_desktop_loss_during_final_active_read_prevents_dispatch(self):
        from unittest.mock import Mock
        from desktop.rules import rule_owned_runtime as production

        journal, _, _, _ = _fixture()
        pending = journal.begin(journal.arm(journal.observe()), _B, _A)
        interactive = [True]
        owner = object.__new__(production.OwnedRuleRuntime)
        owner._access, owner._pending = journal, pending
        owner._ports, owner._publish_fence = Mock(), Mock()
        owner._profile = SimpleNamespace(verify_caller=lambda: interactive[0])

        def get_active():
            interactive[0] = False  # The WinForms visibility notification has not arrived.
            return _A

        with (patch.object(production.power_plans, "get_active_plan_id", side_effect=get_active),
              patch.object(production.system, "powercfg") as dispatch,
              self.assertRaises(ProfileUnavailable)):
            owner._submit(_B, _A)
        dispatch.assert_not_called()
        self.assertEqual(journal.observe(), pending)

    def test_exact_path_dispatch_observes_readback_before_releasing_native_leases(self):
        from contextlib import contextmanager
        from unittest.mock import Mock
        from desktop.rules import rule_owned_runtime as production

        journal, _, _, _ = _fixture()
        pending = journal.begin(journal.arm(journal.observe()), _B, _A)
        owner = object.__new__(production.OwnedRuleRuntime)
        owner._access, owner._pending = journal, pending
        owner._ports, owner._publish_fence = Mock(), Mock()
        owner._ports._path_decision.return_value = True
        owner._profile = SimpleNamespace(verify_caller=lambda: True)
        held, dispatched = [False], [False]
        reads = []

        @contextmanager
        def hold():
            held[0] = True
            try:
                yield lambda: self.assertTrue(held[0])
            finally:
                held[0] = False

        def active():
            reads.append(held[0])
            if dispatched[0]:
                self.assertTrue(held[0])
            return _A  # Actual write/read-back did not confirm the target.

        def write(*_):
            self.assertTrue(held[0])
            dispatched[0] = True

        owner._ports._hold_final_path_evidence.side_effect = hold
        with (patch.object(production.power_plans, "get_active_plan_id", side_effect=active),
              patch.object(production.system, "powercfg", side_effect=write) as command,
              self.assertRaises(ProfileUnavailable)):
            owner._submit(_B, _A)
        self.assertEqual(reads, [False, True, True])
        command.assert_called_once_with("/setactive", _B)
        self.assertFalse(held[0])
        self.assertEqual(journal.observe(), pending)

    def test_process_exit_or_reentry_during_the_final_active_query_never_dispatches(self):
        from unittest.mock import Mock
        from desktop.rules import rule_owned_runtime as production

        for target, expected, initially_running in ((_B, _A, True), (_A, _B, False)):
            with self.subTest(restore=not initially_running):
                journal, _, _, _ = _fixture()
                ready = journal.arm(journal.observe())
                if not initially_running:
                    ready = journal.confirm(journal.begin(ready, _B, _A), _B)
                pending = journal.begin(ready, target, expected)
                running = [initially_running]
                owner = object.__new__(production.OwnedRuleRuntime)
                owner._access, owner._pending = journal, pending
                owner._ports, owner._publish_fence = Mock(), Mock()
                owner._profile = SimpleNamespace(verify_caller=lambda: True)

                def fresh_processes():
                    if running[0] != initially_running:
                        raise ValueError("Relevant process membership changed after the rule decision.")

                def get_active():
                    running[0] = not initially_running
                    return expected

                owner._ports._verify_process_evidence.side_effect = fresh_processes
                with (patch.object(production.power_plans, "get_active_plan_id", side_effect=get_active),
                      patch.object(production.system, "powercfg") as dispatch,
                      self.assertRaisesRegex(ValueError, "membership changed")):
                    owner._submit(target, expected)
                dispatch.assert_not_called()
                self.assertEqual(journal.observe(), pending)

    def test_reconciliation_abort_keeps_active_pending_if_plan_changed_during_inactive_flush(self):
        from contextlib import contextmanager
        from unittest.mock import Mock
        from desktop.rules import rule_owned_runtime as production

        journal, _, _, _ = _fixture()
        position = journal.begin(journal.arm(journal.observe()), _B, _A)
        active = [_A]
        profile = SimpleNamespace(snapshot=object(), binding=_BINDING, caller=object(), security=(),
                                  verify=lambda: True, verify_caller=lambda: True)
        lease = production.DesktopWriterLease(Mock(), 10)
        lease._machine = 11

        @contextmanager
        def guard():
            yield True

        @contextmanager
        def hold():
            yield profile

        @contextmanager
        def access(profile, before_publication):
            original = journal._set

            def write(field, prior, raw):
                before_publication(field)
                original(field, prior, raw)
                if field in OWNED_SLOTS:
                    active[0] = _B
            journal._set = write
            try:
                yield journal
            finally:
                journal._set = original

        with (patch.object(production, "release_admitted", return_value=True),
              patch.object(production, "hold_existing_profile", hold),
              patch.object(production, "_owned_journal", access),
              patch.object(production, "NativeEnrollmentAnchor", return_value=SimpleNamespace(absent=lambda: False)),
              patch.object(production.power_plans, "list_plans", side_effect=lambda: [
                  dict(id=_A, active=active[0] == _A, name="Daily"), dict(id=_B, active=active[0] == _B, name="Game")]),
              patch.object(production.system, "powercfg") as dispatch):
            setup = production.DesktopOwnedRuleSetup(
                lease=lease, app_guard=guard, legacy=SimpleNamespace(handoff_evidence=lambda: (1,1,False)),
                visibility=lambda: 1, confirm=lambda *_: True, mark_unknown=Mock())
            self.assertEqual(setup.prepare(), ("enrollment_unconfirmed", None))
            dispatch.assert_not_called()
        self.assertEqual(journal.observe(), position)

    def test_staged_revision_altered_since_pending_is_rejected_before_dispatch(self):
        from unittest.mock import Mock
        from desktop.rules import rule_owned_runtime as production
        from desktop.rules.rule_runtime_ports import NativeRuleRuntimePorts

        journal, _, _, _ = _fixture()
        pending = journal.begin(journal.arm(journal.observe()), _B, _A)
        owner = object.__new__(production.OwnedRuleRuntime)
        owner._access, owner._pending = journal, pending
        owner._profile = SimpleNamespace(verify_caller=lambda: True)
        owner._publish_fence = Mock()
        ports = owner._ports = object.__new__(NativeRuleRuntimePorts)
        ports._assert_guard = Mock()
        book = object()
        ports._candidate_evidence = ("a"*64, book)
        ports._candidate = lambda: ("b"*64, book)
        with (patch.object(production.power_plans, "get_active_plan_id", return_value=_A),
              patch.object(production.system, "powercfg") as dispatch,
              self.assertRaisesRegex(ValueError, "revision changed")):
            owner._submit(_B, _A)
        dispatch.assert_not_called()
        self.assertEqual(journal.observe(), pending)

    def test_desktop_latches_uncertain_or_disappearing_startup_evidence(self):
        from unittest.mock import patch
        from desktop.app import api as app

        for first in (rule_startup_guard.OWNER_UNVERIFIED, rule_startup_guard.OWNED_REVIEW):
            with (patch.object(rule_startup_guard, "read_startup_status",
                               side_effect=(first, rule_startup_guard.CLEAR)),
                  patch.object(app.elevation, "helper_drain_confirmed", return_value=True)):
                desktop = app.PlanApi()
                desktop._ready = True
                with desktop._owned_rule_guard() as allowed:
                    self.assertFalse(allowed)
                self.assertEqual(desktop._rule_startup_blocker, rule_startup_guard.OWNER_UNVERIFIED)
