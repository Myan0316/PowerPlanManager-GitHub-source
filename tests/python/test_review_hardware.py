"""R-07: independent GPU sources must not hide or misidentify each other."""
import ctypes as ct
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from core import hardware

NVIDIA = (0, 1, 0, 0)
INTEL = (0, 0, 2, 0)
AMD = (0, 3, 0, 0)
A = "0x00000000_0x00000011_phys_0"
B = "0x00000000_0x00000022_phys_0"


class GpuMergeTests(unittest.TestCase):
    def test_nvidia_single_gpu_joins_by_pci_not_list_position(self):
        native = [{"name": "NVIDIA", "_pci": NVIDIA, "usage": 7, "watts": 20}]
        result = hardware.merge_gpus(native, [{"_adapter": A, "usage": 30}], {A: NVIDIA})
        self.assertEqual([{"name": "NVIDIA", "usage": 7, "watts": 20,
                           "sources": {"usage": "nvidia.nvml", "watts": "nvidia.nvml"}}], result)
        self.assertEqual(NVIDIA, native[0]["_pci"])

    def test_intel_or_amd_single_gpu_keeps_zero_and_needs_no_vendor_library(self):
        for address in (INTEL, AMD):
            with self.subTest(address=address):
                result = hardware.merge_gpus([], [{"_adapter": A, "usage": 0}], {A: address})
                self.assertEqual(1, len(result))
                self.assertEqual(0, result[0]["usage"])
                self.assertNotIn("temperature", result[0])
                self.assertNotIn("note", result[0])

    def test_hybrid_keeps_other_gpu_and_fills_only_missing_nvml_usage(self):
        for address in (INTEL, AMD):
            for usage in (None, 0, 10):
                with self.subTest(address=address, usage=usage):
                    native = [{"_pci": NVIDIA, "temperature": 50, "usage": usage}]
                    windows = [{"_adapter": A, "usage": 60}, {"_adapter": B, "usage": 25}]
                    result = hardware.merge_gpus(native, windows, {A: address, B: NVIDIA})
                    self.assertEqual(2, len(result))
                    self.assertEqual(25 if usage is None else usage, result[0]["usage"])
                    self.assertEqual(50, result[0]["temperature"])
                    self.assertEqual(60, result[1]["usage"])
                    self.assertNotIn("temperature", result[1])
                    self.assertFalse(any("note" in gpu for gpu in result))

    def test_unrelated_known_adapters_do_not_merge(self):
        result = hardware.merge_gpus([{"_pci": NVIDIA, "clock": 900}],
                                     [{"_adapter": A, "usage": 40}], {A: AMD})
        self.assertEqual(2, len(result))
        self.assertNotIn("usage", result[0])
        self.assertNotIn("clock", result[1])
        self.assertFalse(any("note" in gpu for gpu in result))

    def test_unknown_identity_retains_both_sources_with_explicit_note(self):
        for native, addresses in (({"temperature": 44}, {A: NVIDIA, B: INTEL}),
                                  ({"_pci": NVIDIA, "temperature": 44}, None)):
            with self.subTest(native=native, addresses=addresses):
                result = hardware.merge_gpus([native], [{"_adapter": A, "usage": 12},
                                                       {"_adapter": B, "usage": 0}], addresses)
                self.assertEqual(3, len(result))
                self.assertNotIn("usage", result[0])
                self.assertEqual([12, 0], [gpu["usage"] for gpu in result[1:]])
                self.assertTrue(all("身份未关联" in gpu["note"] for gpu in result))
                self.assertTrue(all(not any(key.startswith("_") for key in gpu) for gpu in result))

    def test_duplicate_identity_is_not_arbitrarily_matched(self):
        result = hardware.merge_gpus([{"_pci": NVIDIA, "clock": 800}],
                                     [{"_adapter": A, "usage": 20}, {"_adapter": B, "usage": 30}],
                                     {A: NVIDIA, B: NVIDIA})
        self.assertEqual(3, len(result))
        self.assertTrue(all("note" in gpu for gpu in result))

    def test_engine_aggregation_retains_adapter_identity_and_rejects_invalid_values(self):
        samples = {"pid_1_luid_" + A + "_eng_0": 40,
                   "pid_2_luid_" + A + "_eng_0": 30,
                   "pid_3_luid_" + A + "_eng_1": 60,
                   "pid_4_luid_" + B + "_eng_0": 0,
                   "pid_5_luid_" + B + "_eng_1": float("inf"),
                   "pid_6_luid_" + B + "_eng_2": float("nan")}
        self.assertEqual([{"usage": 70, "_adapter": A}, {"usage": 0, "_adapter": B}],
                         hardware.engine_loads(samples, identified=True))

    def test_monitor_reads_pdh_when_nvml_already_has_data_and_releases_providers(self):
        monitor = hardware.Monitor.__new__(hardware.Monitor)
        monitor.lock = threading.Lock()
        monitor.active = True
        monitor.previous = None
        monitor.zones = {}
        monitor.denied = set()
        monitor._cpu = monitor._power = monitor._temperature = Mock()
        counters = monitor.counters = Mock()
        counters.collect.return_value = True
        counters.read.side_effect = lambda key: {"pid_1_luid_" + A + "_eng_0": 20} if key == "gpu" else {}
        nvidia = monitor.nvidia = Mock(denied=False)
        nvidia.read.return_value = [{"_pci": NVIDIA, "temperature": 45}]
        addresses = monitor.addresses = Mock()
        addresses.get.return_value = INTEL
        self.assertEqual(2, len(monitor.sample()["gpu"]))
        counters.read.assert_any_call("gpu")
        monitor.close()
        for provider in (counters, nvidia, addresses):
            provider.close.assert_called_once_with()
        self.assertFalse(monitor.active)
        self.assertIsNone(monitor.addresses)


