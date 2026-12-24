"""Manual priority contract tests with injected Windows APIs; no OS mutation."""

import ctypes as C
from threading import Event, Lock
import unittest
from unittest.mock import Mock, call, patch

import support  # noqa: F401
from core.scheduling.process_priority import Priority, ProcessIdentity
from desktop.scheduling import local_manual_priority as manual

ROW = (80, 403, 500, "local.exe", "Local application")
IDENTITY = ProcessIdentity(500, 1234)
PATH = "C:\\User Files\\local.exe"
NORMAL, BELOW = Priority.NORMAL, Priority.BELOW_NORMAL


def port():
    p = Mock()
    p.observe.side_effect = [NORMAL, NORMAL, BELOW, BELOW, BELOW, NORMAL]
    p.confirm.return_value = True
    p.set_value.return_value = p.close.return_value = True
    return p


def round_with(p, allowed=lambda: True, clock=lambda: 1.0):
    return manual._ManualRound(p, allowed, clock=clock, timer=Mock())


def native():
    n = Mock()
    n.caller.return_value = object()
    n.identity.return_value = (IDENTITY.pid, IDENTITY.creation_marker)
    n.eligible.return_value = PATH
    n.priority.return_value = 0x20
    n.open.return_value = 70
    n.close.return_value = n._set.return_value = 1
    return n


