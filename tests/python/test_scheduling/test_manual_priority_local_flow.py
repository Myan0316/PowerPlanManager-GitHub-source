"""Desktop selection, native-confirmation contract and redacted reply on injected ports."""
import unittest
from unittest.mock import Mock, call, patch

import support  # noqa: F401
from core.scheduling.process_priority import Priority, ProcessIdentity
from desktop.scheduling.app_priority_inspector import PriorityInspector
from desktop.scheduling import local_manual_priority as manual

ROWS = [(80, 403, 501, "app.exe", "First"), (81, 404, 502, "app.exe", "Second")]
NORMAL, BELOW = Priority.NORMAL, Priority.BELOW_NORMAL


class _Port:
    def __init__(self):
        self.priority = NORMAL
        self.confirm = Mock(return_value=True)
        self.set_value = Mock(side_effect=self._set)
        self.close = Mock(return_value=True)

    def observe(self):
        return self.priority

    def _set(self, value):
        self.priority = value
        return True


class ManualPriorityLocalFlowTests(unittest.TestCase):
    def setUp(self):
        self.now, self.visible, self.scope = 10.0, True, object()
        self.allowed = lambda: self.visible
        self.query = Mock()
        self.query.open.side_effect = lambda flags, inherit, pid: pid + 100
        self.query.identity.side_effect = lambda handle, row: (row[2], 1234) if handle == row[2] + 100 else None
        self.query.priority.return_value = 0x20
        self.query.close.return_value = 1
        self.inspect = PriorityInspector(native=lambda: self.query, enumerate_windows=lambda **kwargs: ROWS,
                                         clock=lambda: self.now, make_timer=Mock())
        self.port, self.open = _Port(), Mock(side_effect=self._round)
        self.patch = patch.multiple(manual, _ENABLE_MANUAL_PRIORITY=True,
                                    _prepare_native_round=self.open, _NATIVE_CLEANUP_UNCONFIRMED=Mock())
        self.patch.start()
        manual._NATIVE_CLEANUP_UNCONFIRMED.is_set.return_value = False
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.inspect.close)

    def _round(self, handle, row, identity, allowed):
        self.assertEqual((handle, row, identity), (601, ROWS[0], ProcessIdentity(501, 1234)))
        return manual._ManualRound(self.port, allowed, clock=lambda: self.now, timer=Mock())

    def scan(self):
        ticket = self.inspect.prepare(allowed=self.allowed)["ticket"]
        return self.inspect.refresh(ticket, scope=self.scope, allowed=self.allowed)

    def act(self, view, index=0, restore=False):
        return self.inspect.change_manual(view, index, restore=restore, scope=self.scope, allowed=self.allowed)

    def test_default_only_read_and_never_calls_manual_factory(self):
        with patch.object(manual, "_ENABLE_MANUAL_PRIORITY", False):
            result = self.scan()
            self.assertEqual(result["manual_priority"], "read_only")
            self.assertEqual(self.act(result["view"]), {"status":"read_only"})
            self.assertEqual(self.inspect.observe(result["view"], 0, scope=self.scope),
                             {"status":"available", "priority":"normal"})
        self.open.assert_not_called()
        self.port.confirm.assert_not_called()

    def test_one_same_window_round_two_confirmations_and_readback(self):
        result = self.scan()
        self.assertEqual(result["manual_priority"], "local_confirmation")
        view = result["view"]
        self.assertEqual(self.act(view, restore=True), {"status":"unavailable"})
        self.assertEqual(self.act(view), {"status":"applied"})
        self.assertIs(self.port.priority, BELOW)
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.assertEqual(self.act(view, 1, restore=True), {"status":"unavailable"})
        self.assertEqual(self.act(view, restore=True), {"status":"restored"})
        self.assertIs(self.port.priority, NORMAL)
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.assertEqual(self.port.set_value.call_args_list, [call(BELOW), call(NORMAL)])
        self.assertEqual(self.port.confirm.call_args_list, [call("apply"), call("restore")])
        self.open.assert_called_once()
        self.port.close.assert_called_once()

    def test_stale_view_scope_and_nonindex_input_do_not_admit(self):
        view = self.scan()["view"]
        for bad in ({"pid":501}, True, -1, 501, "0"):
            self.assertEqual(self.act(view, bad), {"status":"unavailable"})
        self.assertEqual(self.inspect.change_manual(view, 0, restore=False, scope=object()), {"status":"unavailable"})
        self.assertEqual(self.act("old"), {"status":"unavailable"})
        self.visible = False
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.open.assert_not_called()

    def test_known_cancel_can_choose_again_but_no_auto_write(self):
        view = self.scan()["view"]
        self.port.confirm.side_effect = [False, True, False]
        self.assertEqual(self.act(view), {"status":"cancelled"})
        self.port.set_value.assert_not_called()
        self.assertEqual(self.act(view), {"status":"applied"})
        self.assertEqual(self.act(view, restore=True), {"status":"cancelled"})
        self.assertEqual(self.inspect.abandon_manual(view, 0, scope=self.scope), {"status":"closed"})
        self.assertEqual(self.act(view, restore=True), {"status":"unavailable"})
        self.port.set_value.assert_called_once_with(BELOW)
        self.port.close.assert_called_once()

    def test_change_selection_requires_release_but_a_different_process_stays_eligible(self):
        view = self.scan()["view"]
        first = self.port
        second = _Port()
        self.assertEqual(self.act(view, 0), {"status":"applied"})
        self.assertEqual(self.act(view, 1), {"status":"unavailable"})
        self.assertEqual(self.inspect.abandon_manual(view, 0, scope=self.scope), {"status":"closed"})
        def second_round(handle, row, identity, allowed):
            self.assertEqual((handle, row, identity), (602, ROWS[1], ProcessIdentity(502, 1234)))
            return manual._ManualRound(second, allowed, clock=lambda: self.now, timer=Mock())
        self.open.side_effect = second_round
        self.assertEqual(self.act(view, 1), {"status":"applied"})
        self.assertEqual(self.act(view, 1, restore=True), {"status":"restored"})
        first.set_value.assert_called_once_with(BELOW)
        self.assertEqual(second.set_value.call_args_list, [call(BELOW), call(NORMAL)])
        self.assertEqual(self.act(view, 0), {"status":"unavailable"})

    def test_observed_external_change_blocks_restore_and_no_reopen_same_view(self):
        view = self.scan()["view"]
        self.assertEqual(self.act(view), {"status":"applied"})
        self.port.priority = NORMAL
        self.assertEqual(self.act(view, restore=True), {"status":"changed_or_unavailable"})
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.port.set_value.assert_called_once_with(BELOW)

    def test_close_or_expiry_during_native_confirmation_releases_without_dispatch(self):
        for reason in ("close", "deadline"):
            with self.subTest(reason=reason):
                self.port = _Port()
                view = self.scan()["view"]
                def confirm(phase):
                    if reason == "close":
                        self.inspect.close(view)
                    else:
                        self.now += 60
                    return True
                self.port.confirm.side_effect = confirm
                self.assertEqual(self.act(view), {"status":"unavailable"})
                self.port.set_value.assert_not_called()
                self.port.close.assert_called_once()

    def test_uncertain_write_or_cleanup_blocks_more_manual_actions_but_not_reads(self):
        view = self.scan()["view"]
        self.port.set_value.return_value = False
        self.port.set_value.side_effect = None
        self.port.close.return_value = False
        self.assertEqual(self.act(view), {"status":"write_cleanup_unconfirmed"})
        result = self.scan()
        self.assertEqual(result["manual_priority"], "restart_required")
        self.assertEqual(self.act(result["view"]), {"status":"restart_required"})
        self.assertEqual(self.inspect.observe(result["view"], 0, scope=self.scope),
                         {"status":"available", "priority":"normal"})
        self.open.assert_called_once()
        self.port.set_value.assert_called_once_with(BELOW)