class AdapterIdentityTests(unittest.TestCase):
    def provider(self, count=1, query_error=False, open_error=False):
        dll = SimpleNamespace()

        def open_adapter(pointer):
            opened = pointer._obj
            self.opened_luid = (opened.luid.low, opened.luid.high)
            opened.handle = 123
            return -1 if open_error else 0

        def query_adapter(pointer):
            query = pointer._obj
            self.assertEqual(123, query.handle)
            if query_error:
                raise OSError("adapter disappeared")
            if query.kind == 30:
                ct.cast(query.data, ct.POINTER(hardware.UINT)).contents.value = count
            elif query.kind == 6:
                address = ct.cast(query.data, ct.POINTER(hardware.AdapterAddress)).contents
                address.bus, address.device, address.function = 1, 0, 3
            else:
                self.fail("Unexpected KMT query")
            return 0

        dll.D3DKMTOpenAdapterFromLuid = Mock(side_effect=open_adapter)
        dll.D3DKMTQueryAdapterInfo = Mock(side_effect=query_adapter)
        dll.D3DKMTCloseAdapter = Mock(return_value=0)
        with patch.object(ct, "WinDLL", return_value=dll, create=True):
            return hardware.AdapterAddresses(), dll

    def test_native_layout_and_luid_high_low_order(self):
        self.assertEqual(8, ct.sizeof(hardware.Luid))
        self.assertEqual(12, ct.sizeof(hardware.OpenAdapter))
        self.assertEqual(12, ct.sizeof(hardware.AdapterAddress))
        self.assertEqual(68, ct.sizeof(hardware.PciInfo))
        self.assertEqual(24 if ct.sizeof(ct.c_void_p) == 8 else 16, ct.sizeof(hardware.QueryAdapter))
        provider, dll = self.provider()
        name = "0x89abcdef_0x12345678_phys_0"
        self.assertEqual((0, 1, 0, 3), provider.get(name))
        self.assertEqual((0x12345678, ct.c_int32(0x89abcdef).value), self.opened_luid)
        self.assertEqual((0, 1, 0, 3), provider.get(name))
        dll.D3DKMTOpenAdapterFromLuid.assert_called_once()
        dll.D3DKMTCloseAdapter.assert_called_once()
        self.assertEqual(123, dll.D3DKMTCloseAdapter.call_args.args[0]._obj.value)
        provider.close()
        self.assertFalse(provider.cache)

    def test_linked_or_unparseable_adapter_is_never_guessed(self):
        provider, dll = self.provider(count=2)
        self.assertIsNone(provider.get(A))
        dll.D3DKMTCloseAdapter.assert_called_once()
        for invalid in (A.replace("phys_0", "phys_1"), "a_phys_0", "0x123456789_0x1_phys_0"):
            self.assertIsNone(provider.get(invalid))
        dll.D3DKMTOpenAdapterFromLuid.assert_called_once()

    def test_failed_query_still_closes_and_keeps_pdh_data(self):
        provider, dll = self.provider(query_error=True)
        result = hardware.merge_gpus([{"_pci": NVIDIA, "clock": 300}],
                                     [{"_adapter": A, "usage": 20}], provider)
        self.assertEqual(2, len(result))
        self.assertEqual(20, result[1]["usage"])
        dll.D3DKMTCloseAdapter.assert_called_once()

    def test_failed_open_does_not_close_unowned_handle(self):
        provider, dll = self.provider(open_error=True)
        self.assertIsNone(provider.get(A))
        dll.D3DKMTCloseAdapter.assert_not_called()


