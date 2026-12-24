"""Portable CPU Set map checks; the real Windows read requires separate opt-in."""

import ctypes
import json
import os
import struct
import sysconfig
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import cpu_set_map, cpu_topology


def cpu_set(set_id, group, processor, tail=b""):
    # Other current fields contain intentionally nonzero or implausible data;
    # the map consumes only Id, Group and LogicalProcessorIndex.
    return struct.pack("<IIIHB", 32 + len(tail), 0, set_id, group, processor) + b"\xff" * 17 + tail


def topology(*groups):
    return {"status": "available", "reason": None, "source": cpu_topology.SOURCE, "schema_version": 1,
            "logical_processor_count": sum(len(numbers) for _, numbers in groups), "groups": [
                {"group_id": group, "processor_numbers": list(numbers), "logical_processor_count": len(numbers)}
                for group, numbers in groups]}


class CpuSetMapTests(unittest.TestCase):
    def evaluate(self, raw, active=None):
        if active is None:
            active = topology((0, [0]))
        return cpu_set_map.get_cpu_set_map(read_topology=lambda: active, read_records=lambda: raw)

    def assert_unavailable(self, output, reason):
        self.assertEqual((output["status"], output["reason"], output["rows"]), ("unavailable", reason, []))
        self.assertEqual(output["scope"], "system_home_processor_snapshot")

    def test_mapping_orders_coordinates_without_flattening_or_classification(self):
        first, second = range(64), range(16)
        native = (b"".join(cpu_set(9 + n * 71, 1, n) for n in reversed(second))
                  + struct.pack("<II3s", 11, 28, b"new")
                  + b"".join(cpu_set((2**32 - 1) - n * 97, 0, n, b"new-tail") for n in reversed(first)))
        active = topology((1, second), (0, first))
        result = self.evaluate(native, active)
        expected = ([{"cpu_set_id": (2**32 - 1) - n * 97, "group_id": 0, "processor_number": n} for n in first]
                    + [{"cpu_set_id": 9 + n * 71, "group_id": 1, "processor_number": n} for n in second])
        self.assertEqual(result, {"schema_version": 1, "status": "available", "reason": None,
                                  "source": "windows.get_system_cpu_set_information",
                                  "scope": "system_home_processor_snapshot", "rows": expected})
        self.assertEqual(len(result["rows"]), 80)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(self.evaluate(cpu_set(0, 0, 0))["rows"][0]["cpu_set_id"], 0)

    def test_false_positive_non_bijections_stay_unavailable(self):
        paired = topology((0, [0, 1]))
        for native, active, reason in (
            (cpu_set(7, 0, 0) + cpu_set(7, 0, 1), paired, "ambiguous_cpu_set_mapping"),
            (cpu_set(7, 0, 0) + cpu_set(8, 0, 0), paired, "ambiguous_cpu_set_mapping"),
            (cpu_set(7, 0, 0) * 2, topology((0, [0])), "ambiguous_cpu_set_mapping"),
            (cpu_set(7, 0, 0), paired, "cpu_set_topology_mismatch"),
            (cpu_set(7, 0, 0) + cpu_set(8, 1, 0), paired, "cpu_set_topology_mismatch"),
            (cpu_set(7, 0, 0) + cpu_set(8, 0, 1), topology((0, [0])), "cpu_set_topology_mismatch"),
        ):
            with self.subTest(reason=reason, native=native):
                self.assert_unavailable(self.evaluate(native, active), reason)

    def test_missing_and_malformed_variable_size_records_fail_closed(self):
        known = cpu_set(7, 0, 0)
        for invalid in (bytearray(known), b"x" * (cpu_set_map._MAX_BUFFER + 1), known[:-1], known + b"x",
                        struct.pack("<II", 0, 0), struct.pack("<II", 7, 100),
                        struct.pack("<II", 999, 100), struct.pack("<II", 24, 0) + bytes(16),
                        cpu_set(7, 0, 64)):
            with self.subTest(sample=repr(invalid[:40])):
                self.assert_unavailable(self.evaluate(invalid), "invalid_cpu_set_records")
        for none in (b"", struct.pack("<II", 8, 123)):
            self.assert_unavailable(self.evaluate(none), "cpu_sets_not_reported")

    def test_map_depends_on_two_valid_topology_reads_around_native_read(self):
        received = []
        def first_topology_then_changed():
            received.append("topology")
            return topology((0, [0 if len(received) == 1 else 1]))

        def native():
            received.append("cpu_sets")
            return cpu_set(77, 0, 0)

        result = cpu_set_map.get_cpu_set_map(read_topology=first_topology_then_changed, read_records=native)
        self.assert_unavailable(result, "topology_changed")
        self.assertEqual(received, ["topology", "cpu_sets", "topology"])
        native = Mock(return_value=cpu_set(77, 0, 0))
        available = topology((0, [0]))
        for bad in (None, {**available, "status": "unavailable"}, {**available, "schema_version": True},
                    {**available, "logical_processor_count": 2}, topology((0, [0, 0])),
                    topology((0, [0]), (0, [1])), topology((0, [False])), topology((0, [64]))):
            with self.subTest(bad=bad):
                result = cpu_set_map.get_cpu_set_map(read_topology=lambda: bad, read_records=native)
                self.assert_unavailable(result, "topology_unavailable")
        native.assert_not_called()
        after_failure = Mock(side_effect=[available, {**available, "status": "unavailable"}])
        result = cpu_set_map.get_cpu_set_map(read_topology=after_failure, read_records=native)
        self.assert_unavailable(result, "topology_unavailable")
        native.assert_called_once_with()

    def test_x64_platform_gates_and_missing_symbol_never_query_topology(self):
        active = Mock()
        with patch.object(cpu_set_map, "os", SimpleNamespace(name="posix")):
            self.assert_unavailable(cpu_set_map.get_cpu_set_map(read_topology=active), "unsupported_platform")
        with (patch.object(cpu_set_map, "os", SimpleNamespace(name="nt")),
              patch.object(ctypes, "WinDLL", create=True) as bind):
            with patch.object(ctypes, "sizeof", return_value=4):
                output = cpu_set_map.get_cpu_set_map(read_topology=active)
                self.assert_unavailable(output, "unsupported_process_width")
            with patch.object(ctypes, "sizeof", return_value=8):
                with patch.object(sysconfig, "get_platform", return_value="win-arm64"):
                    output = cpu_set_map.get_cpu_set_map(read_topology=active)
                    self.assert_unavailable(output, "unsupported_process_architecture")
                bind.assert_not_called()
                with patch.object(sysconfig, "get_platform", return_value="win-amd64"):
                    bind.return_value = SimpleNamespace()
                    output = cpu_set_map.get_cpu_set_map(read_topology=active)
                    self.assert_unavailable(output, "api_unavailable")
        active.assert_not_called()

    def test_actual_native_adapter_passes_null_process_and_zero_flags_and_trims_result(self):
        raw = cpu_set(702, 0, 0)
        capacities = []
        last_error = [0]

        def read(buffer, capacity, returned, process, flags):
            self.assertIsNone(process)
            self.assertEqual(flags, 0)
            size = ctypes.cast(returned, ctypes.POINTER(ctypes.c_uint32))
            self.assertEqual(size[0], 0)
            capacities.append(capacity)
            if capacity == 0:
                self.assertIsNone(buffer)
                size[0] = 16
            elif capacity < len(raw):
                size[0] = len(raw) + 11
            else:
                buffer[:len(raw)] = raw
                buffer[len(raw):] = b"\xff" * (capacity - len(raw))
                size[0] = len(raw)
                return 1
            last_error[0] = 122
            return 0

        lib = SimpleNamespace(GetSystemCpuSetInformation=read)
        with (patch.object(cpu_set_map, "os", SimpleNamespace(name="nt")),
              patch.object(sysconfig, "get_platform", return_value="win-amd64"),
              patch.object(ctypes, "sizeof", return_value=8),
              patch.object(ctypes, "WinDLL", return_value=lib, create=True) as bind,
              patch.object(ctypes, "get_last_error", side_effect=lambda: last_error[0], create=True)):
            output = cpu_set_map.get_cpu_set_map(read_topology=lambda: topology((0, [0])))
        bind.assert_called_once_with("kernel32.dll", winmode=0x800, use_last_error=True)
        self.assertEqual(tuple(read.argtypes), (ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_uint32))
        self.assertIs(read.restype, ctypes.c_int)
        self.assertEqual(capacities, [0, 16, 43])
        self.assertEqual(output["rows"], [{"cpu_set_id": 702, "group_id": 0, "processor_number": 0}])

    def test_query_caps_empty_length_and_native_errors_are_safe(self):
        for replies, reason in (
            ([(True, 0, 0)], "cpu_sets_not_reported"),
            ([(False, 122, 0)], "cpu_sets_not_reported"),
            ([(False, 122, 32), (True, 0, 0)], "cpu_sets_not_reported"),
            ([(False, 5, 0)], "native_query_failed"),
            ([(False, 122, 32), (False, 122, 32)], "invalid_cpu_set_records"),
            ([(False, 122, cpu_set_map._MAX_BUFFER + 1)], "invalid_cpu_set_records"),
            ([(False, 122, 32), (True, 0, 33)], "invalid_cpu_set_records"),
            ([(True, 0, 32)], "invalid_cpu_set_records"),
            ([(False, 122, 32), (False, 122, 64), (False, 122, 96), (False, 122, 128)], "native_query_failed"),
        ):
            with self.subTest(replies=replies):
                query = Mock(side_effect=replies)
                output = cpu_set_map.get_cpu_set_map(read_topology=lambda: topology((0, [0])),
                                                     read_records=lambda: cpu_set_map._collect_records(query))
                self.assert_unavailable(output, reason)
                self.assertEqual(query.call_count, len(replies))
        failed = Mock(side_effect=OSError("private system details"))
        output = cpu_set_map.get_cpu_set_map(read_topology=lambda: topology((0, [0])), read_records=failed)
        self.assert_unavailable(output, "native_query_failed")
        self.assertNotIn("private", str(output))


