"""One selected-window CPU Sets round through real product code, fake Windows."""
from dataclasses import replace
from threading import Event, Lock
import unittest
from unittest.mock import Mock, call, patch

import support  # noqa: F401
from desktop.scheduling import local_manual_cpu_sets as sets, local_manual_priority as manual
from desktop.scheduling.app_priority_inspector import PriorityInspector

ROW = (80, 403, 501, "app.exe", "Local")


class ManualCpuSetsLocalTests(unittest.TestCase):
    def setUp(self):
        self.scope, self.visible = object(), True
        query = Mock()
        query.open.return_value = 601
        query.identity.return_value = (501, 1234)
        query.close.return_value = 1
        self.inspector = PriorityInspector(native=lambda: query, enumerate_windows=lambda **_: [ROW],
                                            make_timer=Mock())
        self.native = Mock()
        self.native.caller.return_value = object()
        self.native.identity.return_value = (501, 1234)
        self.native.eligible.return_value = "C:\\apps\\app.exe"
        self.native.open.return_value = 1001
        self.native.close.return_value = 1
        self.native.confirm_sets.return_value = True
        self.original = sets._State((), 5, {"group": [0, 2]}, ((0, 800), (2, 100)))
        self.state, self.eligible = self.original, frozenset({800, 100})
        self.native.snapshot.side_effect = lambda _: (self.state, self.eligible)

        def write(handle, ids):
            self.assertEqual(handle, 1001)
            self.state = replace(self.state, ids=ids)
            return True

        self.native.write.side_effect = write
        self.enterContext(patch.multiple(manual, _NATIVE_CLEANUP_UNCONFIRMED=Event(),
                                         _NATIVE_ROUND=Lock(), Timer=Mock()))
        self.enterContext(patch.multiple(sets, _ENABLE_MANUAL_CPU_SETS=True, _Native=lambda: self.native))
        original_preview = sets.preview
        self.enterContext(patch.object(sets, "preview",
                            lambda *args, **kwargs: original_preview(*args, native=lambda: self.native, **kwargs)))
        self.addCleanup(self.inspector.close)
        self.allowed = lambda: self.visible
        self.view = self.inspector.refresh(self.inspector.prepare()["ticket"], scope=self.scope)["view"]

    def operate(self, signature=None, selected=None, restore=False):
        return self.inspector.change_cpu_sets(self.view, 0, restore=restore,
                                               signature=signature, selected=selected,
                                               scope=self.scope, allowed=self.allowed)

    def test_opaque_preview_native_exact_ids_and_separate_empty_restore(self):
        a = self.inspector.prepare_cpu_sets(self.view, 0, scope=self.scope, allowed=self.allowed)
        self.assertEqual(a, {"status":"available", "snapshot": self.original.signature(),
                             "available":[0, 2], "selected":[]})
        self.native.open.assert_not_called()
        self.assertEqual(self.operate(restore=True), {"status":"unavailable"})
        with patch.object(sets, "_ENABLE_MANUAL_CPU_SETS", False):
            self.assertEqual(self.operate(a["snapshot"], [0]), {"status":"read_only"})
        self.assertEqual(self.operate(a["snapshot"], [2, 0]), {"status":"applied"})
        self.assertFalse(manual._NATIVE_ROUND.acquire(blocking=False))
        self.assertEqual(self.operate(restore=True), {"status":"restored"})
        self.native.open.assert_called_once_with(sets._WRITE_ACCESS, False, 501)
        self.assertEqual(self.native.write.call_args_list, [call(1001, (100, 800)), call(1001, ())])
        self.assertEqual([args[1:] for args, _ in self.native.confirm_sets.call_args_list],
                         [("apply", (), (0, 2)), ("restore", (0, 2), ())])
        self.native.close.assert_called_once_with(1001)
        self.assertFalse(manual._NATIVE_ROUND.locked())

    def test_mapping_staleness_and_concurrent_change_do_not_write_or_restore(self):
        valid = self.original.signature()
        for signature, selected in ((valid, [63]), (valid, [True]), ("0"*64, [0])):
            self.assertEqual(self.operate(signature, selected), {"status":"unavailable"})
        self.native.open.assert_not_called()
        self.assertEqual(self.operate(valid, [0]), {"status":"applied"})
        self.state = replace(self.state, ids=(100,))
        self.assertEqual(self.operate(restore=True), {"status":"changed_or_unavailable"})
        self.native.write.assert_called_once_with(1001, (800,))
        self.native.confirm_sets.assert_called_once()

    def test_loss_of_chosen_eligibility_in_confirmation_refuses_dispatch(self):
        def change(*_):
            self.eligible = frozenset({100})
            return True
        self.native.confirm_sets.side_effect = change
        self.assertEqual(self.operate(self.original.signature(), [0]), {"status":"changed_or_unavailable"})
        self.native.write.assert_not_called()
        self.native.close.assert_called_once_with(1001)

    def test_persistent_sets_resolve_fresh_ids_and_fence_saved_revision_at_dispatch(self):
        from contextlib import contextmanager, nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from core.scheduling import cpu_topology, process_hard_affinity
        from core.scheduling.scheduling_presets import SchedulingPresetStore, topology_key
        from desktop.scheduling import local_scheduling_presets as presets
        from desktop.scheduling import scheduling_application_identity as binding

        topology = cpu_topology._response(groups=[{"group_id":0, "logical_processor_count":2,
                                                    "processor_numbers":[0,2]}])
        self.state = replace(self.original, topology=topology)
        path = self.native.eligible.return_value
        pinned = Mock(fingerprint="b"*64)
        pinned.verify.return_value = pinned.close.return_value = True
        confirm = Mock(return_value=True)
        owner = SimpleNamespace(_priority_inspector=self.inspector,
                                _priority_view_gate=lambda:(self.scope,self.allowed),
                                _exclusive=nullcontext, _desktop_visibility_lock=Lock(),
                                _native_rule_session_confirmation=confirm)
        with TemporaryDirectory() as directory:
            store = SchedulingPresetStore(Path(directory) / "PowerPlanManager")
            other = SchedulingPresetStore(store.directory)
            session = presets.SchedulingPresets(owner, store=lambda:store, ordinary=lambda:True)
            with (patch.object(cpu_topology,"get_cpu_topology",return_value=topology),
                  patch.object(process_hard_affinity,"observe_hard_affinity",
                               return_value={"status":"available","allowed_logical_processors":[0,2]}),
                  patch.object(binding,"observe_selected_application",return_value=(pinned.fingerprint,path)),
                  patch.object(sets,"ApplicationImage",return_value=pinned)):
                target = session.target(self.view,0,"cpu_sets")
                self.assertEqual(target["allowed"], [0,2])
                saved = session.save(self.view,0,"empty",{"id":None,"name":"后台软调度","kind":"cpu_sets",
                                                          "processors":[2],"snapshot":target["snapshot"]})
                key = store.list()["items"][0]["id"]
                bound = session.bind(self.view,0,key,saved["revision"],True)
                raw, records = store.read()
                self.assertEqual(records[0]["processors"],[2])
                self.assertEqual(records[0]["topology"],topology_key(topology)[0])
                self.assertEqual(set(records[0]),{"id","name","app","kind","processors","topology","executable"})
                self.native.write.assert_not_called()
                # Windows reassigns the underlying CPU Set IDs; the stored
                # logical coordinate still resolves only through fresh mapping.
                self.state = replace(self.state,mapping=((0,900),(2,101)))
                self.eligible = frozenset({900,101})
                review = session.review(self.view,0,key,bound["revision"])
                self.assertEqual(review["snapshot"],self.state.signature())
                self.assertEqual(review["preset"]["processors"],[2])

                def act(revision):
                    signature = session.review(self.view,0,key,revision)["snapshot"]
                    expected_topology, image, guard = session.cpu_sets_source(
                        self.view,0,signature,[2],{"id":key,"revision":revision})
                    return self.inspector.change_cpu_sets(self.view,0,restore=False,signature=signature,selected=[2],
                        expected_topology=expected_topology,expected_image=image,apply_guard=guard,
                        scope=self.scope,allowed=self.allowed)

                def unbind(*_):
                    raw, records = other.read()
                    records[0].pop("executable")
                    other.save(raw,records,publish_guard=nullcontext)
                    return True

                self.native.confirm_sets.side_effect = unbind
                self.assertEqual(act(bound["revision"]),{"status":"changed_or_unavailable"})
                self.native.write.assert_not_called()
                pinned.close.assert_called_once()
                self.view = self.inspector.refresh(self.inspector.prepare()["ticket"],scope=self.scope)["view"]
                rebound = session.bind(self.view,0,key,other.list()["revision"],True)
                self.native.confirm_sets.side_effect = None
                # Source validation can block while Windows remaps the
                # chosen dynamic ID. The final held state must reject it
                # after the source check, before touching any ID.
                source_call = presets.ReviewedPresetSource.__call__
                @contextmanager
                def slow_mapping(source):
                    with source_call(source) as current:
                        def changed():
                            result = current()
                            self.state = replace(self.state, mapping=((0,101),(2,900)))
                            return result
                        yield changed
                with patch.object(presets.ReviewedPresetSource,"__call__",slow_mapping):
                    self.assertEqual(act(rebound["revision"]),{"status":"changed_or_unavailable"})
                    self.native.write.assert_not_called()
                self.state = replace(self.state,mapping=((0,900),(2,101)))
                self.view = self.inspector.refresh(self.inspector.prepare()["ticket"],scope=self.scope)["view"]
                self.assertEqual(act(rebound["revision"]),{"status":"applied"})
                self.native.write.assert_called_once_with(1001,(101,))
                other.save(other.read()[0],[],publish_guard=nullcontext)
                self.assertEqual(self.operate(restore=True),{"status":"restored"})
                self.assertEqual(self.native.write.call_args_list,[call(1001,(101,)),call(1001,())])
