"""Mock the fixed native NVML device-memory query, not a hardware or GPU run."""

import copy
import ctypes as C
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from core import app_settings, hardware
from core.gpu_observations import NVML, PDH_GPU_ENGINE
from core.monitor_metrics import project_sample
from core.read_queries import ReadOnlyQueries
import query_cli

_GIB = 2**30
_PCI_A, _PCI_B = (0, 1, 0, 0), (0, 2, 0, 0)


def _bytes(total=24 * _GIB, used=3 * _GIB):
    return {"status": "available", "total_bytes": total, "used_bytes": used, "free_bytes": total - used}


class NvidiaMemoryTests(unittest.TestCase):
    def provider(self, memory, *, handles=(101, 202), read_temperature=False, pci_keys=None):
        visited = []

        def count(pointer):
            pointer._obj.value = len(handles)
            return 0

        def get_handle(index, pointer):
            pointer._obj.value = handles[index]
            return 0

        def name(_device, buffer, _size):
            buffer.value = b"Same GPU display name"
            return 0

        def memory_info(handle, pointer):
            visited.append(handle.value)
            self.assertIs(type(pointer._obj), hardware._NvmlMemoryV1)
            return memory(handle.value, pointer._obj)

        def temperature(device, _sensor, values):
            if callable(read_temperature):
                return read_temperature(device.value, values)
            values[0] = 40
            return 0

        def pci(device, pointer):
            key = pci_keys.get(device.value)
            if key is None:
                return 3
            pci = pointer._obj
            pci.domain, pci.bus, pci.device, function = key
            pci.bus_id = f"{pci.domain:08X}:{pci.bus:02X}:{pci.device:02X}.{function}".encode("ascii")
            return 0

        dll = SimpleNamespace(nvmlInit_v2=Mock(return_value=0), nvmlShutdown=Mock(return_value=0),
                              nvmlDeviceGetName=Mock(side_effect=name),
                              nvmlDeviceGetCount_v2=Mock(side_effect=count),
                              nvmlDeviceGetHandleByIndex_v2=Mock(side_effect=get_handle))
        if read_temperature:
            dll.nvmlDeviceGetTemperature = Mock(side_effect=temperature)
        if pci_keys is not None:
            dll.nvmlDeviceGetPciInfo_v3 = Mock(side_effect=pci)
        if memory is not None:
            dll.nvmlDeviceGetMemoryInfo = Mock(side_effect=memory_info)
        with patch.object(C, "CDLL", return_value=dll) as library:
            provider = hardware.Nvidia()
        library.assert_called_once_with("nvml.dll", winmode=0x800)
        return provider, dll, visited

    def test_exact_v1_abi_and_one_real_call_per_preexisting_native_handle(self):
        def memory(handle, row):
            if handle == 101:
                row.total, row.free, row.used = 24 * _GIB, 24 * _GIB, 0
            else:
                row.total, row.free, row.used = 8 * _GIB, 0, 8 * _GIB
            return 0

        provider, dll, visited = self.provider(memory)
        self.assertEqual(C.sizeof(hardware._NvmlMemoryV1), 24)
        self.assertEqual([getattr(hardware._NvmlMemoryV1, name).offset for name in ("total", "free", "used")],
                         [0, 8, 16])
        self.assertEqual(dll.nvmlDeviceGetMemoryInfo.argtypes,
                         [hardware.HANDLE, C.POINTER(hardware._NvmlMemoryV1)])
        self.assertIs(dll.nvmlDeviceGetMemoryInfo.restype, C.c_int)
        reads = provider.read()
        self.assertEqual(visited, [101, 202])
        self.assertEqual([gpu["vram"] for gpu in reads],
                         [{**_bytes(24 * _GIB, 0), "reason": None}, {**_bytes(8 * _GIB, 8 * _GIB), "reason": None}])
        self.assertEqual(reads[0]["name"], reads[1]["name"])
        provider.close()
        self.assertEqual(provider.read(), [])
        self.assertEqual(visited, [101, 202])
        dll.nvmlShutdown.assert_called_once_with()

    def test_optional_export_and_permission_errors_do_not_make_other_telemetry_unavailable(self):
        for result, reason in ((None, "unsupported"), (3, "unsupported"), (4, "permission_denied"),
                               (15, "read_failed"), (OSError("secret driver error"), "read_failed")):
            with self.subTest(reason=reason, result=result):
                def memory(_device, _row):
                    if isinstance(result, OSError):
                        raise result
                    return result
                provider, _, visited = self.provider(memory if result is not None else None,
                                                     handles=(101,), read_temperature=True)
                gpu, = provider.read()
                self.assertEqual(gpu["temperature"], 40)
                self.assertEqual(gpu["vram"], {"status": "unavailable", "reason": reason})
                self.assertEqual(visited, [] if result is None else [101])
                self.assertFalse(provider.denied)  # Per-metric failure, not all NVIDIA readings.
                provider.close()

    def _desktop_and_agent(self, status, handles):
        from desktop.api import PlanApi

        samples = []
        monitor_class = hardware.Monitor

        def monitor_factory(**kwargs):
            def memory(handle, row):
                if handle == 202:
                    return status
                row.total, row.free, row.used = 24 * _GIB, 24 * _GIB, 0
                return 0

            provider, dll, visited = self.provider(memory, handles=handles,
                                                  pci_keys={101: _PCI_A, 202: _PCI_B})
            monitor = monitor_class.__new__(monitor_class)
            monitor.lock = threading.Lock()
            monitor.active = True
            monitor.previous = None
            monitor.zones = {}
            monitor.denied = set()
            monitor.nvidia = provider
            monitor.counters = monitor.addresses = None
            monitor._cpu = monitor._power = monitor._temperature = Mock()
            samples.append((kwargs, dll, visited))
            return monitor

        reader = ReadOnlyQueries(clock=lambda: 10_100, supported=True)
        with (patch.object(hardware, "Monitor", side_effect=monitor_factory),
              patch.object(app_settings, "read_settings", return_value=copy.deepcopy(app_settings.DEFAULT)),
              patch.object(hardware.time, "time_ns", return_value=10_000_000_000)):
            api = PlanApi()
            session = api.begin_hardware()
            desktop = api.hardware_status(1, session)
            api.pause_hardware(2, session)
            denied = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: False,
                                       make_queries=lambda: reader)
            self.assertEqual((denied[0], len(samples)), (3, 1))
            code, agent = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: True,
                                            make_queries=lambda: reader)

        self.assertEqual(code, 0)
        self.assertEqual(desktop["sensorSnapshot"], agent["result"])
        self.assertEqual(desktop["gpuMemoryContractVersion"], 1)
        self.assertNotIn("gpuMemoryContractVersion", agent["result"])
        self.assertEqual([options for options, _, _ in samples], [{"desktop_cpu_history": True}, {}])
        for _, dll, visited in samples:
            self.assertEqual(visited, [value for value in handles if value])
            self.assertEqual(dll.nvmlDeviceGetHandleByIndex_v2.call_count, len(handles))
            self.assertEqual(dll.nvmlDeviceGetPciInfo_v3.call_count, len(visited))
            self.assertEqual(dll.nvmlDeviceGetName.call_count, len(visited))
            dll.nvmlShutdown.assert_called_once_with()
        return desktop, agent["result"]

    def test_failed_memory_only_device_is_distinct_from_no_device_across_desktop_and_agent(self):
        for status, reason in ((3, "unsupported"), (4, "permission_denied"), (15, "read_failed")):
            for handles in ((202,), (101, 202)):
                with self.subTest(status=status, handles=handles):
                    desktop, sensor = self._desktop_and_agent(status, handles)
                    gpu = desktop["gpu"]
                    rows = sensor["gpu_memory"]
                    self.assertEqual(len(gpu), len(handles))
                    self.assertEqual(len(rows), len(handles))
                    self.assertEqual(sensor["status"], "available" if len(handles) == 2 else "unavailable")
                    self.assertEqual([row["target"] for row in rows],
                                     [f"gpu.observation.{i}" for i in range(1, len(handles) + 1)])
                    missing = {"status": "unavailable", "reason": reason,
                               "total_bytes": None, "used_bytes": None, "free_bytes": None}
                    with self.subTest(reason=reason):
                        self.assertEqual(gpu[-1]["vram"], missing)
                        self.assertEqual({key: rows[-1][key] for key in missing}, missing)
                    self.assertEqual(gpu[-1]["sources"], {"vram": NVML})
                    self.assertFalse(rows[-1]["possible_duplicate"])
                    if len(handles) == 2:
                        self.assertEqual(rows[0]["used_bytes"], 0)
                        self.assertEqual(rows[0]["free_bytes"], 24 * _GIB)
                    self.assertNotIn("Same GPU display name", json.dumps(sensor))
                    for private in ("_nvml", "_pci", "00000000:02:00.0"):
                        self.assertNotIn(private, json.dumps(desktop))
                    self.assertFalse(any(row["target"].startswith("gpu.") for row in sensor["metrics"]))

    def test_empty_or_null_enumeration_never_invents_a_device(self):
        for handles in ((), (0,), (0, 0)):
            with self.subTest(handles=handles):
                desktop, sensor = self._desktop_and_agent(3, handles)
                self.assertEqual(desktop["gpu"], [])
                self.assertNotIn("gpu_memory", sensor)

    def test_driver_success_with_unwritten_or_inconsistent_fields_never_reuses_old_values(self):
        calls = 0

        def memory(_handle, row):
            nonlocal calls
            calls += 1
            row.total, row.free = 24 * _GIB, 24 * _GIB
            if calls == 1:
                row.used = 0
            if calls == 3:
                row.used = 3
            return 0

        provider, _, _ = self.provider(memory, handles=(101,), read_temperature=True)
        self.assertEqual(provider.read()[0]["vram"]["used_bytes"], 0)
        for _ in range(2):
            self.assertEqual(provider.read()[0]["vram"],
                             {"status": "unavailable", "reason": "invalid_memory_info"})
        provider.close()

    def test_repeated_device_handle_does_not_invent_a_separate_memory_balance(self):
        never = Mock(side_effect=AssertionError("ambiguous NVML identity"))
        provider, _, visited = self.provider(never, handles=(101, 101), read_temperature=True)
        self.assertEqual([gpu["vram"] for gpu in provider.read()],
                         [{"status": "unavailable", "reason": "ambiguous_device"}] * 2)
        self.assertEqual(visited, [])
        never.assert_not_called()
        provider.close()

    def test_complete_enumeration_blocks_known_duplicate_even_if_other_slot_is_unreadable(self):
        def memory(handle, row):
            if handle == 202:
                return 4  # Would deny memory; all its ordinary metrics below also fail.
            row.total, row.free, row.used = 24 * _GIB, 21 * _GIB, 3 * _GIB
            return 0

        def temperature(handle, values):
            if handle == 202:
                return 3
            values[0] = 40
            return 0

        for domain in (0, 13):
            with self.subTest(domain=domain):
                duplicate = (domain, 1, 0, 0)
                provider, _, visited = self.provider(memory, handles=(101, 202, 303),
                    read_temperature=temperature, pci_keys={101: duplicate, 202: duplicate})
                readings = provider.read()
                self.assertEqual(visited, [303])  # Reject before either disputed memory call.
                self.assertEqual(len(readings), 3)  # Do not lose the unobservable sibling.
                self.assertEqual([gpu["vram"]["status"] for gpu in readings],
                                 ["unavailable", "unavailable", "available"])
                self.assertEqual(readings[0]["temperature"], 40)
                self.assertNotIn("temperature", readings[1])
                self.assertEqual(readings[0]["_nvml_pci"], duplicate)
                self.assertEqual("_pci" in readings[0], domain == 0)
                merged = hardware.merge_gpus(readings, [{"_adapter": "private PDH", "usage": 17}],
                                             {"private PDH": _PCI_A})
                self.assertEqual(len(merged), 4)
                self.assertNotIn("usage", merged[0])
                self.assertNotIn("usage", merged[1])
                self.assertEqual(merged[-1]["usage"], 17)
                sample = {"sampledAt": 100, "gpu": merged}
                result = project_sample(sample, 105)
                query = ReadOnlyQueries(clock=lambda: 105, read_sample=lambda: sample, supported=True)
                code, agent = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: True,
                                                make_queries=lambda: query)
                self.assertEqual((code, agent["result"]), (0, result))
                a, b, c = result["gpu_memory"]
                self.assertEqual([a["reason"], b["reason"]], ["ambiguous_device", "ambiguous_device"])
                self.assertTrue(a["possible_duplicate"] and b["possible_duplicate"])
                self.assertEqual([a["used_bytes"], b["used_bytes"], c["used_bytes"]], [None, None, 3 * _GIB])
                self.assertNotIn("_nvml", json.dumps(result))
                self.assertNotIn("_nvml", json.dumps(merged))
                self.assertNotIn("private PDH", json.dumps(result))
                provider.close()

    def test_distinct_pci_domains_and_two_unknown_slots_do_not_create_false_nvml_duplicates(self):
        def memory(handle, row):
            row.total, row.free, row.used = 24 * _GIB, 24 * _GIB - handle, handle
            return 0

        provider, _, visited = self.provider(memory, handles=(101, 202, 303, 404),
            pci_keys={101: (9, 1, 0, 0), 202: _PCI_A})
        readings = provider.read()
        self.assertEqual(visited, [101, 202, 303, 404])
        self.assertNotIn("_pci", readings[0])
        self.assertNotIn("_nvml_pci", readings[2])
        self.assertNotIn("_nvml_pci", readings[3])
        self.assertFalse(any(gpu.get("_nvml_duplicate") for gpu in readings))
        merged = hardware.merge_gpus(readings, [{"_adapter": "a", "usage": 11}], {"a": _PCI_A})
        self.assertNotIn("usage", merged[0])  # Nonzero NVML domain cannot join an unspecified PDH domain.
        self.assertEqual(merged[1]["usage"], 11)
        self.assertEqual([gpu["vram"]["used_bytes"] for gpu in merged], [101, 202, 303, 404])
        provider.close()

    def test_missing_driver_does_not_create_memory_numbers_or_a_new_provider(self):
        monitor = hardware.Monitor.__new__(hardware.Monitor)
        monitor.denied = set()
        with patch.object(C, "CDLL", side_effect=OSError("private missing DLL")) as driver, \
                patch.object(hardware, "Counters"), patch.object(hardware, "AdapterAddresses"):
            monitor._start()
        self.assertIsNone(monitor.nvidia)
        driver.assert_called_once_with("nvml.dll", winmode=0x800)


