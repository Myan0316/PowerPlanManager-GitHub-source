"""Native entry is release-denied. All positive provider coverage uses mock handles."""
from contextlib import contextmanager, ExitStack
import ctypes
from dataclasses import replace
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling.process_metrics import ApplicationObservation, InstanceObservation, PROCESS_QUERY_AND_WAIT

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app.api import PlanApi
from desktop.rules.rule_runtime_ports import DesktopWriterLease
from desktop.scheduling import local_manual_priority as manual, local_manual_cpu_sets as soft
from desktop.scheduling import process_instance_native_provider as provider
from desktop.scheduling.process_instance_preview import OriginalSettings
from desktop.scheduling.process_instance_transaction import _Record
from desktop.scheduling.process_instance_write_bridge import ProcessInstanceWriteBridge


class NativeRouteGateTests(unittest.TestCase):
    def test_local_bridge_denies_before_any_lazy_writer_native_or_preview_work(self):
        api = object.__new__(PlanApi)
        with patch.object(api, "_process_instance_writer", side_effect=AssertionError("lazy writer")) as factory, \
             patch.object(ctypes, "WinDLL", side_effect=AssertionError("native read")) as native:
            for answer in (api.apply_process_group_preview_locally("not-a-view", "not-a-preview"),
                           api.restore_process_group_instance_locally("not-a-view", {"operation_token": "unknown"}),
                           api.read_process_group_restore_candidate_locally("not-a-view", {})):
                self.assertEqual(answer["status"], "blocked")
                self.assertEqual(answer["reason"], "read_only")
            factory.assert_not_called()
            native.assert_not_called()
        self.assertEqual(api.get_process_group_write_capabilities()["affinity"], "read_only")
        self.assertEqual(api.get_process_group_write_capabilities()["cpuset"], "read_only")

    def test_write_bridge_does_not_lookup_receipt_when_gate_closed(self):
        api = Mock()
        bridge = ProcessInstanceWriteBridge(api)
        self.assertEqual(bridge.apply("view", "token")["reason"], "read_only")
        self.assertEqual(bridge.restore("view", {})["reason"], "read_only")
        self.assertEqual(bridge.read_restore_candidate("view", {})["reason"], "read_only")
        self.assertEqual(api.mock_calls, [])


    def test_bridge_freezes_private_witness_and_rejects_incomplete_or_stale_review(self):
        from desktop.scheduling.process_instance_transaction import ContextWitness
        api = Mock()
        bridge = ProcessInstanceWriteBridge(api)
        core = SimpleNamespace(topology="topology", mode="affinity", target_count=1, targets=(object(),))
        witness = SimpleNamespace(core=core, snapshot_id="arch", revision="config", session_revision="session",
                                  purpose="selected", group_id=None, keys=("7:9",))
        api._process_preview_bridge._receipt.return_value = witness
        bridge._current = Mock(return_value=ContextWitness("topology", "arch", "config", "session", ()))
        bridge._service = Mock()
        bridge._service.apply.return_value = {"status": "verified"}
        module = "desktop.scheduling.process_instance_write_bridge"
        with patch(module + ".any_mode_released", return_value=True), patch(module + ".mode_available", return_value=True):
            self.assertEqual(bridge.apply("view", "private-token")["status"], "verified")
            scope = bridge._service.apply.call_args.args[0]
            self.assertEqual(scope.token, "private-token")
            self.assertIs(scope.receipt, core)
            self.assertEqual(scope.instance_keys, ("7:9",))
            core.target_count = 2
            self.assertEqual(bridge.apply("view", "private-token")["reason"], "preview_unverified_targets")
            core.target_count = 1
            bridge._current.return_value = ContextWitness("topology", "arch", "changed", "session", ())
            self.assertEqual(bridge.apply("view", "private-token")["reason"], "preview_changed_or_expired")
            bridge._service.apply.assert_called_once()


    def test_unknown_recheck_does_not_create_writer_and_binds_fresh_view_token(self):
        api = object.__new__(PlanApi)
        self.assertEqual(api.recheck_process_group_instance_locally("view", {})["reason"], "unconfirmed_record_unavailable")
        bound_api = Mock()
        expected = InstanceObservation(7, 9, ApplicationObservation(r"c:\a.exe", "sid", 1))
        bound_api._process_preview_bridge._view_current.return_value = True
        bound_api._process_preview_visible.return_value = True
        sampler = bound_api._process_metrics_sampler
        sampler._observed_instance.return_value = expected
        bridge = ProcessInstanceWriteBridge(bound_api)
        bridge._service = Mock()
        def recheck(identity, observe, visible):
            self.assertEqual(identity, expected)
            self.assertTrue(visible())
            sampler._observed_instance.return_value = None
            self.assertFalse(visible())
            return {"status": "blocked", "reason": "local_scope_unavailable"}
        bridge._service.recheck_unknown.side_effect = recheck
        result = bridge.recheck_unknown("view", {"operation_token":"token", "snapshot_version":"snapshot"})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(sampler._observed_instance.call_args.args, ("token", "snapshot"))
        bridge._service.apply.assert_not_called()
        bridge._service.restore.assert_not_called()


