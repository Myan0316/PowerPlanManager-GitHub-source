"""Per-logical-processor utilization retains unknown rather than fabricating zeros."""
import ctypes
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import process_metrics as metrics
from core.scheduling.cpu_topology import _response

_read_native = metrics._read_core_times


def topology(numbers=(0, 1), group=0):
    return _response(groups=[{"group_id": group, "logical_processor_count": len(numbers),
                              "processor_numbers": list(numbers)}],
                     cores=[{"core_index": i, "smt": False, "efficiency_class": 0,
                             "logical_processors": [{"group_id": group, "processor_number": n}]}
                            for i, n in enumerate(numbers)])


class CoreMetricsTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.sampler = metrics.ProcessMetricsSampler(clock=lambda: self.now)
        self.sampler._cpu_count = 2
        self.topo = topology()
        self.reading = ((10, 20, 20), (5, 20, 10))
        topo = patch.object(metrics.cpu_topology, "get_cpu_topology", side_effect=lambda: self.topo)
        read = patch.object(metrics, "_read_core_times", side_effect=lambda count: self.reading)
        self.read_topo = topo.start()
        self.read_times = read.start()
        self.addCleanup(topo.stop)
        self.addCleanup(read.stop)

    def test_first_no_elapsed_and_counter_reset_unknown_but_real_zero_retained(self):
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.now += 1
        self.reading = ((20, 30, 20), (10, 25, 15))
        self.assertEqual(self.sampler._sample_per_core(), [0.0, 50.0])
        self.now += 1
        self.reading = ((1, 2, 3), (10, 25, 15))
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.now += 1
        self.reading = ((1, 4, 3), (10, 35, 15))
        self.assertEqual(self.sampler._sample_per_core(), [100.0, 100.0])

    def test_failure_and_stale_reset_baseline(self):
        self.sampler._sample_per_core()
        self.now += 11
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.read_times.side_effect = OSError("native failure")
        self.assertEqual(self.sampler._sample_per_core(), [])
        self.now += 1
        self.read_times.side_effect = lambda count: ((30, 40, 30), (20, 30, 30))
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.now += 1
        self.sampler._unavailable()
        self.assertEqual(self.sampler._sample_per_core(), [None, None])

    def test_mapping_inexact_never_interprets_dense_array(self):
        for bad in (topology((0, 2)), topology((0, 1), group=1), topology((0, 1, 2)),
                    _response("unavailable")):
            self.topo = bad
            self.read_times.reset_mock()
            self.assertEqual(self.sampler._sample_per_core(), [])
            self.read_times.assert_not_called()
        self.topo = topology()
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        self.now += 1
        self.topo["cores"][0]["efficiency_class"] = 3
        self.assertEqual(self.sampler._sample_per_core(), [None, None])
        clean = topology()
        self.read_topo.side_effect = [clean, self.topo]
        self.assertEqual(self.sampler._sample_per_core(), [])
        self.assertIsNone(self.sampler._prev_core_times)

    def test_native_requires_exact_filled_record_bytes(self):
        dll = Mock()
        def query(kind, arr, capacity, length):
            self.assertEqual(kind, 8)
            self.assertEqual(capacity, 2 * ctypes.sizeof(metrics.SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION))
            for row in arr:
                row.IdleTime, row.KernelTime, row.UserTime = 5, 10, 15
            length._obj.value = capacity
            return 0
        dll.NtQuerySystemInformation.side_effect = query
        with patch.object(metrics.ctypes, "WinDLL", return_value=dll, create=True):
            self.assertEqual(_read_native(2), ((5, 10, 15), (5, 10, 15)))
            for returned in (0, 1, ctypes.sizeof(metrics.SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION),
                             3 * ctypes.sizeof(metrics.SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION)):
                def wrong(kind, arr, capacity, length):
                    length._obj.value = returned
                    return 0
                dll.NtQuerySystemInformation.side_effect = wrong
                with self.assertRaises(OSError):
                    _read_native(2)
            dll.NtQuerySystemInformation.side_effect = None
            dll.NtQuerySystemInformation.return_value = -1
            with self.assertRaises(OSError):
                _read_native(2)