class NvidiaIdentityTests(unittest.TestCase):
    def provider(self, domain=0, bus_id=b"00000000:01:00.3", name_error=False):
        def count(pointer):
            pointer._obj.value = 1
            return 0

        def handle(index, pointer):
            pointer._obj.value = 321
            return 0

        def name(device, buffer, size):
            if name_error:
                raise OSError("name unavailable")
            buffer.value = b"NVIDIA test GPU"
            return 0

        def pci(device, pointer):
            data = pointer._obj
            data.domain, data.bus, data.device, data.bus_id = domain, 1, 0, bus_id
            return 0

        def temperature(device, sensor, values):
            values[0] = 45
            return 0

        dll = SimpleNamespace(nvmlInit_v2=Mock(return_value=0),
                              nvmlDeviceGetCount_v2=Mock(side_effect=count),
                              nvmlDeviceGetHandleByIndex_v2=Mock(side_effect=handle),
                              nvmlDeviceGetName=Mock(side_effect=name),
                              nvmlDeviceGetPciInfo_v3=Mock(side_effect=pci),
                              nvmlDeviceGetTemperature=Mock(side_effect=temperature),
                              nvmlShutdown=Mock(return_value=0))
        with patch.object(ct, "CDLL", return_value=dll):
            return hardware.Nvidia(), dll

    def test_partial_nvml_metrics_keep_identity_and_pci_function(self):
        provider, dll = self.provider()
        data = provider.read()[0]
        self.assertEqual((0, 1, 0, 3), data["_pci"])
        self.assertEqual(45, data["temperature"])
        self.assertNotIn("usage", data)
        provider.close()
        self.assertEqual([], provider.read())
        dll.nvmlShutdown.assert_called_once_with()

    def test_other_domain_or_inconsistent_pci_address_is_not_associated(self):
        for kwargs in ({"domain": 1, "bus_id": b"00000001:01:00.3"},
                       {"bus_id": b"00000000:02:00.3"}, {"bus_id": b"invalid"}):
            with self.subTest(kwargs=kwargs):
                provider, _ = self.provider(**kwargs)
                self.assertNotIn("_pci", provider.read()[0])
                provider.close()

    def test_optional_name_failure_keeps_metrics_and_cleanup(self):
        provider, dll = self.provider(name_error=True)
        self.assertEqual(45, provider.read()[0]["temperature"])
        provider.close()
        dll.nvmlShutdown.assert_called_once_with()

    def test_missing_metric_does_not_turn_into_zero(self):
        provider, dll = self.provider()
        dll.nvmlDeviceGetTemperature.side_effect = OSError("no reading")
        gpu, = provider.read()
        self.assertNotIn("temperature", gpu)
        self.assertNotIn("usage", gpu)
        self.assertEqual(gpu["vram"], {"status": "unavailable", "reason": "unsupported"})
        provider.close()


if __name__ == "__main__":
    unittest.main()
