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
                            lambda *args: original_preview(*args, native=lambda: self.native)))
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
