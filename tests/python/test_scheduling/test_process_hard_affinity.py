import ctypes as C
from copy import deepcopy
from struct import pack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import cpu_topology
from core.scheduling import process_hard_affinity as affinity


# Mock a single hardware group with a sparse high-bit identity (not an index
# into a dense CPU list); the product's actual binary topology parser runs.
SYSTEM = (1 << 63) | (1 << 17) | 1
ALLOWED = (1 << 63) | 1
TOPOLOGY = (pack("<IIHH20xBB38xQ", 4, 80, 1, 1, 64, 3, SYSTEM)
            + pack("<IIBB20xHQH6x", 0, 48, 1, 0, 1, (1 << 63) | 1, 0)
            + pack("<IIBB20xHQH6x", 0, 48, 0, 0, 1, 1 << 17, 0))
EXPECTED = {"status": "available", "scope": "single_group_process_mask", "group_id": 0,
            "active_logical_processor_count": 3, "allowed_logical_processors": [0, 63]}


def kernel_fixture():
    k = Mock(spec=["GetActiveProcessorGroupCount", "GetProcessGroupAffinity",
                   "IsProcessCritical", "GetProcessInformation", "GetProcessAffinityMask"])
    k.GetActiveProcessorGroupCount.return_value = 1

    def process_groups(handle, count, group):
        assert handle == 123
        assert count._obj.value == 1 and C.sizeof(count._obj) == 2
        group._obj.value = 0
        return 1

    def critical(handle, flag):
        assert handle == 123
        flag._obj.value = 0
        return 1

    def protection(handle, kind, output, size):
        assert (handle, kind, size) == (123, 7, 4)
        output._obj.value = affinity._PROTECTION_LEVEL_NONE
        return 1

    def read(handle, process, system):
        assert handle == 123
        assert C.sizeof(process._obj) == C.sizeof(system._obj) == 8
        process._obj.value, system._obj.value = ALLOWED, SYSTEM
        return 1

    k.GetProcessGroupAffinity.side_effect = process_groups
    k.IsProcessCritical.side_effect = critical
    k.GetProcessInformation.side_effect = protection
    k.GetProcessAffinityMask.side_effect = read
    return k