class ManualRoundTests(unittest.TestCase):
    def test_two_distinct_explicit_confirmations_for_one_round(self):
        p = port()
        flow = round_with(p)
        self.assertEqual(flow.restore(), "unavailable")
        self.assertEqual(flow.apply(), "applied")
        self.assertEqual(flow.apply(), "unavailable")
        self.assertEqual(flow.restore(), "restored")
        self.assertEqual(flow.restore(), "unavailable")
        self.assertEqual(p.mock_calls,
                         [call.observe(), call.confirm("apply"), call.observe(), call.set_value(BELOW), call.observe(),
                          call.observe(), call.confirm("restore"), call.observe(), call.set_value(NORMAL),
                          call.observe(), call.close()])

    def test_before_write_seen_change_never_overwritten(self):
        p = port()
        p.observe.side_effect = [NORMAL, BELOW]
        flow = round_with(p)
        self.assertEqual(flow.apply(), "changed_or_unavailable")
        self.assertEqual(flow.apply(), "unavailable")
        p.set_value.assert_not_called()
        p.close.assert_called_once()

    def test_cancel_without_write_then_close_never_restores(self):
        p = port()
        p.confirm.return_value = False
        flow = round_with(p)
        self.assertEqual(flow.apply(), "cancelled")
        self.assertTrue(flow.close())
        self.assertTrue(flow.close())
        self.assertEqual(flow.restore(), "unavailable")
        p.set_value.assert_not_called()
        p.close.assert_called_once()

    def test_restore_stops_on_externally_changed_value(self):
        p = port()
        p.observe.side_effect = [NORMAL, NORMAL, BELOW, BELOW, NORMAL]
        flow = round_with(p)
        self.assertEqual(flow.apply(), "applied")
        self.assertEqual(flow.restore(), "changed_or_unavailable")
        self.assertEqual(flow.restore(), "unavailable")
        self.assertEqual(p.set_value.call_args_list, [call(BELOW)])

    def test_delayed_dialog_disposal_expiry_no_write(self):
        for reason in ("close", "expired", "scope", "dialog_failure"):
            p = port()
            now, allowed = [10.0], [True]
            flow = round_with(p, allowed=lambda: allowed[0], clock=lambda: now[0])
            def ask(phase):
                if reason == "close":
                    flow.close()
                elif reason == "expired":
                    now[0] = 70.0
                elif reason == "scope":
                    allowed[0] = False
                else:
                    return None
                return True
            p.confirm.side_effect = ask
            with self.subTest(reason=reason):
                self.assertEqual(flow.apply(), "confirmation_unavailable" if reason == "dialog_failure" else "unavailable")
                self.assertEqual(flow.restore(), "unavailable")
                p.set_value.assert_not_called()
                p.close.assert_called_once()

    def test_unknown_native_dispatch_fences_all_further_writes(self):
        for failure in ("false", "throw", "readback"):
            p = port()
            if failure == "false":
                p.set_value.return_value = False
            elif failure == "throw":
                p.set_value.side_effect = RuntimeError
            else:
                p.observe.side_effect = [NORMAL, NORMAL, NORMAL]
            flow = round_with(p)
            with self.subTest(failure=failure):
                self.assertEqual(flow.apply(), "write_unconfirmed")
                self.assertEqual(flow.apply(), "unavailable")
                self.assertEqual(flow.restore(), "unavailable")
                p.set_value.assert_called_once_with(BELOW)
                p.close.assert_called_once()

    def test_restore_cancel_or_expiry_never_automatically_writes_normal(self):
        p = port()
        p.confirm.side_effect = [True, False]
        t = Mock()
        flow = manual._ManualRound(p, lambda: True, clock=lambda: 1.0, timer=t)
        self.assertEqual(flow.apply(), "applied")
        self.assertEqual(flow.restore(), "cancelled")
        t.call_args.args[1]()
        p.set_value.assert_called_once_with(BELOW)
        p.close.assert_called_once()

    def test_failed_restore_release_stays_unknown(self):
        p = port()
        p.close.return_value = False
        flow = round_with(p)
        self.assertEqual(flow.apply(), "applied")
        self.assertEqual(flow.restore(), "write_cleanup_unconfirmed")
        self.assertFalse(flow.close())
        self.assertEqual(flow.restore(), "cleanup_unconfirmed")
        self.assertEqual(p.set_value.call_args_list, [call(BELOW), call(NORMAL)])

    def test_scope_check_may_advance_clock_but_cannot_dispatch_after_deadline(self):
        for operation in ("apply", "restore"):
            p, now, scope_calls, expire_at = port(), [1.0], [0], [99]
            def allowed():
                scope_calls[0] += 1
                if scope_calls[0] == expire_at[0]:
                    now[0] = 62.0
                return True
            flow = round_with(p, allowed=allowed, clock=lambda: now[0])
            if operation == "restore":
                self.assertEqual(flow.apply(), "applied")
            # The final check is after the last read and right before write.
            expire_at[0] = scope_calls[0] + 3
            self.assertEqual(getattr(flow, operation)(), "unavailable")
            self.assertEqual(p.set_value.call_args_list, [call(BELOW)] if operation == "restore" else [])
            p.close.assert_called_once()

    def test_prewrite_observation_failed_and_cleanup_failed_is_not_changed_only(self):
        for observed in ([None], [NORMAL, BELOW]):
            p = port()
            p.observe.side_effect = observed
            p.close.return_value = False
            flow = round_with(p)
            self.assertEqual(flow.apply(), "cleanup_unconfirmed")
            self.assertEqual(flow.apply(), "cleanup_unconfirmed")
            self.assertEqual(flow.restore(), "cleanup_unconfirmed")
            p.set_value.assert_not_called()
            p.close.assert_called_once()


