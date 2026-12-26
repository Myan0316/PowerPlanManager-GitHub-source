"""Read-only snapshot identity, precise creation time and cache isolation."""
import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import support
from core.scheduling import process_metrics as metrics


class InstanceMetricsTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.app1 = metrics.ApplicationObservation(r"c:\one\same.exe", "user1", 2)
        self.app2 = metrics.ApplicationObservation(r"c:\two\same.exe", "user1", 2)
        self.native = Mock()
        self.reader = Mock()
        self.reader.valid.return_value = True
        self.sampler = metrics.ProcessMetricsSampler(native=lambda: self.native,
            identity_factory=lambda: self.reader, clock=lambda: self.clock)
        self.sampler._cpu_count = 4

    def row(self, pid, created, total, memory, app):
        return ({"pid": pid, "name": "same.exe", "threads": 3, "system": False},
                (created, total, memory, app) if created is not None else None)

    def sample(self, *rows, increment=2):
        self.clock += increment
        self.native.rows.return_value = list(rows)
        return {r["pid"]: r for r in self.sampler.sample()["processes"]}

    def test_baseline_pid_reuse_and_distinct_same_name_applications(self):
        created = 132123456789012345
        first = self.sample(self.row(7, created, 10_000_000, 0, self.app1),
                            self.row(8, created + 1, 1, None, self.app2),
                            self.row(9, None, None, None, None))
        self.assertEqual(first[7]["creation_time"], str(created))
        self.assertIsNone(first[7]["cpu"])
        self.assertEqual(first[7]["memory_mb"], 0)
        self.assertIsNone(first[8]["memory_mb"])
        self.assertNotEqual(first[7]["application_key"], first[8]["application_key"])
        self.assertIsNone(first[9]["instance_key"])
        self.assertIsNone(first[9]["cpu"])
        self.assertIsNone(first[9]["operation_token"])
        self.assertEqual(first[9]["identity_status"], "unverified")
        self.assertNotIn("user1", repr(first))
        self.assertNotIn(r"c:\one", repr(first))
        second = self.sample(self.row(7, created, 30_000_000, 0, self.app1),
                             self.row(8, created + 5, 50_000_000, 5, self.app2))
        self.assertEqual(second[7]["cpu"], 25)
        self.assertEqual(second[7]["instance_key"], first[7]["instance_key"])
        self.assertEqual(second[7]["application_key"], first[7]["application_key"])
        self.assertNotEqual(second[7]["operation_token"], first[7]["operation_token"])
        self.assertNotEqual(second[7]["snapshot_version"], first[7]["snapshot_version"])
        self.assertIsNone(second[8]["cpu"])
        self.assertNotEqual(second[8]["instance_key"], first[8]["instance_key"])
        self.assertIsNone(self.sampler._observed_instance(first[8]["operation_token"], first[8]["snapshot_version"]))
        evidence = self.sampler._observed_instance(first[7]["operation_token"], first[7]["snapshot_version"])
        self.assertEqual(evidence, metrics.InstanceObservation(7, created, self.app1))
        self.assertIsNone(self.sampler._observed_instance(first[7]["operation_token"], second[7]["snapshot_version"]))

    def test_expiration_and_scope_loss_revoke_tokens_without_fabricating_cpu(self):
        one = self.sample(self.row(7, 100, 30, 10, self.app1))[7]
        self.clock += 31
        self.assertIsNone(self.sampler._observed_instance(one["operation_token"], one["snapshot_version"]))
        two = self.sample(self.row(7, 100, 20, 10, self.app1))[7]
        self.assertIsNone(two["cpu"])  # backwards cumulative counter, not zero utilization
        self.reader.valid.return_value = False
        three = self.sample(self.row(7, 100, 20, 10, self.app1))[7]
        self.assertEqual(three["identity_status"], "unverified")
        self.assertIsNone(three["operation_token"])
        self.assertEqual(three["instance_key"], one["instance_key"])
        self.assertEqual(three["cpu"], 0)  # measured zero delta, independent of application admission
        self.assertIsNone(self.sampler._observed_instance(two["operation_token"], two["snapshot_version"]))

    def test_failed_scan_discards_old_cpu_baseline_and_tokens(self):
        one = self.sample(self.row(7, 100, 30, 10, self.app1))[7]
        self.native.rows.side_effect = OSError("read unavailable")
        self.assertEqual(self.sampler.sample()["status"], "unavailable")
        self.assertIsNone(self.sampler._observed_instance(one["operation_token"], one["snapshot_version"]))
        self.native.rows.side_effect = None
        two = self.sample(self.row(7, 100, 100, 10, self.app1))[7]
        self.assertIsNone(two["cpu"])


