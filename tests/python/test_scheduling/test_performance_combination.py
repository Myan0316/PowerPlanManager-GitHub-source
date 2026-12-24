"""Actual sequential existing writers with fake Windows; no OS writes."""
import ctypes
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch, call

import support

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows or mocked Windows imports.")

from core.platform import system
from core.power import power_plans
from core.monitoring import monitor_active_plan
from core.scheduling import cpu_topology, process_hard_affinity
from core.scheduling.performance_combinations import PerformanceCombinationStore
from core.scheduling.scheduling_presets import SchedulingPresetStore
from desktop.scheduling import local_manual_affinity, local_manual_cpu_sets  # import adapters before native patch
from desktop.scheduling import local_manual_priority as native_priority
from desktop.scheduling.app_priority_inspector import PriorityInspector
from desktop.scheduling.local_scheduling_presets import SchedulingPresets
from desktop.scheduling.performance_combination import PerformanceCombinations

A, B = support.PLAN_A, support.PLAN_B
ROW = (80, 403, 501, "app.exe", "Local")


class PerformanceCombinationTests(unittest.TestCase):
    def test_real_sequential_selection_partial_and_independent_cpu_recovery(self):
        scope, active, priority, fail_read = object(), [A], [0x20], [False]
        query, native = Mock(), Mock()
        query.open.return_value, query.close.return_value = 601, 1
        query.identity.return_value = native.identity.return_value = (501, 1234)
        query.priority.side_effect = native.priority.side_effect = lambda _: priority[0]
        native.caller.return_value = object()
        native.eligible.return_value = r"C:\Apps\app.exe"
        native.open.return_value, native.close.return_value = 1001, 1
        native.ask.return_value = True

        def set_priority(handle, value):
            priority[0] = value
            return 1
        native._set.side_effect = set_priority
        inspect = PriorityInspector(native=lambda:query, enumerate_windows=lambda **kw:[ROW],make_timer=Mock())
        self.addCleanup(inspect.close)
        def scan():
            return inspect.refresh(inspect.prepare()["ticket"],scope=scope)["view"]

        confirm, activated, unknown = Mock(return_value=True), Mock(), Mock()
        api = SimpleNamespace(_priority_view_gate=lambda:(scope,lambda:True),_priority_inspector=inspect,
                              _exclusive=nullcontext,_desktop_visibility_lock=Lock(),_ensure_config=lambda:None,_require_known_state=lambda:None,
                              _unknown_state=False,_ready=True,_config_issue="",_local_rule_requires_stop=lambda:False,
                              _scheduling_policy_active=lambda:False,_native_rule_session_confirmation=confirm,
                              _switcher=SimpleNamespace(status=lambda:{"engaged":False,"overridden":False}),
                              _activated=activated,_mark_unknown=unknown)
        topology = cpu_topology._response(groups=[{"group_id":0,"logical_processor_count":2,
                                                    "processor_numbers":[0,2]}])
        def plans():
            return [{"id":A,"name":"日常","active":active[0]==A},{"id":B,"name":"游戏","active":active[0]==B}]
        def read_active():
            if fail_read[0] and active[0] == B:
                raise OSError("readback unavailable")
            return active[0]
        def set_active(action, guid):
            self.assertEqual(action,"/setactive")
            active[0] = guid
        writer = Mock(side_effect=set_active)
        with TemporaryDirectory() as directory:
            folder = Path(directory)/"PowerPlanManager"
            cpu_store, combo_store = SchedulingPresetStore(folder), PerformanceCombinationStore(folder)
            presets = SchedulingPresets(api,store=lambda:cpu_store,ordinary=lambda:True)
            combo = PerformanceCombinations(api,store=combo_store,presets=presets)
            with (patch.multiple(native_priority,_ENABLE_MANUAL_PRIORITY=True,_Native=lambda:native,
                                 _NATIVE_ROUND=Lock(),_NATIVE_CLEANUP_UNCONFIRMED=Event()),
                  patch.object(cpu_topology,"get_cpu_topology",return_value=topology),
                  patch.object(process_hard_affinity,"observe_hard_affinity",
                               return_value={"status":"available","allowed_logical_processors":[0,2]}),
                  patch.object(power_plans,"list_plans",side_effect=plans),
                  patch.object(power_plans,"get_active_plan_id",side_effect=read_active),
                  patch.object(monitor_active_plan,"read",side_effect=lambda:active[0]),
                  patch.object(system,"powercfg",writer)):
                view = scan()
                target = presets.target(view,0)
                saved = presets.save(view,0,"empty",{"id":None,"name":"后台","kind":"priority",
                                   "processors":[],"snapshot":target["snapshot"]})
                cpu_id = cpu_store.list()["items"][0]["id"]
                combo.save("empty","游戏组合",B,cpu_id,saved["revision"])
                listing = combo.list()
                record = listing["items"][0]
                self.assertEqual(set(record),{"id","name","plan_id","preset_id"})
                self.assertEqual(record["plan_id"],B)
                self.assertEqual(record["preset_id"],cpu_id)
                def preview():
                    return combo.preview(view,0,record["id"],combo_store.list()["revision"])

                with patch.object(native_priority,"_ENABLE_MANUAL_PRIORITY",False):
                    self.assertEqual(preview()["status"],"blocked")
                # Query-readable does not mean an eligible ordinary CPU
                # target. Even the unbound priority case must be rejected
                # before native power confirmation or opening a write handle.
                path = native.eligible.return_value
                native.eligible.return_value = None
                self.assertEqual(preview()["status"],"blocked")
                native.eligible.return_value = path
                confirm.assert_not_called()
                writer.assert_not_called()
                native.open.assert_not_called()
                native._set.assert_not_called()

                confirm.return_value = False
                token = preview()["review_id"]
                self.assertEqual(combo.apply(token)["power"],"cancelled")
                self.assertEqual(combo.apply(token)["status"],"changed")
                writer.assert_not_called()
                native.ask.assert_not_called()
                confirm.return_value = True

                # The plan can change during the native CPU eligibility
                # preflight, after the earlier complete power inventory.
                armed = [False]
                def power_confirm(*_):
                    armed[0] = True
                    return True
                def late_eligibility(*_):
                    if armed[0]:
                        active[0] = B
                    return path
                confirm.side_effect = power_confirm
                native.eligible.side_effect = late_eligibility
                self.assertEqual(combo.apply(preview()["review_id"])["power"],"not_executed")
                writer.assert_not_called()
                native.ask.assert_not_called()
                self.assertEqual(active[0],B)
                active[0] = A
                confirm.side_effect = native.eligible.side_effect = None

                # Selection/record changed during the actual native plan
                # confirmation; no first-domain write and no CPU confirmation.
                def changed(*args):
                    raw, rows = combo_store.read()
                    combo_store.save(raw,[{**rows[0],"name":"另一个组合" if rows[0]["name"]=="新组合" else "新组合"}],publish_guard=nullcontext)
                    return True
                confirm.side_effect = changed
                self.assertEqual(combo.apply(preview()["review_id"])["power"],"not_executed")
                writer.assert_not_called()
                native.ask.assert_not_called()
                confirm.side_effect = None

                # Verified power switch, canceled CPU native dialog.
                native.ask.return_value = False
                result = combo.apply(preview()["review_id"])
                self.assertEqual((result["status"], result["power"],result["cpu"]),("partial","verified","cancelled"))
                writer.assert_called_once_with("/setactive",B)
                activated.assert_called_once_with(B,A)
                self.assertEqual(active[0],B)
                native._set.assert_not_called()
                self.assertFalse(native_priority._NATIVE_ROUND.locked())

                # Already target plan: no second power setter; CPU is real.
                view = scan()
                native.ask.return_value = True
                result = combo.apply(preview()["review_id"])
                self.assertEqual((result["status"],result["power"],result["cpu"]),("completed","already_active","applied"))
                native._set.assert_called_once_with(1001,0x4000)
                self.assertEqual(inspect.change_manual(view,0,restore=True,scope=scope),{"status":"restored"})
                self.assertEqual(native._set.call_args_list,[call(1001,0x4000),call(1001,0x20)])
                self.assertEqual(active[0],B)
                writer.assert_called_once()

                # Editing the combination during its second native dialog
                # must invalidate the CPU source even if the CPU preset and
                # exact process are unchanged. Power remains confirmed.
                view = scan()
                native.ask.side_effect = changed
                result = combo.apply(preview()["review_id"])
                self.assertEqual((result["status"],result["power"],result["cpu"]),
                                 ("partial","already_active","changed_or_unavailable"))
                self.assertEqual(native._set.call_count,2)
                native.ask.side_effect = None

                # The active plan changes during the final held priority
                # proof after earlier source checks. The short last native
                # active read rejects CPU, while reporting the changed plan.
                view = scan()
                start_reads = native.priority.call_count
                def late_plan_change(_):
                    if native.priority.call_count == start_reads + 5:
                        active[0] = A
                    return priority[0]
                native.priority.side_effect = late_plan_change
                result = combo.apply(preview()["review_id"])
                self.assertEqual((result["status"],result["power"],result["cpu"]),
                                 ("partial","changed_after_confirmation","unavailable"))
                self.assertEqual(native._set.call_count,2)
                native.priority.side_effect = lambda _:priority[0]

                # A power setter whose readback fails is never followed by CPU.
                active[0] = A
                view = scan()
                fail_read[0] = True
                result = combo.apply(preview()["review_id"])
                self.assertEqual((result["status"],result["power"],result["cpu"]),("unconfirmed","unconfirmed","not_executed"))
                unknown.assert_called_once_with({"kind":"active"})
                self.assertEqual(native._set.call_count,2)
                self.assertEqual(active[0],B)
