"""Offline fixtures for bounded, source-labelled, privacy-scoped inventory."""

import json
from pathlib import Path, PureWindowsPath
import stat
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.monitoring import hardware_inventory as inventory
from core.monitoring import hardware_inventory_windows as windows
from core.monitoring.hardware_inventory_windows import InventoryUnavailable


class InventoryFacts(unittest.TestCase):
    def test_memory_keeps_source_units_and_no_fabricated_channels_or_timings(self):
        def query(kind):
            return {
                "memory": [
                    {"DeviceLocator": "DIMM A", "Manufacturer": "Memory Maker", "PartNumber": "MODEL-ABC",
                     "Capacity": str(16 * 1024**3), "SMBIOSMemoryType": 34, "ConfiguredClockSpeed": 5600,
                     "Speed": 6000, "SerialNumber": "SECRET-SERIAL"},
                    {"DeviceLocator": "DIMM B", "Capacity": 16 * 1024**3, "ConfiguredClockSpeed": 0},
                ],
                "memory_arrays": [{"Use": 3, "MemoryDevices": 4}, {"Use": 4, "MemoryDevices": 2}],
            }[kind]
        record = inventory.scan_category("memory", query=query, clock=lambda: 100,
                                         memory=lambda:{"status":"unavailable","reason":"memory_provider_failed"})
        self.assertEqual(record["status"], "partial")
        first, second = [device["fields"] for device in record["devices"]]
        self.assertEqual(first["configured_clock_reported"]["value"], 5600)
        self.assertEqual(first["configured_clock_reported"]["unit"], "MHz")
        self.assertEqual(first["speed_raw"]["value"], 6000)
        self.assertIsNone(first["speed_raw"]["unit"])
        self.assertEqual(first["memory_type"]["value"], "DDR5")
        self.assertIsNone(second["configured_clock_reported"]["value"])
        self.assertEqual(record["summary"]["reported_installed_capacity"]["value"], 32 * 1024**3)
        self.assertEqual(record["summary"]["reported_slots"]["value"], 4)
        for field in ("channels", "runtime_timings", "runtime_voltage"):
            self.assertIsNone(record["summary"][field]["value"])
        self.assertNotIn("SECRET-SERIAL", json.dumps(record))

    def test_board_filters_oem_placeholders_and_path_shaped_values(self):
        value = inventory.scan_category("board", query=lambda _: [
            {"Manufacturer": "To Be Filled By O.E.M.", "Product": r"C:\Users\name\secret",
             "Version": "2.1", "SerialNumber": "forbidden", "UUID": "bad-uuid"}], clock=lambda: 100)
        fields = value["devices"][0]["fields"]
        self.assertIsNone(fields["manufacturer"]["value"])
        self.assertIsNone(fields["model"]["value"])
        self.assertEqual(fields["version"]["value"], "2.1")
        self.assertIsNone(value["summary"]["chipset"]["value"])
        self.assertNotIn("forbidden", json.dumps(value))

    def test_device_instance_ids_and_path_variants_are_not_shareable_facts(self):
        for bad in (r"PCI\VEN_1234&DEV_5678\random-id", "USB#VID_1234&PID_5678#instance",
                    "DISPLAY/ACME/123", "ROOT/device/identifier", "serial: SECRET",
                    "/home/name/file", "C:/Users/name", "abc 11111111-1111-4111-8111-111111111111"):
            with self.subTest(value=bad):
                result = inventory.scan_category("board", query=lambda _: [{"Product":bad}])
                self.assertIsNone(result["devices"][0]["fields"]["model"]["value"])
        valid = inventory.scan_category("board", query=lambda _: [{"Product":"ROG CROSSHAIR X870E HERO"}])
        self.assertEqual(valid["devices"][0]["fields"]["model"]["value"], "ROG CROSSHAIR X870E HERO")

    def test_cpu_topology_stays_native_and_missing_is_not_replaced_by_cim(self):
        value = inventory.scan_category("cpu", query=lambda _: [
            {"Name": "Test CPU", "NumberOfCores": 64, "Manufacturer": "Maker"}],
            topology=lambda: {"status":"available", "physical_core_count": 8, "logical_processor_count": 16},
            clock=lambda: 1)
        self.assertEqual(value["summary"]["physical_cores"]["value"], 8)
        self.assertEqual(value["summary"]["logical_processors"]["source"],
                         "windows.get_logical_processor_information_ex")
        failed = inventory.scan_category("cpu", query=lambda _: [{"Name": "Test CPU", "NumberOfCores": 64}],
                                         topology=lambda: {"status":"unavailable"})
        self.assertIsNone(failed["summary"]["physical_cores"]["value"])

    def test_cpu_and_system_native_facts_survive_cim_failure(self):
        def fail(_):
            raise InventoryUnavailable("timed_out")
        value = inventory.scan_category("system", query=fail,
                                         power=lambda: {"source":"ac", "battery_present": False})
        self.assertEqual(value["status"], "partial")
        self.assertEqual(value["reason"], "timed_out")
        self.assertIs(value["summary"]["battery_present"]["value"], False)

    def test_duplicate_adapter_names_are_separate_observations_and_no_vram(self):
        value = inventory.scan_category("adapters", query=lambda _: [
            {"Name":"GPU", "DriverVersion":"100", "AdapterRAM": 12, "PNPDeviceID":"forbidden"},
            {"Name":"GPU", "DriverVersion":"200", "AdapterRAM": 24}])
        self.assertEqual([device["key"] for device in value["devices"]], ["adapters.1", "adapters.2"])
        self.assertEqual([device["identity_scope"] for device in value["devices"]], ["snapshot_only"]*2)
        self.assertNotIn("forbidden", json.dumps(value))
        self.assertNotIn("AdapterRAM", json.dumps(value))
        monitor = inventory.scan_category("monitors", displays=lambda:[])
        self.assertEqual(monitor["status"], "unavailable")
        self.assertEqual(monitor["reason"], "no_instances")

    def test_failed_category_has_no_current_old_values_and_copy_drops_slot_part(self):
        calls = []
        def reader(category):
            calls.append(category)
            if len(calls) == 1:
                return inventory.scan_category(category, query=lambda _: [
                    {"DeviceLocator":"A", "PartNumber":"P1", "Capacity":1024, "Manufacturer":"M"}],
                    memory=lambda:{"status":"unavailable","reason":"memory_provider_failed"})
            raise InventoryUnavailable("timed_out")

        service = inventory.HardwareInventory(reader=reader)
        first = service.scan("memory")["categories"][0]
        self.assertEqual(service.summary_preview()["status"],"partial")
        share = service.summary_preview()["categories"][0]
        self.assertNotIn("slot_label", share["devices"][0])
        self.assertNotIn("part_number", share["devices"][0])
        self.assertNotIn("key", share["devices"][0])
        second = service.scan("memory")["categories"][0]
        self.assertEqual(second["devices"], [])
        self.assertEqual(second["previous"]["devices"], first["devices"])
        self.assertEqual(service.summary_preview()["categories"][0]["devices"], [])
        self.assertEqual(service.summary_preview()["status"], "unavailable")

    def test_concurrent_rescan_is_rejected_and_no_unbounded_workers(self):
        started, release = threading.Event(), threading.Event()
        def reader(category):
            started.set()
            if not release.wait(3):
                raise AssertionError("fixture timeout")
            return inventory.scan_category(category, query=lambda _: [], topology=lambda:{}, power=lambda:{})
        service = inventory.HardwareInventory(reader=reader)
        result = []
        thread = threading.Thread(target=lambda: result.append(service.scan("board")))
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(service.scan("cpu")["status"], "busy")
            self.assertEqual(service.summary_preview()["status"], "busy")
        finally:
            release.set()
            thread.join(3)
        self.assertEqual(result[0]["scan_id"], 1)
        self.assertEqual(service.scan("board")["scan_id"], 2)