class NativeMetricsReadTests(unittest.TestCase):
    def test_same_live_query_handle_and_exact_name_required(self):
        native = object.__new__(metrics._WindowsMetrics)
        native.open = Mock(return_value=44)
        native.pid = Mock(return_value=7)
        native.wait = Mock(return_value=0x102)
        native.close = Mock(return_value=True)
        native.memory = Mock(return_value=False)
        def times(h, created, exited, kernel, user):
            created._obj.dwHighDateTime = 12345678
            created._obj.dwLowDateTime = 4242
            kernel._obj.dwLowDateTime = 5
            user._obj.dwLowDateTime = 10
            return True
        def image(h, flags, buf, size):
            buf.value = r"C:\One\same.exe"
            size._obj.value = len(buf.value)
            return True
        native.times, native.image = Mock(side_effect=times), Mock(side_effect=image)
        app = metrics.ApplicationObservation(r"c:\one\same.exe", "same-user", 2)
        reader = Mock()
        reader.target.return_value = app
        result = native._read(7, "same.exe", reader)
        self.assertEqual(result, ((12345678 << 32) | 4242, 15, None, app))
        native.open.assert_called_once_with(metrics.PROCESS_QUERY_AND_WAIT, False, 7)
        reader.target.assert_called_once_with(44, 7, "same.exe")
        native.close.assert_called_once_with(44)
        self.assertIsNone(native._read(7, "other.exe", reader))
        native.wait.side_effect = (0x102, 0)
        self.assertIsNone(native._read(7, "same.exe", reader))
        self.assertEqual(native.close.call_count, 3)


class ApplicationEvidenceTests(unittest.TestCase):
    def test_only_same_ordinary_scope_and_matching_path_can_be_observed(self):
        from unittest.mock import patch
        from desktop.scheduling import process_instance_observation as observation

        caller = SimpleNamespace(sid="local-user", session=5)
        native = SimpleNamespace(kernel=SimpleNamespace(QueryFullProcessImageNameW=Mock()))
        with patch.object(observation.token, "_windows_apis", return_value=native), \
             patch.object(observation, "ordinary_caller", return_value=caller) as ordinary, \
             patch.object(observation, "_Eligibility") as eligibility:
            reader = observation.ProcessInstanceObserver()
            eligibility.return_value.path.return_value = r"C:\Apps\same.exe"
            self.assertEqual(reader.target(44, 7, "same.exe"),
                             metrics.ApplicationObservation(r"c:\apps\same.exe", "local-user", 5))
            eligibility.return_value.path.assert_called_once_with(44, caller, 7)
            self.assertTrue(reader.valid())
            self.assertIsNone(reader.target(44, 7, "different.exe"))
            eligibility.return_value.path.return_value = None  # denied/protected/cross-session
            self.assertIsNone(reader.target(44, 7, "same.exe"))
            ordinary.return_value = SimpleNamespace(sid="local-user", session=6)
            self.assertFalse(reader.valid())
            ordinary.return_value = None
            denied = observation.ProcessInstanceObserver()
            self.assertIsNone(denied.target(44, 7, "same.exe"))
            self.assertFalse(denied.valid())