class MemoryProjectionTests(unittest.TestCase):
    def snapshot(self, nvidia, pdh=(), addresses=None, *, now=105):
        gpu = hardware.merge_gpus(nvidia, pdh, addresses)
        return project_sample({"sampledAt": 100, "gpu": gpu}, now)

    def test_nameless_snapshot_slots_keep_all_three_exact_bytes_from_the_same_nvml_device(self):
        snapshots = self.snapshot([
            {"_pci": _PCI_A, "name": "PRIVATE model", "vram": _bytes(24 * _GIB, 0)},
            {"_pci": _PCI_B, "name": "PRIVATE model", "vram": _bytes(8 * _GIB, 8 * _GIB)},
        ], [{"_adapter": "PRIVATE LUID", "usage": 17}], {"PRIVATE LUID": _PCI_A})
        a, b = snapshots["gpu_memory"]
        self.assertEqual(snapshots["status"], "available")
        self.assertNotIn("PRIVATE", json.dumps(snapshots))
        self.assertEqual(snapshots["metrics"][-1]["source"], PDH_GPU_ENGINE)
        self.assertEqual((a["total_bytes"], a["used_bytes"], a["free_bytes"]), (24 * _GIB, 0, 24 * _GIB))
        self.assertEqual((b["total_bytes"], b["used_bytes"], b["free_bytes"]), (8 * _GIB, 8 * _GIB, 0))
        self.assertEqual([gpu["target"] for gpu in (a, b)], ["gpu.observation.1", "gpu.observation.2"])
        for entry in (a, b):
            self.assertEqual((entry["source"], entry["unit"], entry["observed_at_ms"]), (NVML, "B", 100))
            self.assertEqual((entry["identity_scope"], entry["memory_scope"]), ("snapshot_only", "device_framebuffer"))
            self.assertTrue(entry["used_includes_reserved"])
            self.assertFalse(entry["free_is_application_budget"])

    def test_failure_only_nvml_slot_does_not_trigger_a_new_windows_pci_query(self):
        address = Mock()
        address.get.return_value = _PCI_A
        windows = [{"_adapter": "private identity", "usage": 17}]
        readings = [{"_pci": _PCI_A, "vram": {"status": "unavailable", "reason": "permission_denied"}}]
        result = hardware.merge_gpus(readings, windows, address)
        address.get.assert_not_called()
        self.assertEqual(len(result), 2)
        self.assertEqual([gpu["sources"] for gpu in result], [{"vram": NVML}, {"usage": PDH_GPU_ENGINE}])
        self.assertTrue(all(gpu["possibleDuplicate"] for gpu in result))
        self.assertNotIn("private identity", json.dumps(result))
        # A real NVIDIA measurement still permits the same existing join.
        readings[0]["temperature"] = 40
        joined, = hardware.merge_gpus(readings, windows, address)
        address.get.assert_called_once_with("private identity")
        self.assertEqual(joined["vram"]["reason"], "permission_denied")
        self.assertEqual(joined["sources"], {"vram": NVML, "temperature": NVML, "usage": PDH_GPU_ENGINE})

    def test_unrelated_pdh_cannot_supply_or_overwrite_any_memory_numbers(self):
        snapshot = self.snapshot([{"_pci": _PCI_A, "vram": _bytes()}],
                                 [{"_adapter": "a", "usage": 16, "vram": _bytes(1, 0)},
                                  {"_adapter": "b", "usage": 0, "vram": _bytes(1, 0)}], {"a": _PCI_A, "b": _PCI_B})
        row, = snapshot["gpu_memory"]
        self.assertEqual(row["total_bytes"], 24 * _GIB)
        self.assertEqual(row["target"], "gpu.observation.1")
        pdh_only = self.snapshot([], [{"_adapter": "a", "usage": 0, "vram": _bytes()}])
        self.assertNotIn("gpu_memory", pdh_only)

    def test_partial_out_of_range_and_stale_sets_do_not_project_any_balance(self):
        for invalid in ({"used_bytes": True}, {"used_bytes": -1}, {"used_bytes": 0.0},
                        {"free_bytes": None}, {"total_bytes": 2**64 - 1}, {"free_bytes": 3}, {"total_bytes": 0}):
            with self.subTest(invalid=invalid):
                snapshot = self.snapshot([{"_pci": _PCI_A, "vram": {**_bytes(), **invalid}}])
                self.assertNotIn("gpu_memory", snapshot)
        for now, status in ((99, "unavailable"), (5101, "stale")):
            outdated = self.snapshot([{"vram": _bytes()}], now=now)
            self.assertEqual(outdated["status"], status)
            self.assertNotIn("gpu_memory", outdated)
        self.assertNotIn("gpu_memory", self.snapshot([{"vram": _bytes()}] * 33))

    def test_explicit_failure_and_repeated_pci_keep_no_capacity_values_and_no_private_details(self):
        snapshots = self.snapshot([
            {"_pci": _PCI_A, "temperature": 40, "vram": {"status": "unavailable", "reason": "permission_denied",
                                                        "raw": "PRIVATE", "total_bytes": 123}},
            {"_pci": _PCI_B, "temperature": 41, "vram": _bytes()},
            {"_pci": _PCI_B, "temperature": 42, "vram": _bytes(1, 0)},
        ])
        a, b, c = snapshots["gpu_memory"]
        self.assertEqual([row["reason"] for row in (a, b, c)], ["permission_denied", "ambiguous_device", "ambiguous_device"])
        self.assertEqual([row["possible_duplicate"] for row in (a, b, c)], [False, True, True])
        self.assertTrue(all(row[field] is None for row in (a, b, c)
                            for field in ("total_bytes", "used_bytes", "free_bytes")))
        self.assertNotIn("PRIVATE", json.dumps(snapshots))


if __name__ == "__main__":
    unittest.main()
