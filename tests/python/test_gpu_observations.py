"""GPU measurements exposed to Agent are the same facts as the desktop."""

import copy
import json
import threading
import unittest
from unittest.mock import Mock, call, patch

import support
from core import app_settings, hardware
from core.gpu_observations import NVML, PDH_GPU_ENGINE
from core.monitor_metrics import project_sample
from core.read_queries import ReadOnlyQueries
from desktop.api import PlanApi
import query_cli


PCI = (0, 1, 0, 0)
OTHER = (0, 2, 0, 0)
PCI_LUID = "private-pci-adapter"
OTHER_LUID = "private-other-adapter"


def gpu_rows(snapshot):
    return [row for row in snapshot["metrics"] if row["target"].startswith("gpu.")]


class GpuObservationsTests(unittest.TestCase):
    def sample(self, windows=None, addresses=None):
        return {"sampledAt": 10_000, "thermal": 47, "gpu": hardware.merge_gpus(
            [{"_pci": PCI, "name": "private GPU model", "temperature": 61,
              "clock": 700, "watts": 0, "uuid": "private UUID"}],
            [{"_adapter": PCI_LUID, "usage": 28}] if windows is None else windows,
            {PCI_LUID: PCI} if addresses is None else addresses)}

    def test_mixed_source_matches_desktop_and_agent_without_leaking_identity(self):
        reading = self.sample()
        monitor = Mock()
        monitor.sample.return_value = reading
        reader = ReadOnlyQueries(clock=lambda: 10_100, read_sample=monitor.sample, supported=True)
        with (patch.object(hardware, "Monitor", return_value=monitor),
                patch.object(app_settings, "read_settings", return_value=copy.deepcopy(app_settings.DEFAULT)),
                patch("desktop.api.time.time_ns", return_value=10_100_000_000)):
            api = PlanApi()
            session = api.begin_hardware()
            payload = api.hardware_status(1, session)
            api.pause_hardware(2, session)
        code, result = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: True,
                                         make_queries=lambda: reader)
        self.assertEqual(code, 0)
        self.assertEqual(monitor.sample.call_count, 2)
        monitor.close.assert_called_once_with()
        self.assertEqual(payload["sensorSnapshot"], result["result"])
        rows = gpu_rows(result["result"])
        self.assertEqual({row["target"] for row in rows}, {"gpu.observation.1"})
        self.assertEqual({(row["metric"], row["source"], row["unit"], row["value"]) for row in rows},
                         {("busiest_engine_utilization", PDH_GPU_ENGINE, "%", 28),
                          ("temperature", NVML, "°C", 61), ("graphics_clock", NVML, "MHz", 700),
                          ("power", NVML, "W", 0)})
        self.assertTrue(all(row["identity_scope"] == "snapshot_only" and
                            row["time_basis"] == "snapshot_read_start" and
                            not row["possible_duplicate"] and row["observed_at_ms"] == 10_000
                            for row in rows))
        self.assertEqual(payload["gpu"][0]["usage"], rows[0]["value"])
        self.assertNotIn("private", json.dumps(result, allow_nan=False))
        self.assertIsNone(next(row for row in result["result"]["metrics"]
                               if row["target"] == "cpu.package")["value"])

    def test_existing_authorized_single_sample_shares_anonymous_gpu_memory_with_desktop(self):
        sampled = {"sampledAt": 10_000, "gpu": hardware.merge_gpus(
            [{"_pci": PCI, "name": "private model", "vram": {"status": "available",
               "total_bytes": 24 * 2**30, "used_bytes": 4 * 2**30, "free_bytes": 20 * 2**30}}], [])}
        monitor = Mock()
        monitor.sample.return_value = sampled
        reader = ReadOnlyQueries(clock=lambda: 10_100, read_sample=monitor.sample, supported=True)
        with (patch.object(hardware, "Monitor", return_value=monitor),
                patch.object(app_settings, "read_settings", return_value=copy.deepcopy(app_settings.DEFAULT)),
                patch("desktop.api.time.time_ns", return_value=10_100_000_000)):
            api = PlanApi()
            session = api.begin_hardware()
            desktop = api.hardware_status(1, session)["sensorSnapshot"]
            api.pause_hardware(2, session)
        self.assertEqual(monitor.sample.call_count, 1)
        denied = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: False, make_queries=lambda: reader)
        self.assertEqual(denied[0], 3)
        self.assertEqual(monitor.sample.call_count, 1)
        code, result = query_cli.execute(["get_sensor_snapshot"], allowed=lambda: True, make_queries=lambda: reader)
        self.assertEqual(code, 0)
        self.assertEqual(monitor.sample.call_count, 2)
        self.assertEqual(desktop, result["result"])
        self.assertEqual(result["result"]["gpu_memory"][0]["free_bytes"], 20 * 2**30)
        self.assertNotIn("private model", json.dumps(result, allow_nan=False))
        self.assertEqual(gpu_rows(desktop), [])

    def test_keep_zero_nvml_utilization_not_the_different_pdh_metric(self):
        reading = hardware.merge_gpus([{"_pci": PCI, "usage": 0}],
                                      [{"_adapter": PCI_LUID, "usage": 90}], {PCI_LUID: PCI})
        row, = gpu_rows(project_sample({"sampledAt": 10_000, "gpu": reading}, 10_100))
        self.assertEqual((row["metric"], row["source"], row["value"]), ("kernel_utilization", NVML, 0))

    def test_known_unrelated_adapters_are_separate_and_unknown_alias_is_marked(self):
        windows = [{"_adapter": PCI_LUID, "usage": 21}, {"_adapter": OTHER_LUID, "usage": 0}]
        for addresses, duplicated in (({PCI_LUID: PCI, OTHER_LUID: OTHER}, False),
                                      ({PCI_LUID: PCI}, True), ({}, True)):
            with self.subTest(addresses=addresses):
                rows = gpu_rows(project_sample(self.sample(windows, addresses), 10_100))
                self.assertEqual({row["possible_duplicate"] for row in rows}, {duplicated})
                load = next(row for row in rows if row["value"] == 0 and row["unit"] == "%")
                self.assertNotEqual(load["target"], rows[0]["target"])

    def test_both_pdh_slots_are_marked_when_they_share_a_pci_unrelated_to_nvml(self):
        windows = [{"_adapter": PCI_LUID, "usage": 21}, {"_adapter": OTHER_LUID, "usage": 0}]
        rows = gpu_rows(project_sample(self.sample(windows, {PCI_LUID: OTHER, OTHER_LUID: OTHER}), 10_100))
        pdh = [row for row in rows if row["source"] == PDH_GPU_ENGINE]
        self.assertEqual({row["value"] for row in pdh}, {0, 21})
        self.assertEqual(len({row["target"] for row in pdh}), 2)
        self.assertTrue(all(row["possible_duplicate"] for row in pdh))
        self.assertFalse(any(row["possible_duplicate"] for row in rows if row["source"] == NVML))

    def test_both_nvml_slots_are_marked_when_they_share_a_pci_without_pdh(self):
        reading = hardware.merge_gpus(
            [{"_pci": PCI, "temperature": 55}, {"_pci": PCI, "temperature": 61}], [])
        rows = gpu_rows(project_sample({"sampledAt": 10_000, "gpu": reading}, 10_100))
        self.assertEqual({row["value"] for row in rows}, {55, 61})
        self.assertEqual(len({row["target"] for row in rows}), 2)
        self.assertTrue(all(row["source"] == NVML and row["possible_duplicate"] for row in rows))

    def pdh_only_agent_read(self, readings):
        monitor = hardware.Monitor.__new__(hardware.Monitor)
        monitor.lock = threading.Lock()
        monitor.active = True
        monitor.previous = None
        monitor.zones = {}
        monitor.denied = set()
        monitor._cpu = monitor._power = monitor._temperature = Mock()
        counters = monitor.counters = Mock()
        counters.collect.return_value = True
        counters.read.side_effect = [{}, {}, readings]
        monitor.nvidia = None
        addresses = monitor.addresses = Mock()
        with (patch.object(hardware, "Monitor", return_value=monitor) as open_monitor,
                patch.object(hardware.time, "time_ns", return_value=10_000_000_000)):
            rows = gpu_rows(ReadOnlyQueries(clock=lambda: 10_100, supported=True).get_sensor_snapshot())
        open_monitor.assert_called_once_with()
        counters.collect.assert_called_once_with()
        self.assertEqual(counters.read.call_args_list, [call("performance"), call("thermal"), call("gpu")])
        addresses.get.assert_not_called()
        addresses.close.assert_called_once_with()
        counters.close.assert_called_once_with()
        return rows

    def test_pdh_only_agent_query_does_not_add_polls_or_identity_reads(self):
        row, = self.pdh_only_agent_read({"pid_1_luid_0x0_0x1_phys_0_eng_0": 20})
        self.assertEqual((row["source"], row["value"]), (PDH_GPU_ENGINE, 20))

    def test_invalid_pdh_instance_does_not_become_saturated_agent_utilization(self):
        rows = self.pdh_only_agent_read({
            # A: two valid distinct engines; sum per engine, then pick the busiest.
            "pid_1_luid_0x0_0x1_phys_0_eng_0": 55,
            "pid_2_luid_0x0_0x1_phys_0_eng_0": 40,
            "pid_1_luid_0x0_0x1_phys_0_eng_1": 90,
            "pid_3_luid_0x0_0x1_phys_0_eng_1": 1e300,
            # B: valid values individually, cap only after aggregation.
            "pid_1_luid_0x0_0x2_phys_0_eng_0": 100,
            "pid_2_luid_0x0_0x2_phys_0_eng_0": 35,
            # C: no valid counter, so do not surface a synthetic 100 or 0.
            "pid_1_luid_0x0_0x3_phys_0_eng_0": 101,
            "pid_2_luid_0x0_0x3_phys_0_eng_0": 1e300,
            "pid_3_luid_0x0_0x3_phys_0_eng_0": float("nan"),
            "pid_4_luid_0x0_0x3_phys_0_eng_0": -1,
            "pid_5_luid_0x0_0x3_phys_0_eng_0": True,
        })
        self.assertEqual([(row["metric"], row["source"], row["value"]) for row in rows],
                         [("busiest_engine_utilization", PDH_GPU_ENGINE, 95),
                          ("busiest_engine_utilization", PDH_GPU_ENGINE, 100)])

    def test_rejected_vendor_fields_do_not_displace_valid_pdh_usage(self):
        reading = hardware.merge_gpus(
            [{"_pci": PCI, "usage": 101, "clock": float("inf"), "watts": True, "temperature": 61}],
            [{"_adapter": PCI_LUID, "usage": 3, "temperature": 55}], {PCI_LUID: PCI})
        self.assertEqual(reading[0]["usage"], 3)
        self.assertNotIn("clock", reading[0])
        self.assertNotIn("watts", reading[0])
        rows = gpu_rows(project_sample({"sampledAt": 10_000, "gpu": reading}, 10_100))
        self.assertEqual([(row["source"], row["value"]) for row in rows],
                         [(PDH_GPU_ENGINE, 3), (NVML, 61)])

    def test_malformed_source_and_unavailable_or_stale_values_do_not_get_promoted(self):
        read_sample = Mock(side_effect=[self.sample(), {"sampledAt": 10_000, "gpu": []},
            {"sampledAt": 10_000, "gpu": [{"temperature": 55}, {"temperature": 40, "usage": 40,
                                          "sources": {"temperature": PDH_GPU_ENGINE, "usage": "private"}}]},
            {**self.sample(), "sampledAt": 5000}])
        reader = ReadOnlyQueries(clock=lambda: 10_100, read_sample=read_sample, supported=True)
        self.assertTrue(gpu_rows(reader.get_sensor_snapshot()))
        self.assertFalse(gpu_rows(reader.get_sensor_snapshot()))
        self.assertFalse(gpu_rows(reader.get_sensor_snapshot()))
        stale = reader.get_sensor_snapshot()
        self.assertEqual((stale["status"], stale["metrics"]), ("stale", []))

    def test_bounded_query_and_capabilities_do_not_probe(self):
        sample = self.sample()
        sample["gpu"] *= 40
        projected = project_sample(sample, 10_100)
        self.assertFalse(gpu_rows(projected))
        row, = [row for row in projected["metrics"] if row["target"] == "gpu"]
        self.assertEqual((row["status"], row["reason"]), ("unavailable", "gpu_observation_limit"))
        read_sample = Mock()
        for supported, candidates in ((True, [PDH_GPU_ENGINE, NVML]), (False, [])):
            reader = ReadOnlyQueries(read_sample=read_sample, supported=supported)
            report = reader.get_capabilities()
            self.assertEqual(report["gpu_sensor_source_candidates"], candidates)
            self.assertFalse(report["enhanced_monitoring"])
        read_sample.assert_not_called()


if __name__ == "__main__":
    unittest.main()