@unittest.skipUnless(os.environ.get("PPM_NATIVE_CPU_SET_MAP_READ_ONLY") == "1" and os.name == "nt"
                     and sysconfig.get_platform() == "win-amd64" and ctypes.sizeof(ctypes.c_void_p) == 8,
                     "requires a separately opted-in Windows x64 read-only run")
class WindowsCpuSetMapReadOnlyTests(unittest.TestCase):
    def test_native_map_covers_active_coordinates_and_the_calling_thread_home_coordinate(self):
        before, observed, after = (cpu_topology.get_cpu_topology(), cpu_set_map.get_cpu_set_map(),
                                   cpu_topology.get_cpu_topology())
        self.assertEqual((observed["status"], observed["reason"]), ("available", None), observed)
        self.assertEqual((before["status"], after["status"]), ("available", "available"))
        rows = observed["rows"]
        homes = {(row["group_id"], row["processor_number"]) for row in rows}
        for snapshot in (before, after):
            expected = {(group["group_id"], number) for group in snapshot["groups"]
                        for number in group["processor_numbers"]}
            self.assertEqual(homes, expected)
        self.assertEqual(len({row["cpu_set_id"] for row in rows}), len(rows))

        class ProcessorNumber(ctypes.Structure):
            _fields_ = [("group", ctypes.c_uint16), ("number", ctypes.c_uint8), ("reserved", ctypes.c_uint8)]

        operating_system = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        current = operating_system.GetCurrentProcessorNumberEx
        current.argtypes = [ctypes.POINTER(ProcessorNumber)]
        current.restype = None
        coordinate = ProcessorNumber()
        current(ctypes.byref(coordinate))
        # Merely checks that an instantaneous self-observation is contained;
        # not a claim of locked execution, availability or future placement.
        self.assertIn((coordinate.group, coordinate.number), homes)


if __name__ == "__main__":
    unittest.main()