class ManualAffinityLocalFlowTests(unittest.TestCase):
    original = (1 << 63) | 5
    subset = (1 << 63) | 1

    def setUp(self):
        from threading import Event, Lock
        from desktop.scheduling import local_manual_affinity as affinity

        self.scope = object()
        self.visible = True
        self.now = 1.0
        self.allowed = lambda: self.visible
        self.query = Mock()
        self.query.open.side_effect = lambda flags, inherit, pid: pid + 100
        self.query.identity.side_effect = lambda handle, row: (row[2], 1234) if handle == row[2] + 100 else None
        self.query.close.return_value = 1
        self.inspect = PriorityInspector(native=lambda: self.query, enumerate_windows=lambda **kwargs: ROWS,
                                         clock=lambda: self.now, make_timer=Mock())
        self.native = Mock()
        self.caller = object()
        self.path = "C:\\apps\\app.exe"
        self.current = self.original
        self.topology = {"group": [0, 2, 63]}
        self.native.caller.return_value = self.caller
        self.native.identity.return_value = (501, 1234)
        self.native.eligible.return_value = self.path
        self.native.open.return_value = 1001
        self.native.close.return_value = 1
        self.native.ask_affinity.return_value = True
        self.native.snapshot.side_effect = lambda _: (self.current, self.original, dict(self.topology))
        self.native._set_mask.side_effect = self.set_mask
        self.affinity = affinity
        self.patch = patch.multiple(affinity, _ENABLE_MANUAL_AFFINITY=True, _Native=lambda: self.native)
        self.shared = patch.multiple(manual, _NATIVE_CLEANUP_UNCONFIRMED=Event(), _NATIVE_ROUND=Lock(), Timer=Mock())
        self.patch.start()
        self.shared.start()
        self.addCleanup(self.shared.stop)
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.inspect.close)
        self.view = self.scan()["view"]

    def set_mask(self, handle, value):
        self.assertEqual(handle, 1001)
        self.current = value
        return 1

    def scan(self):
        return self.inspect.refresh(self.inspect.prepare(allowed=self.allowed)["ticket"],
                                    scope=self.scope, allowed=self.allowed)

    def act(self, selected=(0, 63), restore=False, original=(0, 2, 63)):
        return self.inspect.change_affinity(self.view, 0, restore=restore,
                                            original=list(original), selected=list(selected),
                                            scope=self.scope, allowed=self.allowed)

    def test_product_gate_and_exact_one_process_mask_round_trip(self):
        with patch.object(self.affinity, "_ENABLE_MANUAL_AFFINITY", False):
            self.assertEqual(self.scan()["manual_hard_affinity"], "read_only")
            self.assertEqual(self.act(), {"status": "read_only"})
        self.native.open.assert_not_called()
        self.view = self.scan()["view"]
        self.assertEqual(self.act(restore=True), {"status": "unavailable"})
        self.assertEqual(self.act(), {"status": "applied"})
        self.assertEqual(self.act(), {"status": "unavailable"})
        self.assertEqual(self.act(restore=True), {"status": "restored"})
        self.native.open.assert_called_once_with(manual._WRITE_ACCESS, False, 501)
        self.assertEqual(self.native.ask_affinity.call_args_list, [
            call(self.path, "apply", self.original, self.subset), call(self.path, "restore", self.subset, self.original),
        ])
        self.assertEqual(self.native._set_mask.call_args_list, [call(1001, self.subset), call(1001, self.original)])
        self.native.close.assert_called_once_with(1001)

    def test_preset_topology_rechecked_before_opening_writer(self):
        from core.scheduling import cpu_topology
        from core.scheduling.scheduling_presets import topology_key

        numbers = [0, 2, 63]
        self.topology = cpu_topology._response(groups=[{"group_id": 0, "logical_processor_count": 3,
                                                        "processor_numbers": numbers}],
                                              cores=[{"smt": False, "efficiency_class": 0}])
        verified = topology_key(self.topology)[0]
        arguments = {"restore": False, "original": numbers, "selected": [0, 63],
                     "scope": self.scope, "allowed": self.allowed}
        self.topology["cores"][0]["efficiency_class"] = 1
        stale = self.inspect.change_affinity(self.view, 0, expected_topology=verified, **arguments)
        self.assertEqual(stale, {"status": "unavailable"})
        self.native.open.assert_not_called()
        self.native.ask_affinity.assert_not_called()
        self.native._set_mask.assert_not_called()
        loaded = self.inspect.change_affinity(self.view, 0, expected_topology=topology_key(self.topology)[0],
                                               **arguments)
        self.assertEqual(loaded, {"status": "applied"})
        self.native._set_mask.assert_called_once_with(1001, self.subset)

    def test_bound_rule_pins_image_and_rejects_changed_proof_before_dispatch(self):
        from desktop.scheduling import scheduling_application_identity as binding

        pinned = Mock(fingerprint="b" * 64)
        pinned.close.return_value = True
        args = {"restore": False, "original": [0, 2, 63], "selected": [0, 63],
                "scope": self.scope, "allowed": self.allowed}
        with patch.object(binding, "ApplicationImage", return_value=pinned) as open_image:
            case = self.inspect.change_affinity(self.view, 0, expected_image="a" * 64, **args)
            self.assertEqual(case, {"status": "unavailable"})
            self.native.open.assert_not_called()
            self.native.ask_affinity.assert_not_called()
            pinned.close.assert_called_once()

            pinned.reset_mock()
            pinned.verify.side_effect = [True, True, False]
            case = self.inspect.change_affinity(self.view, 0, expected_image="b" * 64, **args)
            self.assertEqual(case, {"status": "changed_or_unavailable"})
            self.assertEqual(open_image.call_args.args[1:], (601, self.path))
            self.native.ask_affinity.assert_called_once()
            self.native._set_mask.assert_not_called()
            pinned.close.assert_called_once()
            self.native.close.assert_called_once_with(1001)

    def test_bound_rule_mutated_while_native_confirmation_open_blocks_apply_not_restore(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from core.scheduling import cpu_topology
        from core.scheduling.scheduling_presets import SchedulingPresetStore, topology_key
        from desktop.scheduling import local_scheduling_presets as presets
        from desktop.scheduling import scheduling_application_identity as binding

        numbers = [0, 2, 63]
        self.topology = cpu_topology._response(groups=[{"group_id": 0, "logical_processor_count": 3,
                                                        "processor_numbers": numbers}])
        evidence = {"status": "available", "app": "app.exe", "priority": "normal", "allowed": numbers,
                    "topology": topology_key(self.topology)[0], "executable": "b" * 64, "native_path": self.path}
        owner = SimpleNamespace(_priority_inspector=self.inspect,
                                _priority_view_gate=lambda: (self.scope, self.allowed))
        pinned = Mock(fingerprint=evidence["executable"])
        pinned.verify.return_value = pinned.close.return_value = True
        row = {"id": "a" * 32, "name": "调度", "kind": "affinity", "processors": [0, 63],
               "app": evidence["app"], "topology": evidence["topology"], "executable": evidence["executable"]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "PowerPlanManager"
            original, other = SchedulingPresetStore(path), SchedulingPresetStore(path)
            session = presets.SchedulingPresets(owner, store=lambda: original, ordinary=lambda: True)
            created = original.save(None, [row], publish_guard=nullcontext)
            proof = {"id": row["id"], "revision": created["revision"]}

            def unbind(*_):
                # Another instance can commit while the actual round waits
                # for its native confirmation call to return.
                raw, items = other.read()
                del items[0]["executable"]
                other.save(raw, items, publish_guard=nullcontext)
                return True

            def apply():
                topology, image, guard = session.affinity_source(self.view, 0, numbers, [0, 63], proof)
                return self.inspect.change_affinity(self.view, 0, restore=False, original=numbers,
                    selected=[0, 63], expected_topology=topology, expected_image=image, apply_guard=guard,
                    scope=self.scope, allowed=self.allowed)

            with (patch.object(binding, "ApplicationImage", return_value=pinned),
                  patch.object(self.inspect, "observe_scheduling_preset_target", return_value=evidence)):
                self.native.ask_affinity.side_effect = unbind
                result = apply()
                self.assertEqual(result, {"status": "changed_or_unavailable"})
                self.native.ask_affinity.assert_called_once()
                self.native._set_mask.assert_not_called()
                self.native.close.assert_called_once_with(1001)
                pinned.close.assert_called_once()

                # A fresh review of a newly bound row can still dispatch.
                self.view = self.scan()["view"]
                revised = other.save(other.read()[0], [{**row, "name": "重新绑定"}],
                                     publish_guard=nullcontext)
                proof["revision"] = revised["revision"]
                self.native.ask_affinity.side_effect = None
                result = apply()
                self.assertEqual(result, {"status": "applied"})
                other.save(other.read()[0], [], publish_guard=nullcontext)
                result = self.act(restore=True)
                self.assertEqual(result, {"status": "restored"})
                self.assertEqual(self.native._set_mask.call_args_list,
                                 [call(1001, self.subset), call(1001, self.original)])

    def test_exact_bound_policy_auto_applies_again_after_exit_and_recovers_held_process(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Lock
        from types import SimpleNamespace

        from core.scheduling import cpu_topology
        from core.scheduling.scheduling_presets import SchedulingPresetStore, topology_key
        from desktop.scheduling import bound_affinity_policy as policy
        from desktop.scheduling import local_scheduling_presets as presets
        from desktop.scheduling import scheduling_application_identity as binding

        numbers = [0, 2, 63]
        self.topology = cpu_topology._response(groups=[{"group_id": 0, "logical_processor_count": 3,
                                                        "processor_numbers": numbers}])
        evidence = {"status": "available", "app": "app.exe", "priority": "normal", "allowed": numbers,
                    "topology": topology_key(self.topology)[0], "executable": "b" * 64, "native_path": self.path}
        switcher = Mock()
        switcher.auxiliary_available.return_value = True
        confirm = Mock(return_value=True)
        scope_events = Mock(return_value=False)
        owner = SimpleNamespace(_priority_inspector=self.inspect, _switcher=switcher,
                                _tray=SimpleNamespace(scheduling_scope_observed=scope_events),
                                _priority_view_gate=lambda: (self.scope, self.allowed),
                                _priority_visible=self.allowed, _local_rule_requires_stop=lambda: False,
                                _session_writer_lease=SimpleNamespace(machine_wide=True, operation=lambda: nullcontext(True)),
                                _owned_rule_guard=lambda **kw: nullcontext(True),
                                _desktop_visibility_lock=Lock(), _native_rule_session_confirmation=confirm)
        pinned = Mock(fingerprint=evidence["executable"])
        pinned.verify.return_value = pinned.close.return_value = True
        row = {"id": "a" * 32, "name": "自动调度", "kind": "affinity", "processors": [0, 63],
               "app": evidence["app"], "topology": evidence["topology"], "executable": evidence["executable"]}
        windows = []
        controller = policy.BoundAffinityPolicy(owner, clock=lambda: self.now, enumerate_windows=lambda **kw: windows[:])
        self.addCleanup(controller.close)
        self.native.identity.side_effect = lambda handle, row: (row[2], 1234)
        self.native.open.side_effect = lambda flags, inherit, pid: 1001 if flags == manual._WRITE_ACCESS else pid + 100
        self.native.wait.return_value = 0x102
        with TemporaryDirectory() as directory:
            store = SchedulingPresetStore(Path(directory) / "PowerPlanManager")
            session = presets.SchedulingPresets(owner, store=lambda: store, ordinary=lambda: True)
            revision = store.save(None, [row], publish_guard=nullcontext)["revision"]
            with (patch.object(policy, "_ENABLE_POLICY", True),
                  patch.object(policy, "SchedulingPresets", return_value=session),
                  patch.object(self.inspect, "observe_scheduling_preset_target", return_value=evidence),
                  patch.object(policy, "observe_selected_application", return_value=(evidence["executable"], self.path)) as proof,
                  patch.object(binding, "ApplicationImage", return_value=pinned)):
                with patch.object(policy, "_ENABLE_POLICY", False):
                    self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "unavailable")
                # Missing native lock/suspend event coverage is not a usable
                # session, even when every other product gate is enabled.
                self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "unavailable")
                confirm.assert_not_called()
                scope_events.return_value = True
                self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "waiting")
                confirm.assert_called_once()
                switcher.start.assert_called_once()
                self.native._set_mask.assert_not_called()
                controller.tick()
                windows.extend(ROWS)
                controller.tick()
                self.assertEqual(controller.status()["status"], "ambiguous")
                self.native._set_mask.assert_not_called()
                windows[:] = [ROWS[0]]
                proof.return_value = ("c" * 64, self.path)
                controller.tick()
                self.assertEqual(controller.status()["status"], "different_application")
                self.native._set_mask.assert_not_called()

                # A later exact matching instance is automatically handled
                # by the shared native writer, without any renderer request.
                windows[:] = [ROWS[1]]
                proof.return_value = (evidence["executable"], self.path)
                controller.tick()
                self.assertEqual(controller.status()["status"], "applied")
                self.assertTrue(manual._NATIVE_ROUND.locked())
                self.native._set_mask.assert_called_once_with(1001, self.subset)
                self.native.ask_affinity.assert_not_called()
                controller.tick()
                self.native._set_mask.assert_called_once()

                windows.clear()
                self.native.wait.return_value = 0
                controller.tick()
                self.assertEqual(controller.status()["status"], "waiting")
                self.assertFalse(manual._NATIVE_ROUND.locked())

                self.native.wait.return_value = 0x102
                self.current = self.original
                windows[:] = [ROWS[0]]
                controller.tick()
                self.assertEqual(controller.status()["status"], "applied")
                store.save(store.read()[0], [], publish_guard=nullcontext)
                controller.tick()
                self.assertEqual(controller.status()["status"], "source_changed")
                self.assertEqual(controller.stop(True)["status"], "restored")
                self.assertEqual(self.native._set_mask.call_args_list,
                                 [call(1001, self.subset), call(1001, self.subset), call(1001, self.original)])
                self.native.ask_affinity.assert_called_once()
                self.assertFalse(manual._NATIVE_ROUND.locked())

                # A later external mask override must not be fought by the
                # policy, and its old restore value must not be forced back.
                revision = store.save(store.read()[0], [row], publish_guard=nullcontext)["revision"]
                self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "waiting")
                controller.tick()
                self.assertEqual(controller.status()["status"], "applied")
                self.current = 4
                controller.tick()
                self.assertEqual(controller.status()["status"], "changed_or_unavailable")
                self.assertFalse(controller.active)
                controller.tick()
                self.assertEqual(self.native._set_mask.call_count, 4)
                self.assertEqual(self.current, 4)
                self.assertFalse(manual._NATIVE_ROUND.locked())

                # Revoke while the worker owns the visibility guard and is
                # doing the actual final native port observation. A fast
                # lock/unlock cannot preserve the old grant.
                self.current = self.original
                self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "waiting")
                def revoke_during_final_read(_):
                    if self.native.snapshot.call_count == snapshot_start + 5:
                        self.assertTrue(owner._desktop_visibility_lock.locked())
                        controller.revoke()
                    return (self.current, self.original, dict(self.topology))
                snapshot_start = self.native.snapshot.call_count
                self.native.snapshot.side_effect = revoke_during_final_read
                controller.tick()
                self.assertEqual(self.native._set_mask.call_count, 4)
                self.assertFalse(controller.active)
                self.assertFalse(manual._NATIVE_ROUND.locked())

                # Another matching window appears during the final slow
                # process/image/topology proof, after first discovery.
                self.assertEqual(controller.enable(self.view, 0, row["id"], revision)["status"], "waiting")
                def duplicate_during_final_read(_):
                    if self.native.snapshot.call_count == snapshot_start + 5:
                        windows.append(ROWS[1])
                    return (self.current, self.original, dict(self.topology))
                snapshot_start = self.native.snapshot.call_count
                self.native.snapshot.side_effect = duplicate_during_final_read
                controller.tick()
                self.assertEqual(controller.status()["status"], "changed_or_unavailable")
                self.assertEqual(self.native._set_mask.call_count, 4)
                self.assertFalse(controller.active)
                self.assertFalse(manual._NATIVE_ROUND.locked())

    def test_group_native_owner_holds_slot_until_every_member_drains(self):
        from contextlib import nullcontext
        from core.scheduling import cpu_topology
        from core.scheduling.scheduling_presets import topology_key
        from desktop.scheduling.affinity_session_owner import AffinitySessionOwner
        from desktop.scheduling import scheduling_application_identity as binding

        nums = [0, 2, 63]
        self.topology = cpu_topology._response(groups=[{"group_id": 0, "logical_processor_count": 3,
                                                        "processor_numbers": nums}])
        self.native.identity.side_effect = lambda _, row: (row[2], 1234)
        self.native.open.side_effect = lambda flags, inherit, pid: pid + 1000
        pinned = Mock(fingerprint="b" * 64)
        pinned.verify.return_value = pinned.close.return_value = True
        kw = dict(expected_topology=topology_key(self.topology)[0], expected_image=pinned.fingerprint,
                  apply_guard=nullcontext, restore_guard=nullcontext, apply_decision=lambda: True, lifetime=60)
        def prepare(owner, row):
            return owner.prepare(row[2] + 100, row, ProcessIdentity(row[2], 1234),
                                 self.original, self.subset, lambda: True, **kw)

        with patch.object(binding, "ApplicationImage", return_value=pinned):
            owner = AffinitySessionOwner.reserve()
            self.assertIsNotNone(owner)
            self.assertIsNone(AffinitySessionOwner.reserve())
            first, second = (prepare(owner, row) for row in ROWS)
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertIsNone(prepare(owner, ROWS[0]))
            self.assertIsNone(self.affinity._prepare_native_round(
                601, ROWS[0], ProcessIdentity(501, 1234), self.original, self.subset, lambda: True))
            self.assertTrue(owner.retire(first))
            self.assertTrue(manual._NATIVE_ROUND.locked())
            self.assertTrue(owner.close())
            self.assertFalse(manual._NATIVE_ROUND.locked())
            self.assertTrue(owner.close())
            self.assertIsNone(prepare(owner, ROWS[1]))

            owner = AffinitySessionOwner.reserve()
            def interrupted(flags, inherit, pid):
                self.assertFalse(owner.close())  # native borrow is not yet drained
                self.assertTrue(manual._NATIVE_ROUND.locked())
                return pid + 1000
            self.native.open.side_effect = interrupted
            self.assertIsNone(prepare(owner, ROWS[0]))
            self.assertTrue(owner.close())
            self.assertFalse(manual._NATIVE_ROUND.locked())

            owner = AffinitySessionOwner.reserve()
            self.native.open.side_effect = lambda flags, inherit, pid: pid + 1000
            member = prepare(owner, ROWS[0])
            self.assertIsNotNone(member)
            self.native.close.return_value = 0
            self.assertFalse(owner.retire(member))
            self.assertFalse(owner.close())
            self.assertTrue(manual._NATIVE_ROUND.locked())
            self.assertTrue(manual._NATIVE_CLEANUP_UNCONFIRMED.is_set())

    def test_group_policy_applies_two_exact_programs_and_freezes_before_individual_restore(self):
        from contextlib import contextmanager, nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Lock
        from types import SimpleNamespace

        from core.scheduling import cpu_topology
        from core.scheduling.scheduling_presets import SchedulingPresetStore, topology_key
        from desktop.scheduling import bound_affinity_group_policy as group, bound_affinity_policy as single
        from desktop.scheduling import local_scheduling_presets as presets
        from desktop.scheduling import scheduling_application_identity as binding

        numbers = [0, 2, 63]
        self.topology = cpu_topology._response(groups=[{"group_id": 0, "logical_processor_count": 3,
                                                        "processor_numbers": numbers}])
        topology = topology_key(self.topology)[0]
        rows = [(80, 403, 501, "alpha.exe", "First"), (81, 404, 502, "beta.exe", "Second")]
        paths = {501: r"C:\Apps\alpha.exe", 502: r"C:\Apps\beta.exe"}
        images = {501: "b" * 64, 502: "c" * 64}
        masks = {501: self.original, 502: self.original}
        windows = rows[:]
        markers = {501:1234, 502:1234}
        exited = set()
        records = [{"id":"a" * 32, "name":"前台", "app":"alpha.exe", "kind":"affinity", "topology":topology,
                    "executable":images[501], "processors":[0, 63]},
                   {"id":"d" * 32, "name":"后台", "app":"beta.exe", "kind":"affinity", "topology":topology,
                    "executable":images[502], "processors":[2]}]
        evidence = [{"status":"available", "app":r["app"], "priority":"normal", "allowed":numbers,
                     "topology":topology, "executable":r["executable"], "native_path":paths[rows[i][2]]}
                    for i,r in enumerate(records)]
        switcher = Mock()
        switcher.auxiliary_available.return_value = True
        confirm = Mock(return_value=True)
        owner = SimpleNamespace(_priority_inspector=self.inspect, _switcher=switcher,
                    _tray=SimpleNamespace(scheduling_scope_observed=lambda:True),
                    _priority_view_gate=lambda:(self.scope, self.allowed), _priority_visible=self.allowed,
                    _local_rule_requires_stop=lambda:False,
                    _session_writer_lease=SimpleNamespace(machine_wide=True, operation=lambda:nullcontext(True)),
                    _owned_rule_guard=lambda **kw:nullcontext(True), _desktop_visibility_lock=Lock(),
                    _native_rule_session_confirmation=confirm)
        controller = group.BoundAffinityGroupPolicy(owner, clock=lambda:self.now, enumerate_windows=lambda **kw:windows[:])
        self.addCleanup(controller.close)
        self.native.identity.side_effect = lambda handle,row:(row[2], markers[row[2]])
        self.native.open.side_effect = lambda flags, inherit, pid:pid + (1000 if flags == manual._WRITE_ACCESS else 100)
        self.native.eligible.side_effect = lambda handle, caller, pid:paths[pid]
        self.native.snapshot.side_effect = lambda h:(masks[h % 1000 if h > 1000 else h - 100], self.original, dict(self.topology))
        def set_mask(handle, wanted):
            masks[handle - 1000] = wanted
            return 1
        self.native._set_mask.side_effect = set_mask
        self.native.wait.side_effect = lambda handle, timeout:0 if handle - 1000 in exited else 0x102
        def pin(native, handle, path):
            pinned = Mock(fingerprint=images[handle - 100])
            pinned.verify.return_value = pinned.close.return_value = True
            return pinned

        with TemporaryDirectory() as directory:
            store = SchedulingPresetStore(Path(directory) / "PowerPlanManager")
            session = presets.SchedulingPresets(owner, store=lambda:store, ordinary=lambda:True)
            revision = store.save(None, records, publish_guard=nullcontext)["revision"]
            picks = [{"id":r["id"], "index":i} for i,r in enumerate(records)]
            with (patch.object(group, "_ENABLE_GROUP_POLICY", True), patch.object(single, "_ENABLE_POLICY", True),
                  patch.object(group, "SchedulingPresets", return_value=session),
                  patch.object(self.inspect, "observe_scheduling_preset_target", side_effect=lambda view,index,**kw:evidence[index]),
                  patch.object(self.inspect, "_group_target_identity", side_effect=lambda view,index,**kw:(rows[index][2],markers[rows[index][2]])),
                  patch.object(group, "observe_selected_application", side_effect=lambda h,row,i:(images[row[2]],paths[row[2]])),
                  patch.object(binding, "ApplicationImage", side_effect=pin)):
                # The common source review can block after the native
                # dialog; if it runs past 90 seconds no owner is reserved.
                source_call = group._Source.__call__
                @contextmanager
                def slow_source(source):
                    with source_call(source) as current:
                        def slow_current():
                            result = current()
                            self.now += 91
                            return result
                        yield slow_current
                with patch.object(group._Source, "__call__", slow_source):
                    self.assertEqual(controller.enable(self.view, picks, revision)["status"], "changed_or_unavailable")
                    self.assertFalse(controller.active)
                    self.assertFalse(manual._NATIVE_ROUND.locked())
                    switcher.start.assert_not_called()
                    self.native._set_mask.assert_not_called()

                self.assertEqual(controller.enable(self.view, picks, revision)["status"], "running")
                self.assertIn(paths[501], confirm.call_args.args[1])
                self.assertIn(paths[502], confirm.call_args.args[1])
                self.native._set_mask.assert_not_called()
                controller.tick()
                self.assertEqual(masks, {501:self.subset, 502:self.original})
                controller.tick()
                self.assertEqual(masks, {501:self.subset, 502:4})
                self.assertTrue(manual._NATIVE_ROUND.locked())
                self.assertEqual([m["status"] for m in controller.status()["members"]], ["applied","applied"])
                windows.pop(0)
                exited.add(501)
                controller.tick()
                self.assertTrue(manual._NATIVE_ROUND.locked())
                self.assertEqual(controller.status()["members"][1]["status"], "applied")
                # Later exact executable instance (creation marker changes)
                # is handled while the other member remains leased.
                exited.clear()
                markers[501] += 1
                masks[501] = self.original
                windows.insert(0, rows[0])
                controller.tick()
                self.assertEqual(masks[501], self.subset)
                self.assertTrue(manual._NATIVE_ROUND.locked())
                masks[501] = 1  # Other software changed first process.
                controller.tick()
                self.assertTrue(controller.status()["frozen"])
                controller.tick()
                self.assertEqual(masks, {501:1, 502:4})
                result = controller.restore_member(records[1]["id"])
                self.assertEqual(result["status"], "stopped")
                self.assertEqual([m["status"] for m in result["members"]], ["changed_or_unavailable","restored"])
                self.assertEqual(masks, {501:1, 502:self.original})
                self.assertFalse(manual._NATIVE_ROUND.locked())
                self.assertEqual(self.native._set_mask.call_args_list,
                                 [call(1501,self.subset), call(1502,4), call(1501,self.subset), call(1502,self.original)])
                self.native.ask_affinity.assert_called_once()

                # A shared revision change after first apply stops second
                # application, but still permits separately confirmed undo.
                masks[501] = self.original
                self.assertEqual(controller.enable(self.view, picks, revision)["status"], "running")
                controller.tick()
                store.save(store.read()[0], [{**records[0],"name":"新版本"},records[1]], publish_guard=nullcontext)
                controller.tick()
                self.assertEqual(controller.status()["status"], "source_changed")
                self.assertEqual(masks[502], self.original)
                self.assertEqual(controller.restore_member(records[0]["id"])["members"][0]["status"], "restored")
                self.assertFalse(manual._NATIVE_ROUND.locked())
                self.assertEqual(self.native._set_mask.call_count, 6)

                # B is ambiguous before A's attempted apply, then in a fresh
                # session becomes ambiguous during A's final held proof.
                # Neither may produce a setter even though A remains unique.
                revision = store.list()["revision"]
                duplicate = (82, 405, 503, "beta.exe", "Third")
                self.assertEqual(controller.enable(self.view, picks, revision)["status"], "running")
                windows.append(duplicate)
                controller.tick()
                self.assertEqual(controller.status()["status"], "ambiguous")
                self.assertEqual(self.native._set_mask.call_count, 6)
                self.assertFalse(manual._NATIVE_ROUND.locked())

                windows.pop()
                self.assertEqual(controller.enable(self.view, picks, revision)["status"], "running")
                snapshot = self.native.snapshot.side_effect
                snapshot_start = self.native.snapshot.call_count
                def duplicate_during_A_proof(handle):
                    if self.native.snapshot.call_count == snapshot_start + 5:
                        windows.append(duplicate)
                    return snapshot(handle)
                self.native.snapshot.side_effect = duplicate_during_A_proof
                controller.tick()
                self.assertIn(duplicate, windows)
                self.assertEqual(controller.status()["status"], "ambiguous")
                self.assertEqual(self.native._set_mask.call_count, 6)
                self.assertFalse(manual._NATIVE_ROUND.locked())

    def test_invalid_or_stale_selection_and_identity_during_confirm_never_write(self):
        for value in ((), (0, 2, 63), (0, 1), (True,), (63, 63)):
            self.assertEqual(self.act(value), {"status": "unavailable"})
        self.assertEqual(self.act((0,), original=(0, 1)), {"status": "unavailable"})
        self.native.open.assert_not_called()

        def switched(*_):
            self.native.identity.return_value = (501, 1235)
            return True

        self.native.ask_affinity.side_effect = switched
        self.assertEqual(self.act(), {"status": "changed_or_unavailable"})
        self.native._set_mask.assert_not_called()
        self.native.close.assert_called_once_with(1001)

    def test_external_change_prevents_restore_and_lost_readback_prevents_followup_writes(self):
        self.assertEqual(self.act(), {"status": "applied"})
        self.current = 4
        self.assertEqual(self.act(restore=True), {"status": "changed_or_unavailable"})
        self.native._set_mask.assert_called_once_with(1001, self.subset)
        self.native.ask_affinity.assert_called_once()
        self.current = self.original
        self.view = self.scan()["view"]
        # Kernel setter accepts the request but the verification doesn't agree.
        self.native._set_mask.side_effect = lambda *_: 1
        self.assertEqual(self.act(), {"status": "write_unconfirmed"})
        self.view = self.scan()["view"]
        self.assertEqual(self.act(), {"status": "restart_required"})
        self.assertEqual(self.native._set_mask.call_count, 2)


if __name__ == "__main__":
    unittest.main()