class HardAffinityReadTests(unittest.TestCase):
    def read(self, kernel, topo=None):
        if topo is None:
            topo = Mock(side_effect=lambda: cpu_topology.get_cpu_topology(read_records=lambda: TOPOLOGY))
        with patch.object(affinity, "os", SimpleNamespace(name="nt")), patch.object(
                C, "WinDLL", return_value=kernel, create=True) as load:
            reply = affinity.observe_hard_affinity(123, read_topology=topo)
            load.assert_called_once_with("kernel32.dll", winmode=0x800, use_last_error=True)
        return reply, topo

    def test_only_five_native_query_exports_and_sparse_64_bit_masks(self):
        kernel = kernel_fixture()
        reply, topo = self.read(kernel)
        self.assertEqual(reply, EXPECTED)
        self.assertEqual(topo.call_count, 2)
        self.assertEqual(kernel.GetProcessAffinityMask.call_count, 2)
        self.assertEqual(kernel.GetActiveProcessorGroupCount.call_count, 4)
        self.assertEqual(kernel.GetProcessGroupAffinity.call_count, 2)
        self.assertEqual(kernel.IsProcessCritical.call_count, 2)
        self.assertEqual(kernel.GetProcessInformation.call_count, 2)

    def test_rejects_multigroup_before_any_mask_or_topology_query(self):
        kernel = kernel_fixture()
        kernel.GetActiveProcessorGroupCount.return_value = 2
        reply, topo = self.read(kernel)
        self.assertEqual(reply, {"status": "unavailable", "reason": "multiple_groups"})
        topo.assert_not_called()
        kernel.GetProcessGroupAffinity.assert_not_called()
        kernel.GetProcessAffinityMask.assert_not_called()

    def test_critical_protected_denied_or_unconfirmed_group_never_read_mask(self):
        for export in ("GetProcessGroupAffinity", "IsProcessCritical", "GetProcessInformation"):
            for confirm in (False, True):
                with self.subTest(export=export, confirm=confirm):
                    kernel = kernel_fixture()
                    getattr(kernel, export).side_effect = None
                    # Success without writing the output leaves a known invalid sentinel.
                    getattr(kernel, export).return_value = int(confirm)
                    reply, topo = self.read(kernel)
                    self.assertEqual(reply, {"status": "unavailable", "reason": "process_unavailable"})
                    kernel.GetProcessAffinityMask.assert_not_called()
                    topo.assert_not_called()

        kernel = kernel_fixture()
        kernel.GetProcessInformation.side_effect = lambda _, __, out, ___: setattr(out._obj, "value", 8) or 1
        reply, _ = self.read(kernel)
        self.assertEqual(reply, {"status": "unavailable", "reason": "process_unavailable"})
        kernel.GetProcessAffinityMask.assert_not_called()

    def test_failures_and_masks_outside_checked_topology_never_paint_coordinates(self):
        for allowed, system in ((0, 0), (0, SYSTEM), (1 << 1, SYSTEM), (1, 1 | (1 << 17)),
                                (ALLOWED, (1 << 64) - 1)):
            with self.subTest(allowed=allowed, system=system):
                kernel = kernel_fixture()

                def read(handle, mask, active):
                    mask._obj.value, active._obj.value = allowed, system
                    return 1

                kernel.GetProcessAffinityMask.side_effect = read
                self.assertEqual(self.read(kernel)[0], {"status": "unavailable", "reason": "unverified"})
                kernel.GetProcessAffinityMask.assert_called_once()

        kernel = kernel_fixture()
        kernel.GetProcessAffinityMask.side_effect = None
        kernel.GetProcessAffinityMask.return_value = 0
        self.assertEqual(self.read(kernel)[0], {"status": "unavailable", "reason": "process_unavailable"})

    def test_mask_group_or_topology_changes_and_unavailable_parser_are_not_snapshots(self):
        kernel = kernel_fixture()
        original = kernel.GetProcessAffinityMask.side_effect

        def changed(*args):
            original(*args)
            args[1]._obj.value = 1 << 63
            return 1

        callbacks = iter((original, changed))
        kernel.GetProcessAffinityMask.side_effect = lambda *args: next(callbacks)(*args)
        self.assertEqual(self.read(kernel)[0], {"status": "unavailable", "reason": "unverified"})

        kernel = kernel_fixture()
        kernel.GetActiveProcessorGroupCount.side_effect = [1, 1, 1, 2]
        self.assertEqual(self.read(kernel)[0], {"status": "unavailable", "reason": "multiple_groups"})

        topology = cpu_topology.get_cpu_topology(read_records=lambda: TOPOLOGY)
        changed_topology = deepcopy(topology)
        changed_topology["cores"][0]["efficiency_class"] += 1
        for changed_topology in (changed_topology, {"status": "unavailable"}):
            kernel = kernel_fixture()
            self.assertEqual(self.read(kernel, Mock(side_effect=[topology, changed_topology]))[0],
                             {"status": "unavailable", "reason": "unverified"})

    def test_unsupported_callers_and_native_errors_fail_closed_without_diagnostics(self):
        with patch.object(C, "WinDLL", create=True) as load, patch.object(
                affinity, "os", SimpleNamespace(name="nt")), patch.object(C, "sizeof", return_value=4):
            self.assertEqual(affinity.observe_hard_affinity(123),
                             {"status": "unavailable", "reason": "unsupported_platform"})
            load.assert_not_called()
        kernel = kernel_fixture()
        kernel.GetProcessAffinityMask.side_effect = PermissionError(r"C:\private\a.exe")
        self.assertEqual(self.read(kernel)[0], {"status": "unavailable", "reason": "unverified"})


if __name__ == "__main__":
    unittest.main()
