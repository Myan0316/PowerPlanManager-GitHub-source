"""Only fake held ports; no native write gate is changed or native process opened."""
from contextlib import contextmanager
from dataclasses import replace
import unittest
from uuid import uuid4

import support
from core.scheduling.process_metrics import ApplicationObservation, InstanceObservation
from desktop.scheduling.process_instance_preview import OriginalSettings, _Receipt, _Target
from desktop.scheduling.process_instance_transaction import (
    ContextWitness, ProcessInstanceTransactions, WriteScope,
)


class FakePort:
    def __init__(self, provider, identity, mode):
        self.provider, self.identity, self.mode = provider, identity, mode
        self.reads = 0

    def observe(self):
        self.reads += 1
        self.provider.on_observe(self, self.reads)
        if self.identity in self.provider.unreadable:
            return None
        return self.provider.values.get(self.identity)

    def still_same(self):
        self.provider.fences.append(self.identity)
        self.provider.on_fence()
        return self.identity not in self.provider.bad_fence

    def dispatch(self, requested):
        p = self.provider
        assert p.leased and p.coordinated
        p.writes.append((self.identity, self.mode, requested))
        if self.identity in p.unknown:
            p.unreadable.add(self.identity)
            return False
        if self.mode == "affinity":
            requested = replace(requested, eligible=frozenset(key for n, key in requested.mapping
                                                              if requested.mask & (1 << n)))
        p.values[self.identity] = requested
        return True

    def close(self):
        assert self.provider.leased
        self.provider.closed.append(self.identity)
        return self.identity not in self.provider.bad_close


class FakeProvider:
    def __init__(self):
        self.leased = False
        self.coordinated = False
        self.values = {}
        self.writes, self.opened, self.closed, self.prompts = [], [], [], []
        self.unknown, self.unreadable, self.bad_close = set(), set(), set()
        self.on_prompt = lambda: True
        self.on_fence = lambda: None
        self.on_observe = lambda port, count: None
        self.fences, self.restore_opened = [], []
        self.bad_fence = set()
        self.bad_lease = False

    @contextmanager
    def lease(self):
        assert not self.leased
        self.leased = True
        try:
            yield
        finally:
            self.leased = False
            if self.bad_lease:
                raise OSError("lease release unconfirmed")

    @contextmanager
    def coordinate_lease(self):
        assert self.leased and not self.coordinated
        self.coordinated = True
        try:
            yield
        finally:
            self.coordinated = False

    def open(self, identity, mode, original, wanted):
        assert self.leased and self.coordinated
        self.opened.append(identity)
        return FakePort(self, identity, mode) if identity in self.values else None

    def open_restore(self, record):
        assert self.leased and self.coordinated
        self.restore_opened.append(record)
        return FakePort(self, record.identity, record.mode) if record.identity in self.values else None

    def confirm(self, mode, phase, rows):
        assert self.leased and self.coordinated
        self.prompts.append((mode, phase, rows))
        return self.on_prompt()


class ProcessInstanceTransactionTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.provider = FakeProvider()
        app = ApplicationObservation(r"c:\app\same.exe", "sid", 1)
        self.first, self.second = InstanceObservation(7, 123456789012345678, app), InstanceObservation(8, 2, app)
        self.state = OriginalSettings("t", 15, ((0, 100), (1, 101), (2, 102), (3, 103)),
                                      (), frozenset({100, 101, 102, 103}))
        self.provider.values = {self.first: self.state, self.second: self.state}
        self.context = ContextWitness("t", "arch", "revision", "members-v1",
                                      (("7:123456789012345678", "g"), ("8:2", "g")))
        self.allowed = True
        self.service = ProcessInstanceTransactions(provider=self.provider,
            current=lambda: self.context, clock=lambda: self.now,
            allowed=lambda: self.allowed, release=lambda mode: mode in ("affinity", "cpu_sets"))

    def scope(self, mode="affinity", selection=(0, 1), identities=None, purpose="selected"):
        identities = (self.first, self.second) if identities is None else identities
        targets = tuple(_Target(i, identity, self.provider.values[identity], selection)
                        for i, identity in enumerate(identities))
        receipt = _Receipt(self.now + 20, self.context.topology, self.context.revision,
                           mode, targets, len(targets))
        return WriteScope(uuid4().hex, receipt, self.context, purpose, "g" if purpose == "whole_group" else None,
                          tuple(f"{x.pid}:{x.creation}" for x in identities))

    def test_default_gate_blocks_before_lease_even_with_fake_provider(self):
        service = ProcessInstanceTransactions(provider=self.provider, current=lambda: self.context,
                                              allowed=lambda: True, clock=lambda: self.now)
        self.assertEqual(service.apply(self.scope())["reason"], "read_only")
        self.assertEqual(self.provider.opened, [])
        self.assertEqual(self.provider.writes, [])

    def test_batch_exact_reapply_and_first_confirmed_original_restored(self):
        scope = self.scope(purpose="whole_group")
        result = self.service.apply(scope)
        self.assertEqual(result["counts"]["verified"], 2)
        self.assertEqual([row["readback"] for row in result["targets"]], [[0, 1], [0, 1]])
        self.assertEqual(self.provider.opened, [self.first, self.second])
        self.assertEqual(self.provider.closed, [self.second, self.first])
        self.assertEqual(self.provider.prompts[0][0:2], ("affinity", "apply"))
        self.assertEqual([r["pid"] for r in self.provider.prompts[0][2]], [7, 8])
        self.assertEqual(self.service.apply(scope)["reason"], "preview_changed_or_expired")
        scope2 = self.scope(selection=(0,), identities=(self.first,))
        self.assertEqual(self.service.apply(scope2)["status"], "verified")
        self.context = replace(self.context, revision="after-delete", session_revision="after-delete", members=())
        restored = self.service.restore(self.first)
        self.assertEqual(restored["status"], "verified")
        self.assertEqual(restored["targets"][0]["readback"], [0, 1, 2, 3])
        self.assertEqual(self.provider.values[self.second].mask, 3)
        self.assertEqual(len(self.provider.restore_opened), 1)
        self.assertEqual(self.provider.restore_opened[0].original.mask, 15)
        self.assertEqual(self.provider.restore_opened[0].last.mask, 1)
        self.assertEqual(self.service.restore(self.first)["reason"], "restore_unavailable")
        self.assertTrue(all(mode == "affinity" for _, mode, _ in self.provider.writes))

    def test_cpu_sets_no_fallback_and_clear_original(self):
        result = self.service.apply(self.scope(mode="cpu_sets", identities=(self.first,)))
        self.assertEqual(result["targets"][0]["original"], [])
        self.assertEqual(result["targets"][0]["readback"], [0, 1])
        self.assertEqual(self.provider.values[self.first].mask, 15)
        restore = self.service.restore(self.first)
        self.assertEqual(restore["status"], "verified")
        self.assertEqual(restore["targets"][0]["readback"], [])
        self.assertTrue(all(mode == "cpu_sets" for _, mode, _ in self.provider.writes))
        self.assertEqual(self.provider.restore_opened[0].original.ids, ())

    def test_shared_context_changed_during_confirmation_blocks_entire_batch(self):
        def changed():
            self.context = replace(self.context, session_revision="members-v2")
            return True
        self.provider.on_prompt = changed
        result = self.service.apply(self.scope(purpose="whole_group"))
        self.assertEqual(result["status"], "not_applied")
        self.assertEqual(result["counts"]["skipped"], 2)
        self.assertEqual(self.provider.writes, [])
        self.assertEqual(set(self.provider.closed), {self.first, self.second})

    def test_individual_other_mode_changed_after_confirmation_is_skipped(self):
        def changed():
            self.provider.values[self.first] = replace(self.state, ids=(102,))
            return True
        self.provider.on_prompt = changed
        result = self.service.apply(self.scope())
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["targets"][0]["reason"], "instance_or_original_changed")
        self.assertEqual([x[0] for x in self.provider.writes], [self.second])

    def test_unknown_result_no_repeat_restore_or_other_mode(self):
        self.provider.unknown.add(self.first)
        scope = self.scope(mode="cpu_sets", identities=(self.first,))
        result = self.service.apply(scope)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["targets"][0]["reason"], "write_unconfirmed")
        self.provider.unreadable.clear()
        self.provider.unknown.clear()
        self.assertEqual(self.service.apply(self.scope(mode="cpu_sets", identities=(self.first,)))["status"], "not_applied")
        self.assertEqual(self.service.apply(self.scope(mode="affinity", identities=(self.first,)))["status"], "not_applied")
        self.assertEqual(self.service.restore(self.first)["reason"], "restore_unavailable")
        self.assertEqual(len(self.provider.writes), 1)

    def test_restore_conflict_and_expired_local_confirmation(self):
        self.service.apply(self.scope(identities=(self.first,)))
        prior = self.provider.values[self.first]
        self.provider.values[self.first] = replace(prior, mask=1, eligible=frozenset({100}))
        self.assertEqual(self.service.restore(self.first)["status"], "not_applied")
        self.provider.values[self.first] = prior
        def expired():
            self.now += 31
            return True
        self.provider.on_prompt = expired
        self.assertEqual(self.service.restore(self.first)["status"], "not_applied")
        self.assertEqual(len(self.provider.writes), 1)

    def test_cleanup_unknown_blocks_new_round_including_cancelled_confirmation(self):
        self.provider.on_prompt = lambda: False
        self.provider.bad_close.add(self.first)
        result = self.service.apply(self.scope(identities=(self.first,)))
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["counts"]["unknown"], 1)
        self.assertEqual(result["targets"][0]["reason"], "cleanup_unconfirmed")
        self.assertEqual(self.service.apply(self.scope())["reason"], "cleanup_unconfirmed")
        self.assertEqual(self.provider.writes, [])

    def test_round_release_failure_downgrades_verified_mutation(self):
        self.provider.bad_lease = True
        result = self.service.apply(self.scope(identities=(self.first,)))
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["targets"][0]["reason"], "round_unconfirmed")
        self.assertEqual(len(self.provider.writes), 1)
        self.assertEqual(self.service.apply(self.scope())["reason"], "cleanup_unconfirmed")

    def test_zero_or_omitted_group_targets_never_report_success(self):
        omitted = self.scope(identities=(self.first,), purpose="whole_group")
        empty = self.scope(identities=())
        self.assertEqual(self.service.apply(omitted)["status"], "blocked")
        self.assertEqual(self.service.apply(empty)["status"], "blocked")
        self.assertEqual(self.provider.opened, [])

    def test_revision_changes_during_final_observe_prevent_dispatch(self):
        def mutate(port, count):
            if count == 3:
                self.context = replace(self.context, session_revision=" changed at final read")
        self.provider.on_observe = mutate
        result = self.service.apply(self.scope(identities=(self.first,)))
        self.assertEqual(result["status"], "not_applied")
        self.assertEqual(result["targets"][0]["reason"], "shared_context_changed")
        self.assertEqual(self.provider.writes, [])

    def test_architecture_changes_during_final_restore_observe_prevent_dispatch(self):
        self.service.apply(self.scope(identities=(self.first,)))
        def mutate(port, count):
            if count == 3:
                self.context = replace(self.context, architecture="changed at final restore read")
        self.provider.on_observe = mutate
        result = self.service.restore(self.first)
        self.assertEqual(result["status"], "not_applied")
        self.assertEqual(len(self.provider.writes), 1)

    def test_selected_group_subset_and_final_identity_fence(self):
        self.context = replace(self.context, members=(("8:2", "g"),))
        scoped = replace(self.scope(identities=(self.first,)), group_id="g")
        self.assertEqual(self.service.apply(scoped)["status"], "blocked")
        self.assertEqual(self.provider.opened, [])
        self.provider.bad_fence.add(self.second)
        valid = replace(self.scope(identities=(self.second,)), group_id="g")
        self.assertEqual(self.service.apply(valid)["status"], "not_applied")
        self.assertEqual(self.provider.fences, [self.second])
        self.assertEqual(self.provider.writes, [])

    def test_host_scope_revoked_during_held_fence_blocks_apply_and_restore(self):
        def revoke():
            self.allowed = False
        self.provider.on_fence = revoke
        blocked = self.service.apply(self.scope(identities=(self.first,)))
        self.assertEqual(blocked["status"], "not_applied")
        self.assertEqual(self.provider.writes, [])
        self.allowed = True
        self.provider.on_fence = lambda: None
        self.assertEqual(self.service.apply(self.scope(identities=(self.first,)))["status"], "verified")
        self.provider.on_fence = revoke
        blocked = self.service.restore(self.first)
        self.assertEqual(blocked["status"], "not_applied")
        self.assertEqual(len(self.provider.writes), 1)

    def test_restore_candidate_rechecks_first_last_current_without_dispatch(self):
        self.service.apply(self.scope(identities=(self.first,)))
        self.service.apply(self.scope(selection=(0,), identities=(self.first,)))
        candidate = self.service.restore_candidate(self.first, lambda identity: self.provider.values[identity])
        self.assertEqual(candidate["status"], "ready")
        self.assertTrue(candidate["write_available"])
        self.assertEqual(candidate["first_original"], [0, 1, 2, 3])
        self.assertEqual(candidate["last_verified"], [0])
        self.assertEqual(candidate["current"], [0])
        self.provider.values[self.first] = replace(self.state, mask=3)
        candidate = self.service.restore_candidate(self.first, lambda identity: self.provider.values[identity])
        self.assertEqual(candidate["status"], "blocked")
        self.assertFalse(candidate["write_available"])
        self.assertEqual(len(self.provider.writes), 2)

    def test_unknown_candidate_may_read_state_but_never_admits_restore(self):
        self.provider.unknown.add(self.first)
        self.service.apply(self.scope(identities=(self.first,)))
        candidate = self.service.restore_candidate(self.first, lambda identity: self.provider.values[identity])
        self.assertEqual(candidate["status"], "unknown")
        self.assertEqual(candidate["current"], [0, 1, 2, 3])
        self.assertIsNone(candidate["last_verified"])
        self.assertFalse(candidate["write_available"])
        self.assertEqual(len(self.provider.writes), 1)

    def test_uncertain_recheck_coincident_request_remains_fenced_even_if_release_revoked(self):
        self.provider.unknown.add(self.first)
        result = self.service.apply(self.scope(identities=(self.first,)))
        self.assertEqual(result["status"], "unknown")
        observed = replace(self.state, mask=3, eligible=frozenset({100, 101}))
        self.service._release = lambda mode: False
        checked = self.service.recheck_unknown(self.first, lambda _: observed, lambda: True)
        self.assertEqual(checked["status"], "unknown")
        self.assertEqual(checked["first_original"], [0, 1, 2, 3])
        self.assertEqual(checked["requested"], [0, 1])
        self.assertEqual(checked["current"], [0, 1])
        self.assertEqual(checked["current_status"], "available")
        self.assertFalse(checked["write_available"])
        self.assertFalse(checked["restore_available"])
        self.assertEqual(self.service.restore(self.first)["reason"], "restore_unavailable")
        self.service._release = lambda mode: True
        self.provider.values[self.first] = observed
        self.provider.unreadable.clear()
        self.assertEqual(self.service.apply(self.scope(selection=(0,), identities=(self.first,)))["status"], "not_applied")
        self.assertEqual(len(self.provider.writes), 1)

    def test_recheck_reports_unavailable_or_topology_change_and_lost_scope(self):
        self.provider.unknown.add(self.first)
        self.service.apply(self.scope(identities=(self.first,)))
        missing = self.service.recheck_unknown(self.first, lambda _: None, lambda: True)
        self.assertEqual(missing["current_status"], "unavailable")
        changed = self.service.recheck_unknown(self.first, lambda _: replace(self.state, topology="other"), lambda: True)
        self.assertEqual(changed["current_status"], "topology_changed")
        self.assertIsNone(changed["current"])
        def lose_scope(_):
            self.allowed = False
            return self.state
        blocked = self.service.recheck_unknown(self.first, lose_scope, lambda: self.allowed)
        self.assertEqual(blocked["status"], "blocked")
        self.assertNotIn("first_original", blocked)

    def test_restore_record_survives_confirmed_readback_with_unconfirmed_cleanup(self):
        self.service.apply(self.scope(identities=(self.first,)))
        self.provider.bad_close.add(self.first)
        result = self.service.restore(self.first)
        self.assertEqual(result["status"], "unknown")
        def no_native(_):
            self.fail("uncertain cleanup forbids acquiring another handle")
        checked = self.service.recheck_unknown(self.first, no_native, lambda: True)
        self.assertEqual(checked["status"], "unknown")
        self.assertEqual(checked["current_status"], "cleanup_unconfirmed")
        self.assertEqual(checked["requested"], [0, 1, 2, 3])
        self.assertEqual(len(self.provider.writes), 2)