class NativeProviderTests(unittest.TestCase):
    def setUp(self):
        self.expected = InstanceObservation(7, 123456789012345678, ApplicationObservation(r"c:\app\same.exe", "sid", 1))
        self.mapping = ((0, 100), (1, 101))
        self.original = OriginalSettings("t", 3, self.mapping, (), frozenset({100, 101}))
        self.native = Mock()
        self.native.open.side_effect = (44, 55)
        self.native.caller.return_value = SimpleNamespace(sid="sid", session=1)
        self.native.identity.return_value = (7, self.expected.creation)
        self.native.eligible.return_value = self.expected.application.path
        self.native.close.return_value = 1
        self.pin = Mock()
        self.pin.verify.return_value = True
        self.pin.close.return_value = True
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(provider, "_released", return_value=True))
        self.stack.enter_context(patch.object(provider, "_ExactHard", return_value=self.native))
        self.stack.enter_context(patch.object(provider, "_ExactSoft", return_value=self.native))
        self.stack.enter_context(patch.object(provider, "ReadNative", return_value=Mock()))
        self.stack.enter_context(patch.object(provider, "ApplicationImage", return_value=self.pin))
        self.stack.enter_context(patch("desktop.scheduling.process_instance_transaction.topology_key", return_value=("t", (0, 1))))
        self.instance = provider.NativeProcessInstanceProvider(Mock(), allowed=lambda: True)
        # Only the positive fake-handle path uses synthetic admission flags;
        # the actual module gates remain unchanged and no native DLL is called.
        self.instance._leased = self.instance._coordinated = True

    def test_existing_hard_writer_bound_to_same_held_handles_and_prompt(self):
        wanted = replace(self.original, mask=1)
        self.native.snapshot.return_value = (3, 3, {})
        self.native.ask_affinity.return_value = True
        with patch.object(provider, "_full", return_value=self.original) as read:
            adapter = self.instance.open(self.expected, "affinity", self.original, wanted)
            self.assertIsNotNone(adapter)
            self.assertTrue(all(call.args[-1] == self.expected for call in read.call_args_list))
        self.assertEqual(self.native.open.call_args_list[0].args, (PROCESS_QUERY_AND_WAIT, False, 7))
        self.assertEqual(self.native.open.call_args_list[1].args, (manual._WRITE_ACCESS, False, 7))
        self.native.close.assert_called_once_with(44)
        row = {"pid": 7, "creation_time": str(self.expected.creation), "name": self.expected.application.path,
               "original": [0, 1], "requested": [0]}
        self.assertIsNone(self.instance.confirm("affinity", "apply", ({**row, "requested": [1]},)))
        self.native.ask_affinity.assert_not_called()
        self.assertTrue(self.instance.confirm("affinity", "apply", (row,)))
        label, phase, old, new = self.native.ask_affinity.call_args.args
        self.assertIn("PID 7", label)
        self.assertIn(str(self.expected.creation), label)
        self.assertEqual((phase, old, new), ("apply", 3, 1))
        self.native._set_mask.assert_not_called()
        self.assertTrue(adapter.close())
        self.assertEqual([call.args[0] for call in self.native.close.call_args_list], [44, 55])

    def test_restore_uses_dedicated_existing_soft_port_and_original_empty(self):
        last = replace(self.original, ids=(100,))
        record = _Record(self.expected, "cpu_sets", "arch", self.original, last)
        self.native.snapshot.return_value = (soft._State((100,), 3, {}, self.mapping), frozenset({100, 101}))
        self.native.confirm_sets.return_value = True
        with patch.object(provider, "_full", return_value=last):
            adapter = self.instance.open_restore(record)
        self.assertIsNotNone(adapter)
        self.assertEqual(adapter.port.original.ids, ())
        self.assertEqual(adapter.port.applied.ids, (100,))
        self.assertEqual(self.native.open.call_args_list[1].args, (soft._WRITE_ACCESS, False, 7))
        row = {"pid": 7, "creation_time": str(self.expected.creation), "name": self.expected.application.path,
               "original": [0], "requested": []}
        self.assertIsNone(self.instance.confirm("cpu_sets", "apply", (row,)))
        self.assertTrue(self.instance.confirm("cpu_sets", "restore", (row,)))
        self.assertEqual(self.native.confirm_sets.call_args.args[1:], ("restore", [0], []))
        self.native.write.assert_not_called()
        self.assertTrue(adapter.close())

    def test_no_change_opens_query_only_handle_and_cannot_dispatch(self):
        reader = provider.ReadNative.return_value
        reader._api.open.return_value = 88
        reader._api.close.return_value = 1
        with patch.object(provider, "_full", return_value=self.original):
            adapter = self.instance.open(self.expected, "affinity", self.original, self.original)
        self.assertIsNotNone(adapter)
        reader._api.open.assert_called_once_with(PROCESS_QUERY_AND_WAIT, False, 7)
        self.native.open.assert_not_called()
        self.assertFalse(adapter.dispatch(self.original))
        self.assertTrue(adapter.close())
        reader._api.close.assert_called_once_with(88)

    def test_identity_change_prevents_write_access_open(self):
        self.native.identity.return_value = (7, self.expected.creation + 1)
        wanted = replace(self.original, mask=1)
        with patch.object(provider, "_full", return_value=self.original):
            self.assertIsNone(self.instance.open(self.expected, "affinity", self.original, wanted))
        self.native.open.assert_called_once_with(PROCESS_QUERY_AND_WAIT, False, 7)
        self.native.close.assert_called_once_with(44)

    def test_failed_query_close_closes_writer_once_and_never_retries_numeric_handle(self):
        wanted = replace(self.original, mask=1)
        self.native.snapshot.return_value = (3, 3, {})
        self.native.close.side_effect = (0, 1)
        with patch.object(provider, "_full", return_value=self.original), \
             patch.object(manual, "_NATIVE_CLEANUP_UNCONFIRMED") as fault:
            fault.is_set.return_value = False
            with self.assertRaises(OSError):
                self.instance.open(self.expected, "affinity", self.original, wanted)
            fault.set.assert_called()
        self.assertEqual([call.args[0] for call in self.native.close.call_args_list], [44, 55])

    def test_protected_named_process_never_opened_even_with_forged_internal_identity(self):
        protected = replace(self.expected, application=replace(self.expected.application, path=r"c:\other\explorer.exe"))
        self.assertIsNone(self.instance.open(protected, "affinity", self.original, replace(self.original, mask=1)))
        self.native.open.assert_not_called()

    def test_exact_identity_rejects_different_user_session_and_pid_reuse(self):
        native = object.__new__(provider._ExactIdentity)
        native.expected = self.expected
        native.pid = Mock(return_value=7)
        native.wait = Mock(return_value=0x102)
        native.caller = Mock(return_value=SimpleNamespace(sid="sid", session=1))
        native.eligible = Mock(return_value=self.expected.application.path)
        def times(handle, created, *rest):
            created._obj.dwHighDateTime = self.expected.creation >> 32
            created._obj.dwLowDateTime = self.expected.creation & 0xFFFFFFFF
            return True
        native.times = Mock(side_effect=times)
        row = provider._row(self.expected)
        self.assertEqual(native.identity(44, row), (7, self.expected.creation))
        native.caller.return_value = SimpleNamespace(sid="other", session=1)
        self.assertIsNone(native.identity(44, row))
        native.caller.return_value = SimpleNamespace(sid="sid", session=2)
        self.assertIsNone(native.identity(44, row))
        native.caller.return_value = SimpleNamespace(sid="sid", session=1)
        native.pid.return_value = 8
        self.assertIsNone(native.identity(44, row))

    def test_lease_combines_existing_writer_slot_app_and_configuration_fence(self):
        lease = object.__new__(DesktopWriterLease)
        lease._lock = Lock()
        lease._handle = 123
        lease._machine = 124
        state = []
        @contextmanager
        def app_guard(*, scheduling):
            self.assertTrue(scheduling)
            self.assertTrue(lease._lock.locked())
            state.append("app-enter")
            try:
                yield True
            finally:
                state.append("app-exit")
        @contextmanager
        def coord():
            self.assertTrue(manual._NATIVE_ROUND.locked())
            state.append("coord-enter")
            try:
                yield
            finally:
                state.append("coord-exit")
        api = Mock()
        api._session_writer_lease = lease
        api._owned_rule_guard.side_effect = app_guard
        api._scheduling_policy_blocks_handoff.return_value = False
        api._process_group_store.return_value._coordinate_native_write.side_effect = coord
        instance = provider.NativeProcessInstanceProvider(api, allowed=lambda: True)
        with instance.lease(), instance.coordinate_lease():
            self.assertTrue(instance._locally_admitted("affinity"))
        self.assertEqual(state, ["app-enter", "coord-enter", "coord-exit", "app-exit"])
        self.assertFalse(manual._NATIVE_ROUND.locked())
        self.assertFalse(lease._lock.locked())
