"""A2 topology contract, with portable buffers and an independent Windows check."""

import ctypes
import json
import os
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import cpu_topology as topology


def record(relationship, body):
    return struct.pack("<II", relationship, 8 + len(body)) + body


def core(group, numbers, efficiency=0, *, flags=None, affinity_count=1):
    mask = sum(1 << i for i in numbers)
    flag = int(len(numbers) > 1) if flags is None else flags
    return record(0, struct.pack("<BB20xH", flag, efficiency, affinity_count)
                  + struct.pack("<QH6x", mask, group))


def groups(*numbers, count=None):
    return record(4, struct.pack("<HH20x", len(numbers), len(numbers))
                  + b"".join(struct.pack("<BB38xQ", 64, len(bits) if count is None else count,
                                         sum(1 << i for i in bits)) for bits in numbers))


class CpuTopologyTests(unittest.TestCase):
    def assert_unavailable(self, response, reason="invalid_topology"):
        self.assertEqual((response["status"], response["reason"]), ("unavailable", reason))
        self.assertIsNone(response["physical_core_count"])
        self.assertIsNone(response["logical_processor_count"])
        self.assertIsNone(response["smt_active"])
        self.assertEqual(response["cores"], [])
        self.assertEqual(response["groups"], [])
        self.assertEqual(response["core_type"]["status"], "unknown")
        self.assertEqual(response["ccd"]["status"], "unknown")

    def test_verified_mixed_smt_and_efficiency_values_do_not_classify_vendor_cores(self):
        data = core(0, [2], 0) + groups([0, 1, 2]) + core(0, [0, 1], 4)
        # Die or cache records do not identify AMD CCDs or Intel core types.
        data += record(5, bytes(40)) + record(2, bytes(48))
        result = topology.get_cpu_topology(read_records=lambda: data)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["source"], "windows.get_logical_processor_information_ex")
        self.assertEqual((result["physical_core_count"], result["logical_processor_count"],
                          result["smt_active"]), (2, 3, True))
        self.assertEqual(result["cores"], [
            {"core_index": 0, "smt": True, "efficiency_class": 4,
             "logical_processors": [{"group_id": 0, "processor_number": 0},
                                    {"group_id": 0, "processor_number": 1}]},
            {"core_index": 1, "smt": False, "efficiency_class": 0,
             "logical_processors": [{"group_id": 0, "processor_number": 2}]},
        ])
        self.assertEqual(result["groups"], [
            {"group_id": 0, "logical_processor_count": 3, "processor_numbers": [0, 1, 2]}])
        self.assertEqual(result["core_type"], {"status": "unknown", "reason": "not_proven"})
        self.assertEqual(result["ccd"], {"status": "unknown", "reason": "not_proven"})
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_more_than_64_logical_processors_preserve_both_coordinates_and_highest_bit(self):
        records = groups(range(64), range(16))
        records += b"".join(core(1, [n, n + 1]) for n in reversed(range(0, 16, 2)))
        records += b"".join(core(0, [n, n + 1]) for n in reversed(range(0, 64, 2)))
        result = topology.get_cpu_topology(read_records=lambda: records)
        self.assertEqual((result["physical_core_count"], result["logical_processor_count"]), (40, 80))
        self.assertEqual(result["groups"][0]["processor_numbers"][-1], 63)
        self.assertEqual(result["groups"][1]["logical_processor_count"], 16)
        ids = {(p["group_id"], p["processor_number"]) for c in result["cores"] for p in c["logical_processors"]}
        self.assertEqual(len(ids), 80)
        self.assertTrue({(0, 0), (0, 63), (1, 0), (1, 15)} <= ids)

    def test_verified_single_thread_core_reports_smt_false_not_unknown(self):
        data = groups([6]) + core(0, [6])
        observed = topology.get_cpu_topology(read_records=lambda: data)
        self.assertEqual(observed["status"], "available")
        self.assertIs(observed["smt_active"], False)
        self.assertEqual(observed["groups"][0]["processor_numbers"], [6])

    def test_partial_duplicate_malformed_or_unsupported_abi_returns_no_guesses(self):
        good = groups([0]) + core(0, [0])
        for invalid in (
            b"", bytearray(good), good[:-1], good + b"a", good + struct.pack("<II", 12, 0),
            groups([0]), core(0, [0]), good + groups([0]), good + core(0, [0]),
            groups([0, 1]) + core(0, [0]), groups([0]) + core(1, [0]), groups([1]) + core(0, [0]),
            groups([0], count=2) + core(0, [0]), groups([0]) + core(0, [0], flags=1),
            groups([0, 1]) + core(0, [0, 1], flags=0), groups([0]) + core(0, [0], affinity_count=2),
            groups([0]) + record(0, bytes(48)), good + struct.pack("<II", 2, len(good) + 8),
        ):
            with self.subTest(invalid=repr(invalid)[:50]):
                self.assert_unavailable(topology.get_cpu_topology(read_records=lambda: invalid))

    def test_platform_and_native_failure_are_explicit_and_do_not_leak(self):
        with patch.object(topology, "os", SimpleNamespace(name="posix")):
            self.assert_unavailable(topology.get_cpu_topology(), "unsupported_platform")
        with patch.object(topology, "os", SimpleNamespace(name="nt")), \
             patch.object(ctypes, "sizeof", return_value=4), \
             patch.object(ctypes, "WinDLL", create=True) as load:
            self.assert_unavailable(topology.get_cpu_topology(), "unsupported_process_width")
            load.assert_not_called()
        broken = Mock(side_effect=OSError("private hardware or filesystem details"))
        result = topology.get_cpu_topology(read_records=broken)
        self.assert_unavailable(result, "native_query_failed")
        self.assertNotIn("private", str(result))

    def test_native_callable_uses_relation_all_and_retries_bounded_growth(self):
        data = groups([0, 1]) + core(0, [0, 1])
        capacities = []
        last_error = [0]

        def fake_read(relationship, buffer, size_arg):
            self.assertEqual(relationship, 0xFFFF)
            size = ctypes.cast(size_arg, ctypes.POINTER(ctypes.c_uint32))
            capacity = size[0]
            capacities.append(capacity)
            if capacity == 0:
                self.assertIsNone(buffer)
                size[0] = len(data) - 8  # Simulate a larger snapshot after sizing.
            elif capacity < len(data):
                size[0] = len(data)
            else:
                buffer[:len(data)] = data
                size[0] = len(data)
                return 1
            last_error[0] = 122
            return 0

        dll = SimpleNamespace(GetLogicalProcessorInformationEx=fake_read)
        with patch.object(topology, "os", SimpleNamespace(name="nt")), \
             patch.object(ctypes, "WinDLL", return_value=dll, create=True) as load, \
             patch.object(ctypes, "get_last_error", side_effect=lambda: last_error[0], create=True):
            result = topology.get_cpu_topology()
        load.assert_called_once_with("kernel32.dll", winmode=0x800, use_last_error=True)
        self.assertEqual(capacities, [0, len(data) - 8, len(data)])
        self.assertEqual(result["logical_processor_count"], 2)

    def test_query_failure_and_growth_bounds_never_accept_or_allocate_partial_data(self):
        for responses, reason in (
            ([(False, 5, 48)], "native_query_failed"),
            ([(False, 122, topology._MAX_BUFFER + 1)], "invalid_topology"),
            ([(False, 122, 48), (False, 122, 48)], "invalid_topology"),
            ([(False, 122, 48), (True, 0, 49)], "invalid_topology"),
            ([(True, 0, 48)], "invalid_topology"),
            ([(False, 122, n) for n in (48, 96, 144, 192)], "native_query_failed"),
        ):
            with self.subTest(responses=responses):
                query = Mock(side_effect=responses)
                observed = topology.get_cpu_topology(read_records=lambda: topology._collect_records(query))
                self.assert_unavailable(observed, reason)
                self.assertEqual(query.call_count, len(responses))


