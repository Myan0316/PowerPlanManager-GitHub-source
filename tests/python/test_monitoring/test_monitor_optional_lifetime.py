"""One CPU baseline survives releasing/reopening optional providers."""

import ctypes as C
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.monitoring.hardware import Counters, Monitor, Nvidia, Processor


class OptionalLifetimeTests(unittest.TestCase):
    def monitor(self):
        monitor=Monitor.__new__(Monitor)
        monitor.lock=threading.Lock()
        monitor.active=True
        monitor.previous=None
        monitor.zones={}
        monitor.denied=set()
        monitor.counters=Mock()
        monitor.nvidia=Mock()
        monitor.addresses=Mock()
        monitor.processors=(Processor*1)()
        monitor.power_info=Mock(return_value=1)
        monitor._desktop_cpu_history=True
        monitor._history_cpu_counters=None
        monitor._active_cpu_groups=Mock(return_value=1)
        monitor._optional_release_pending=False
        values=iter([(100,1000,100),(150,1100,200),(175,1200,300)])
        def times(idle,kernel,user):
            for ptr,value in zip((idle,kernel,user),next(values)):
                C.cast(ptr,C.POINTER(C.c_ulonglong)).contents.value=value
            return 1
        monitor.kernel=SimpleNamespace(GetSystemTimes=Mock(side_effect=times))
        return monitor

    def test_background_closes_optional_providers_once_and_preserves_times(self):
        m=self.monitor()
        pdh,nvml,addresses=m.counters,m.nvidia,m.addresses
        first=m.sample_cpu_history_only()
        self.assertNotIn("cpu",first) # first CPU-only sample is a warmup.
        for provider in (pdh,nvml,addresses):
            provider.close.assert_called_once()
        second=m.sample_cpu_history_only()
        self.assertEqual(second["cpu"],75)
        self.assertEqual(second["cpuHistoryBasis"],"single_group_system_times")
        m.power_info.assert_not_called()
        for provider in (pdh,nvml,addresses):
            provider.close.assert_called_once()
        self.assertIsNone(m.nvidia)
        # The next full view read reopens optional providers, but CPU history
        # continues from the previous raw single-group counters.
        with patch("core.monitoring.hardware.Counters",return_value=Mock(collect=Mock(return_value=False))), \
                patch("core.monitoring.hardware.Nvidia",return_value=Mock(read=Mock(return_value=[]))), \
                patch("core.monitoring.hardware.AdapterAddresses",return_value=Mock()):
            m._power=Mock(return_value=None)
            sample=m.sample()
        self.assertEqual(sample["cpuHistoryBasis"],"single_group_system_times")
        self.assertEqual(sample["cpu"],87.5)
        self.assertTrue(m.active)

    def test_failed_optional_close_is_retried_without_new_provider(self):
        m=self.monitor()
        old=m.nvidia
        old.close.side_effect=[OSError("closed uncertain"),None]
        m.sample_cpu_history_only()
        self.assertTrue(m._optional_release_pending)
        self.assertIs(m.nvidia,old)
        second=m.sample_cpu_history_only()
        self.assertEqual(second["cpuHistoryBasis"],"single_group_system_times")
        self.assertFalse(m._optional_release_pending)
        self.assertIsNone(m.nvidia)
        self.assertEqual(old.close.call_count,2)

    def test_real_provider_close_status_must_confirm_and_no_duplicate_reopen(self):
        def opened(_source, _user, pointer):
            pointer._obj.value = 123
            return 0
        pdh = SimpleNamespace(PdhOpenQueryW=Mock(side_effect=opened),
                              PdhAddEnglishCounterW=Mock(return_value=1),
                              PdhCloseQuery=Mock(side_effect=[5, 5, 0]),
                              PdhCollectQueryData=Mock(return_value=0))
        nvml = SimpleNamespace(nvmlInit_v2=Mock(return_value=0),
                               nvmlDeviceGetCount_v2=Mock(return_value=0),
                               nvmlShutdown=Mock(side_effect=[4, 4, 0]))
        with patch.object(C, "WinDLL", return_value=pdh, create=True), patch.object(C, "CDLL", return_value=nvml):
            counter, gpu = Counters(), Nvidia()
            m = self.monitor()
            m.counters, m.nvidia = counter, gpu
            m.sample_cpu_history_only()
            self.assertTrue(m._optional_release_pending)
            self.assertEqual(counter.query.value, 123)
            self.assertIs(gpu.dll, nvml)
            self.assertTrue(counter.close_uncertain and gpu.close_uncertain)
            self.assertFalse(counter.collect())
            self.assertEqual(gpu.read(), [])
            pdh.PdhCollectQueryData.assert_not_called()
            m._power=Mock(return_value=None)
            # Full view demand cannot create another provider while the old
            # native ownership remains unconfirmed.
            second=m.sample()
            self.assertEqual(second["cpu"],75)
            self.assertTrue(m._optional_release_pending)
            pdh.PdhOpenQueryW.assert_called_once()
            nvml.nvmlInit_v2.assert_called_once()
            third=m.sample_cpu_history_only()
            self.assertEqual(third["cpu"],87.5)
            self.assertFalse(m._optional_release_pending)
            self.assertIsNone(m.counters)
            self.assertIsNone(m.nvidia)
            self.assertEqual(pdh.PdhCloseQuery.call_count,3)
            self.assertEqual(nvml.nvmlShutdown.call_count,3)

    def test_post_init_setup_failure_retains_native_owners_until_success(self):
        def opened(_source, _user, pointer):
            pointer._obj.value = 123
            return 0
        pdh = SimpleNamespace(PdhOpenQueryW=Mock(side_effect=opened),
                              PdhAddEnglishCounterW=Mock(side_effect=OSError("setup")),
                              PdhCloseQuery=Mock(side_effect=[5,0]))
        nvml = SimpleNamespace(nvmlInit_v2=Mock(return_value=0),
                               nvmlDeviceGetCount_v2=Mock(side_effect=OSError("setup")),
                               nvmlShutdown=Mock(side_effect=[4,0]))
        with patch.object(C, "WinDLL", return_value=pdh, create=True), patch.object(C, "CDLL", return_value=nvml):
            counter, gpu = Counters(), Nvidia()
        self.assertEqual(counter.query.value,123)
        self.assertIs(gpu.dll,nvml)
        self.assertTrue(counter.close_uncertain and gpu.close_uncertain)
        counter.close()
        gpu.close()
        self.assertFalse(counter.close_uncertain or gpu.close_uncertain)
        self.assertIsNone(counter.query.value)
        self.assertIsNone(gpu.dll)


if __name__=="__main__":
    unittest.main()