class InventoryWindowsBoundary(unittest.TestCase):
    def run_query(self, result):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            with patch.object(windows, "_system_powershell", return_value=exe), patch.object(windows.os, "name", "nt"):
                with patch.object(windows.subprocess, "run") as run:
                    if isinstance(result, Exception):
                        run.side_effect = result
                    else:
                        run.return_value = result
                    value = windows.query_inventory("board")
                    args, options = run.call_args
                    command = args[0]
                    self.assertEqual(command[0], str(exe))
                    self.assertIn("-NoProfile", command)
                    self.assertIn("Get-CimInstance", command[-1])
                    self.assertNotIn("SerialNumber", command[-1])
                    self.assertNotIn("ComputerName", command[-1])
                    self.assertLessEqual(options["timeout"], 6)
                    self.assertNotIn("shell", options)
                    self.assertEqual(options["env"]["PSModulePath"], str(exe.parent / "Modules"))
                    self.assertEqual(options["env"]["SystemRoot"], str(root))
                    self.assertEqual(options["cwd"], str(exe.parent))
                    script = command[-1]
                    self.assertIn("if ($rows.Count -gt 128)", script)
                    self.assertIn("if ($value.Length -gt 200)", script)
                    self.assertIn("GetByteCount($json) -gt 262144", script)
                    self.assertLess(script.index("GetByteCount($json)"), script.index("[Console]::Write($json)"))
                    return value

    def test_native_system_directory_rejects_network_relative_and_removable(self):
        def kernel_for(path, drive_type):
            def read(buffer, size):
                buffer.value = path
                return len(path)
            return SimpleNamespace(GetSystemDirectoryW=Mock(side_effect=read), GetDriveTypeW=Mock(return_value=drive_type))
        valid = kernel_for(r"C:\Windows\System32", 3)
        self.assertEqual(windows._system_directory(valid), PureWindowsPath(r"C:\Windows\System32"))
        valid.GetDriveTypeW.assert_called_once_with("C:\\")
        for path, drive_type in ((r"\\server\share\System32", 3),
                                 (r"\\?\C:\Windows\System32", 3),
                                 (r"C:Windows\System32", 3),
                                 (r"C:\Windows\..\System32", 3),
                                 (r"X:\Windows\System32", 4),
                                 (r"E:\Windows\System32", 2)):
            with self.subTest(path=path), self.assertRaisesRegex(InventoryUnavailable, "provider_unavailable"):
                windows._system_directory(kernel_for(path, drive_type))

    def test_reparse_target_is_rejected_before_descendants(self):
        seen = []
        def fake_path(*parts):
            path = PureWindowsPath(*parts)
            def lstat():
                seen.append(str(path))
                attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT if path.name == "WindowsPowerShell" else 0
                return SimpleNamespace(st_file_attributes=attributes, st_mode=stat.S_IFDIR)
            return SimpleNamespace(lstat=lstat)

        with patch.object(windows, "_system_directory", return_value=PureWindowsPath(r"C:\Windows\System32")), \
                patch.object(windows, "Path", side_effect=fake_path):
            with self.assertRaisesRegex(InventoryUnavailable, "provider_unavailable"):
                windows._system_powershell()
        self.assertEqual(seen[-1], r"C:\Windows\System32\WindowsPowerShell")
        self.assertFalse(any("powershell.exe" in path.lower() for path in seen))

    def test_fixed_command_and_bounds(self):
        self.assertEqual(self.run_query(SimpleNamespace(returncode=0, stdout=b'[{"Product":"Model"}]')),
                         [{"Product":"Model"}])
        for result, reason in (
            (SimpleNamespace(returncode=5, stdout=b""), "permission_denied"),
            (SimpleNamespace(returncode=1, stdout=b"external error"), "provider_failed"),
            (SimpleNamespace(returncode=6, stdout=b""), "output_limit"),
            (SimpleNamespace(returncode=7, stdout=b""), "row_limit"),
            (SimpleNamespace(returncode=0, stdout=b'not json'), "invalid_provider_response"),
            (SimpleNamespace(returncode=0, stdout=b" " * (windows.MAX_OUTPUT + 1)), "output_limit"),
            (SimpleNamespace(returncode=0, stdout=json.dumps([{}] * 129).encode()), "row_limit"),
            (subprocess.TimeoutExpired("provider", 6), "timed_out"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(InventoryUnavailable, reason):
                self.run_query(result)
        with self.assertRaisesRegex(InventoryUnavailable, "unsupported_category"):
            windows.query_inventory("board; invoke")

if __name__ == "__main__":
    unittest.main()