class NativeAdapterTests(unittest.TestCase):
    def test_default_gate_does_not_instantiate_native_windows(self):
        with patch.object(manual, "_Native") as factory:
            self.assertIsNone(manual._prepare_native_round(60, ROW, IDENTITY, lambda: True))
        factory.assert_not_called()

    def test_only_one_native_round_and_release_failure_fences_future_rounds(self):
        n = native()
        with patch.multiple(manual, _ENABLE_MANUAL_PRIORITY=True, _NATIVE_ROUND=Lock(),
                            _NATIVE_CLEANUP_UNCONFIRMED=Event()), patch.object(manual, "_Native", return_value=n):
            prepare = lambda: manual._prepare_native_round(60, ROW, IDENTITY, lambda: True)
            flow = prepare()
            self.assertIsNotNone(flow)
            self.assertIsNone(prepare())
            self.assertTrue(flow.close())
            flow = prepare()
            self.assertIsNotNone(flow)
            n.close.return_value = 0
            self.assertFalse(flow.close())
            self.assertIsNone(prepare())
            self.assertEqual(n.open.call_count, 2)
            self.assertEqual(n.close.call_count, 2)

    def test_cleanup_failure_during_admission_also_fences_new_write_handles(self):
        n = native()
        n.identity.side_effect = [(500,1234), (500,1234), (500,1235)]
        n.close.return_value = 0
        with patch.multiple(manual, _ENABLE_MANUAL_PRIORITY=True, _NATIVE_ROUND=Lock(),
                            _NATIVE_CLEANUP_UNCONFIRMED=Event()), patch.object(manual, "_Native", return_value=n):
            prepare = lambda: manual._prepare_native_round(60, ROW, IDENTITY, lambda: True)
            with self.assertRaisesRegex(OSError, "release unconfirmed"):
                prepare()
            self.assertIsNone(prepare())
            n.open.assert_called_once()
            n.close.assert_called_once_with(70)
            n._set.assert_not_called()

    def test_one_write_handle_for_exact_instance_no_handle_inheritance(self):
        n = native()
        p = manual._open_one(n, 60, ROW, IDENTITY, lambda: True)
        self.assertIsNotNone(p)
        n.open.assert_called_once_with(0x101200, False, 500)
        self.assertIs(p.observe(), NORMAL)
        self.assertTrue(p.set_value(BELOW))
        self.assertTrue(p.set_value(NORMAL))
        self.assertTrue(p.close())
        n.close.assert_called_once_with(70)
        self.assertEqual(n._set.call_args_list, [call(70, 0x4000), call(70, 0x20)])
        self.assertIsNone(p.observe())

    def test_bound_priority_preset_native_replay_checks_revision_and_late_priority(self):
        from contextlib import contextmanager, nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from core.scheduling import cpu_topology, process_hard_affinity
        from core.scheduling.scheduling_presets import SchedulingPresetStore
        from desktop.scheduling import local_scheduling_presets as presets
        from desktop.scheduling import scheduling_application_identity as binding
        from desktop.scheduling.app_priority_inspector import PriorityInspector

        topology = cpu_topology._response(groups=[{"group_id":0,"logical_processor_count":2,
                                                    "processor_numbers":[0,2]}])
        query = Mock()
        query.open.return_value = 60
        query.identity.return_value = (500,1234)
        query.priority.return_value = 0x20
        query.close.return_value = 1
        inspect = PriorityInspector(native=lambda:query,enumerate_windows=lambda **kw:[ROW],make_timer=Mock())
        self.addCleanup(inspect.close)
        epoch = object()
        owner = SimpleNamespace(_priority_inspector=inspect,_priority_view_gate=lambda:(epoch,lambda:True),
                                _exclusive=nullcontext,_desktop_visibility_lock=Lock(),
                                _native_rule_session_confirmation=Mock(return_value=True))
        n = native()
        n.ask.return_value = True
        def set_priority(handle,value):
            n.priority.return_value = value
            return 1
        n._set.side_effect = set_priority
        pinned = Mock(fingerprint="b"*64)
        pinned.verify.return_value = pinned.close.return_value = True
        def scan():
            return inspect.refresh(inspect.prepare()["ticket"],scope=epoch)["view"]
        view = scan()
        with TemporaryDirectory() as directory:
            store = SchedulingPresetStore(Path(directory)/"PowerPlanManager")
            other = SchedulingPresetStore(store.directory)
            session = presets.SchedulingPresets(owner,store=lambda:store,ordinary=lambda:True)
            with (patch.multiple(manual,_ENABLE_MANUAL_PRIORITY=True,_NATIVE_ROUND=Lock(),
                                _NATIVE_CLEANUP_UNCONFIRMED=Event(),_Native=lambda:n),
                  patch.object(cpu_topology,"get_cpu_topology",return_value=topology),
                  patch.object(process_hard_affinity,"observe_hard_affinity",
                               return_value={"status":"available","allowed_logical_processors":[0,2]}),
                  patch.object(binding,"observe_selected_application",return_value=(pinned.fingerprint,PATH)),
                  patch.object(binding,"ApplicationImage",return_value=pinned)):
                target = session.target(view,0)
                saved = session.save(view,0,"empty",{"id":None,"name":"后台优先级","kind":"priority",
                                                       "processors":[],"snapshot":target["snapshot"]})
                key = store.list()["items"][0]["id"]
                bound = session.bind(view,0,key,saved["revision"],True)
                self.assertTrue(store.list()["items"][0]["application_bound"])
                self.assertIn("正常→低于正常",owner._native_rule_session_confirmation.call_args.args[1])

                def act(revision):
                    image, guard = session.priority_source(view,0,{"id":key,"revision":revision})
                    return inspect.change_manual(view,0,restore=False,expected_image=image,apply_guard=guard,
                                                  scope=epoch,allowed=lambda:True)
                def changed(*_):
                    raw, rows = other.read()
                    rows[0].pop("executable")
                    other.save(raw,rows,publish_guard=nullcontext)
                    return True
                n.ask.side_effect = changed
                self.assertEqual(act(bound["revision"]),{"status":"changed_or_unavailable"})
                n._set.assert_not_called()
                view = scan()
                rebound = session.bind(view,0,key,other.list()["revision"],True)
                n.ask.side_effect = None

                # A competing priority update during the source review
                # must also be observed before the fixed BelowNormal setter.
                source_call = presets.ReviewedPresetSource.__call__
                @contextmanager
                def slow_source(source):
                    with source_call(source) as current:
                        def change():
                            ok = current()
                            n.priority.return_value = 0x80
                            return ok
                        yield change
                with patch.object(presets.ReviewedPresetSource,"__call__",slow_source):
                    self.assertEqual(act(rebound["revision"]),{"status":"changed_or_unavailable"})
                    n._set.assert_not_called()
                    self.assertEqual(n.priority.return_value,0x80)
                n.priority.return_value = 0x20
                view = scan()
                self.assertEqual(act(rebound["revision"]),{"status":"applied"})
                n._set.assert_called_once_with(70,0x4000)
                other.save(other.read()[0],[],publish_guard=nullcontext)
                self.assertEqual(inspect.change_manual(view,0,restore=True,scope=epoch,allowed=lambda:True),
                                 {"status":"restored"})
                self.assertEqual(n._set.call_args_list,[call(70,0x4000),call(70,0x20)])

    def test_no_write_access_before_same_ordinary_eligible_original_observation(self):
        for bad in ("caller", "identity", "unknown_target", "already_below", "realtime", "hidden", "other_pid"):
            n = native()
            if bad == "caller":
                n.caller.return_value = None
            elif bad == "identity":
                n.identity.return_value = (500, 999)
            elif bad == "unknown_target":
                n.eligible.return_value = None
            elif bad == "already_below":
                n.priority.return_value = 0x4000
            elif bad == "realtime":
                n.priority.return_value = 0x100
            with self.subTest(bad=bad):
                self.assertIsNone(manual._open_one(n, 60, ROW,
                    ProcessIdentity(501, 1234) if bad == "other_pid" else IDENTITY, lambda: bad != "hidden"))
                n.open.assert_not_called()
                n._set.assert_not_called()

    def test_reused_pid_does_not_transfer_existing_selection_to_new_process(self):
        n = native()
        n.identity.side_effect = [(500,1234), (500,1234), (500,999)]
        self.assertIsNone(manual._open_one(n, 60, ROW, IDENTITY, lambda: True))
        n.close.assert_called_once_with(70)
        n._set.assert_not_called()

    def test_target_requires_same_medium_user_session_and_safe_privileges(self):
        caller = Mock(sid="same", session=2)
        api = Mock()
        target = manual.token
        def opened(process, desired, out):
            self.assertEqual((process, desired), (60, target._TOKEN_QUERY))
            C.cast(out, C.POINTER(manual._P)).contents.value = 99
            return 1
        api.advapi.OpenProcessToken.side_effect = opened
        for detail in ("ordinary", "foreign", "integrity", "session", "elevated", "uiaccess", "container", "privileged"):
            values = {target._TOKEN_SESSION: 2, 18: 1, target._TOKEN_TYPE: 1,
                      target._TOKEN_ELEVATION: 0, 26: 0, 29: 0}
            if detail in {"session", "elevated", "uiaccess", "container"}:
                change = {"session":(target._TOKEN_SESSION, 3), "elevated":(target._TOKEN_ELEVATION,1),
                          "uiaccess":(26,1), "container":(29,1)}
                key, value = change[detail]
                values[key] = value
            with self.subTest(detail=detail), patch.multiple(target,
                    _read_sid=Mock(side_effect=["foreign" if detail == "foreign" else "same",
                                               "S-1-16-12288" if detail == "integrity" else "S-1-16-8192"]),
                    _read_dword=Mock(side_effect=lambda api, handle, category: values[category]),
                    _information=Mock(return_value=(object(), 5)), _close=Mock()), \
                    patch.multiple(manual.admission, _has_safe_groups=Mock(return_value=True),
                                   _allowed_privileges=Mock(return_value={(1,0)}),
                                   _ordinary_privileges=Mock(return_value=None if detail == "privileged" else frozenset())):
                self.assertEqual(manual._target_token(api, 60, caller), detail == "ordinary")
                target._close.assert_called_once()
                self.assertEqual(target._close.call_args.args[1].value, 99)

    def test_native_dialog_requires_explicit_yes_and_defaults_no(self):
        n = object.__new__(manual._Native)
        dialog = Mock()
        with patch.object(C, "WinDLL", return_value=dialog, create=True):
            for response, expected in ((6, True), (7, False), (0, None), (-1, None)):
                dialog.MessageBoxW.return_value = response
                self.assertIs(n.ask(PATH, "apply"), expected)
                args = dialog.MessageBoxW.call_args.args
                self.assertIn(PATH, args[1])
                self.assertIn("不会自动恢复", args[1])
                self.assertTrue(args[3] & 0x100)

    def test_critical_protected_or_cross_session_target_never_reaches_token_or_image(self):
        for scenario in ("cross_session", "critical", "protected", "unavailable"):
            n = object.__new__(manual._Native)
            n._apis, n._critical, n._information, n.image = Mock(), Mock(), Mock(), Mock()
            caller = Mock(session=2)
            n._apis.kernel.GetCurrentProcessId.return_value = 70
            def session(pid, out):
                C.cast(out, C.POINTER(manual._U32)).contents.value = 3 if scenario == "cross_session" else 2
                return 1
            def critical(process, out):
                C.cast(out, C.POINTER(manual._I32)).contents.value = 1 if scenario == "critical" else 0
                return 0 if scenario == "unavailable" else 1
            def level(process, kind, out, size):
                self.assertEqual((kind,size), (7,4))
                C.cast(out, C.POINTER(manual._U32)).contents.value = 4 if scenario == "protected" else 0xFFFFFFFE
                return 1
            n._apis.kernel.ProcessIdToSessionId.side_effect = session
            n._critical.side_effect, n._information.side_effect = critical, level
            with self.subTest(scenario=scenario), patch.object(manual, "_target_token") as evidence:
                self.assertIsNone(n.eligible(60, caller, 500))
                evidence.assert_not_called()
                n.image.assert_not_called()


if __name__ == "__main__":
    unittest.main()