class ExistingPortAdaptationTests(unittest.TestCase):
    def setUp(self):
        from desktop.scheduling.process_instance_transaction import ExistingHeldWriter, _Record
        self.Writer, self.Record = ExistingHeldWriter, _Record
        self.identity = InstanceObservation(7, 9, ApplicationObservation(r"c:\a.exe", "s", 1))
        self.mapping = ((0, 100), (1, 101))
        self.settings = OriginalSettings("t", 3, self.mapping, (), frozenset((100, 101)))

    def test_missing_observation_never_subscripts_or_reports_native_state(self):
        from unittest.mock import Mock
        from desktop.scheduling import local_manual_affinity
        port = object.__new__(local_manual_affinity._HeldAffinity)
        port._identity = (7, 9)
        port._handle = 44
        port.observe = Mock(return_value=None)
        reader = Mock(return_value=self.settings)
        adapter = self.Writer(port, self.identity, "affinity", reader)
        self.assertIsNone(adapter.observe())
        reader.assert_not_called()
        port.observe.side_effect = ((3, 3, {}), None)
        self.assertIsNone(adapter.observe())

    def test_dedicated_restore_adapter_is_only_mocked_original_dispatch_route(self):
        from unittest.mock import Mock, patch
        from desktop.scheduling import local_manual_affinity, local_manual_cpu_sets
        from desktop.scheduling.process_instance_transaction import ExistingHeldRestorer
        module = "desktop.scheduling.process_instance_transaction"
        for mode, cls in (("affinity", local_manual_affinity._HeldAffinity),
                          ("cpu_sets", local_manual_cpu_sets._HeldSets)):
            with self.subTest(mode=mode):
                port = object.__new__(cls)
                port._identity = (7, 9)
                port.set_value = Mock(return_value=True)
                if mode == "affinity":
                    last = replace(self.settings, mask=1, eligible=frozenset((100,)))
                    port.original, port.applied = (3, 3, {}), (1, 3, {})
                else:
                    last = replace(self.settings, ids=(100,))
                    port.original = local_manual_cpu_sets._State((), 3, {}, self.mapping)
                    port.applied = local_manual_cpu_sets._State((100,), 3, {}, self.mapping)
                record = self.Record(self.identity, mode, "arch", self.settings, last)
                # Only fake setters are reachable, no actual enable flag is changed.
                with patch(module + "._released", return_value=True), patch(module + ".topology_key", return_value=("t", (0, 1))):
                    apply = self.Writer(port, self.identity, mode, Mock())
                    self.assertFalse(apply.dispatch(self.settings))
                    port.set_value.assert_not_called()
                    self.assertTrue(apply.dispatch(last))
                    port.set_value.assert_called_once_with(port.applied)
                    port.set_value.reset_mock()
                    undo = ExistingHeldRestorer(port, record, Mock())
                    self.assertFalse(undo.dispatch(last))
                    port.set_value.assert_not_called()
                    self.assertTrue(undo.dispatch(self.settings))
                    port.set_value.assert_called_once_with(port.original)
                    with self.assertRaises(ValueError):
                        ExistingHeldRestorer(port, replace(record, last=None), Mock())