@unittest.skipUnless(os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8, "requires real 64-bit Windows")
class WindowsCpuTopologyReadOnlyTests(unittest.TestCase):
    def test_native_topology_agrees_with_independent_windows_group_counts(self):
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        kernel.GetActiveProcessorGroupCount.argtypes = []
        kernel.GetActiveProcessorGroupCount.restype = ctypes.c_uint16
        kernel.GetActiveProcessorCount.argtypes = [ctypes.c_uint16]
        kernel.GetActiveProcessorCount.restype = ctypes.c_uint32
        groups_count = kernel.GetActiveProcessorGroupCount()
        self.assertGreater(groups_count, 0)
        expected = [kernel.GetActiveProcessorCount(i) for i in range(groups_count)]
        result = topology.get_cpu_topology()
        self.assertEqual((result["status"], result["reason"]), ("available", None), result)
        self.assertEqual([g["logical_processor_count"] for g in result["groups"]], expected)
        self.assertEqual(result["logical_processor_count"], kernel.GetActiveProcessorCount(0xFFFF))
        self.assertGreater(result["physical_core_count"], 0)
        self.assertLessEqual(result["physical_core_count"], result["logical_processor_count"])
        self.assertEqual(sum(len(core["logical_processors"]) for core in result["cores"]),
                         result["logical_processor_count"])
        self.assertEqual(result["core_type"]["status"], "unknown")
        self.assertEqual(result["ccd"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
