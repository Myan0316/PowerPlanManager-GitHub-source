import ctypes as ct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from core.monitoring import monitor_active_plan as plan


GUID = "0123abcd-4567-89ab-9def-001122334455"


class PlanObservationTests(unittest.TestCase):
    def setUp(self):
        plan._functions.cache_clear()
        self.addCleanup(plan._functions.cache_clear)

    def reads(self, guid=GUID, *, status=0, free_fails=False):
        slot = plan._Guid.from_buffer_copy(UUID(guid).bytes_le) if guid is not None else None

        def fill(root, out):
            self.assertIsNone(root)
            if slot is not None:
                ct.cast(out, ct.POINTER(ct.POINTER(plan._Guid)))[0] = ct.pointer(slot)
            return status

        get, free = Mock(side_effect=fill), Mock(return_value=1 if free_fails else None)
        context = patch.object(plan, "_functions", return_value=(get, free))
        return slot, get, free, context

    def test_success_is_canonical_and_frees_exact_pointer(self):
        slot, get, free, context = self.reads()
        with context:
            self.assertEqual(plan.read(), GUID)
        get.assert_called_once()
        free.assert_called_once()
        self.assertEqual(free.call_args.args[0].value, ct.addressof(slot))

    def test_error_zero_guid_null_and_cleanup_failure_do_not_publish(self):
        for guid, status, free_fails in ((None, 0, False), (None, 5, False),
                                         ("00000000-0000-0000-0000-000000000000", 0, False),
                                         (GUID, 5, False), (GUID, 0, True)):
            with self.subTest(guid=guid, status=status, cleanup=free_fails):
                slot, get, free, context = self.reads(guid, status=status, free_fails=free_fails)
                with context:
                    self.assertIsNone(plan.read())
                get.assert_called_once()
                if slot is None:
                    free.assert_not_called()
                else:
                    self.assertEqual(free.call_args.args[0].value, ct.addressof(slot))
                    free.assert_called_once()

    def test_loads_only_system_dlls_with_explicit_win32_abi(self):
        dll = SimpleNamespace(PowerGetActiveScheme=Mock(), LocalFree=Mock())
        with (patch.object(plan.os, "name", "nt"), patch.object(ct, "WinDLL", create=True,
                                                               return_value=dll) as load):
            read, free = plan._functions()
            self.assertIs(read, dll.PowerGetActiveScheme)
            self.assertIs(free, dll.LocalFree)
            self.assertEqual([ct.c_void_p, ct.POINTER(ct.POINTER(plan._Guid))], read.argtypes)
            self.assertIs(read.restype, ct.c_uint32)
            self.assertEqual([ct.c_void_p], free.argtypes)
            self.assertIs(free.restype, ct.c_void_p)
            self.assertEqual([("powrprof.dll",), ("kernel32.dll",)],
                             [call.args for call in load.call_args_list])
            self.assertTrue(all(call.kwargs == {"winmode": 0x800} for call in load.call_args_list))
        self.assertEqual(ct.sizeof(plan._Guid), 16)

    def test_unavailable_export_is_a_nonfatal_no_read(self):
        with patch.object(plan, "_functions", side_effect=AttributeError):
            self.assertIsNone(plan.read())


if __name__ == "__main__":
    unittest.main()
