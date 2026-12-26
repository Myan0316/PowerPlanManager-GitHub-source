import copy
import ctypes as ct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.common import app_settings
from core.monitoring import hardware, monitor_active_plan
from desktop.app.api import PlanApi


A = "00000001-1111-1111-1111-000000000001"
B = "00000001-1111-1111-1111-000000000002"
_NATIVE_MONITOR = hardware.Monitor


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.now = 10000
        self.observed_at = self.now
        self.raw_supply = "ac"
        self.raw_value = 10
        self.plan = A
        self.call_order = []
        self.total = self.idle = 0

        def read_plan():
            self.call_order.append("plan")
            return self.plan

        self.native = self.enterContext(patch.object(monitor_active_plan, "read", side_effect=read_plan))
        self.monitor = Mock()
        self.monitor.sample.side_effect = self.raw

        def qualified():
            self.call_order.append("qualified_sample")
            self.total += 1000
            self.idle += 1000 - self.raw_value * 10
            return self.raw(), self.raw_supply, (self.total, self.idle)

        self.monitor.sample_with_power_evidence.side_effect = qualified
        self.factory = self.enterContext(patch.object(hardware, "Monitor", return_value=self.monitor))
        self.enterContext(patch("desktop.app.api.time.time_ns", side_effect=lambda: self.now * 1_000_000))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.api = PlanApi()
        self.session = self.api.begin_hardware()
        self.generation = 1

    def raw(self):
        return {"sampledAt": self.observed_at, "gpu": [], "cpu": self.raw_value,
                "power": {"ac": "接通电源", "battery": "使用电池"}.get(self.raw_supply)}

    def tick(self, at, value=10):
        self.now = self.observed_at = at
        self.raw_value = value
        return self.api.hardware_status(self.generation, self.session)

    def begin(self, *, confirmed=True):
        return self.api.begin_monitor_comparison(self.generation, self.session, "utilization", 6000, confirmed)

    def first_window(self):
        self.tick(10000)
        self.assertEqual(self.begin()["status"], "armed_before")
        for at in (10010, 12010, 14010, 16010):
            state = self.tick(at)["comparison"]
        self.assertEqual(state["status"], "ready_after")
        return state

    def test_default_never_reads_extra_and_command_does_not_wake_monitor(self):
        self.assertIsNone(self.begin())
        self.factory.assert_not_called()
        self.native.assert_not_called()
        first = self.tick(10000)
        self.assertNotIn("comparison", first)
        self.assertIsNone(self.begin(confirmed=1))
        self.assertIsNone(self.api.begin_monitor_comparison(2, self.session, "utilization", 4000, True))
        self.assertIsNone(self.api.begin_monitor_comparison(1, True, "utilization", 4000, True))
        with self.assertRaises(ValueError):
            self.api.begin_monitor_comparison(1, self.session, "temperature", 6000, True)
        for metric in ("mean_frequency", "peak_frequency"):
            with self.subTest(metric=metric), self.assertRaises(ValueError):
                self.api.begin_monitor_comparison(1, self.session, metric, 6000, True)
        with self.assertRaises(ValueError):
            self.api.begin_monitor_comparison(1, self.session, "utilization", 4000, True)
        self.native.assert_not_called()
        self.monitor.sample.assert_called_once_with()
        self.monitor.sample_with_power_evidence.assert_not_called()

    def test_focus_revision_revokes_comparison_without_pausing_passive_reads(self):
        self.tick(10000)
        self.assertEqual(self.begin()["status"], "armed_before")
        self.api.suspend_monitor_comparison(self.generation, self.session, 1)
        self.assertIsNone(self.begin())
        self.now = self.observed_at = 12000
        # Native requests queued before the blur must not revive the epoch.
        late = self.api.hardware_status(self.generation, self.session, 0, True)
        self.assertEqual(late["cpu"], 10)
        self.assertNotIn("comparison", late)
        self.assertNotIn("comparison", self.api.hardware_status(self.generation, self.session, 1, False))
        self.native.assert_not_called()
        self.monitor.close.assert_not_called()
        self.now = self.observed_at = 14000
        self.api.hardware_status(self.generation, self.session, 2, True)
        self.api.suspend_monitor_comparison(self.generation, self.session, 1)
        self.assertIsNone(self.begin())
        self.assertEqual(self.api.begin_monitor_comparison(
            self.generation, self.session, "utilization", 6000, True, 2)["status"], "armed_before")

    def test_two_windows_read_only_brackets_and_waiting_does_not_poll(self):
        before = self.first_window()
        self.assertEqual(self.call_order, ["plan", "qualified_sample", "plan"] * 4)
        self.assertEqual(self.native.call_count, 8)
        idle = self.tick(17000)["comparison"]
        self.assertEqual(idle, before)
        self.plan = B
        self.assertIsNone(self.api.continue_monitor_comparison(
            self.generation, self.session, before["ticket"], False))
        armed = self.api.continue_monitor_comparison(
            self.generation, self.session, before["ticket"], True)
        self.assertEqual(armed["status"], "armed_after")
        self.assertEqual(self.native.call_count, 8)
        for at in (17010, 19010, 21010, 23010):
            payload = self.tick(at, value=20)
        self.assertEqual(self.call_order, ["plan", "qualified_sample", "plan"] * 8)
        self.assertEqual(payload["comparison"]["status"], "completed")
        self.assertEqual(payload["comparison"]["result"]["delta"], 10)
        self.assertIs(payload["comparison"]["result"]["same_plan"], False)
        self.assertNotIn(A, str(payload["comparison"]))
        self.assertNotIn(B, str(payload["comparison"]))
        self.assertEqual(self.tick(24000)["comparison"], payload["comparison"])
        self.assertEqual(self.native.call_count, 16)
        self.factory.assert_called_once_with(desktop_cpu_history=True)

    def test_real_monitor_system_times_exclude_the_loaded_to_idle_cross_window_interval(self):
        # Exercise Monitor._cpu, not hand-fed utilization percentages.
        monitor = _NATIVE_MONITOR.__new__(_NATIVE_MONITOR)
        monitor.lock = threading.Lock()
        monitor.active = True
        monitor.previous = None
        monitor.zones = {}
        monitor.denied = set()
        monitor.counters = monitor.nvidia = monitor.addresses = None
        monitor.processors = (hardware.Processor * 1)()
        monitor.power_info = Mock(return_value=1)
        running = [0, 0]

        def cpu_times(idle, kernel, user):
            for out, value in ((idle, running[1]), (kernel, running[0]), (user, 0)):
                ct.cast(out, ct.POINTER(ct.c_ulonglong)).contents.value = value
            return 1

        def supply(pointer):
            flags = ct.cast(pointer, ct.POINTER(hardware.PowerStatus)).contents
            flags.ac, flags.flags = 1, 128
            return 1

        monitor.kernel = SimpleNamespace(GetSystemTimes=Mock(side_effect=cpu_times),
                                         GetSystemPowerStatus=Mock(side_effect=supply))
        self.factory.return_value = monitor

        def tick(at, total, idle):
            running[:] = total, idle
            return self.tick(at)

        tick(10000, 1000, 0)
        self.begin()
        for at, total in ((10010, 2000), (12010, 3000), (14010, 4000), (16010, 5000)):
            first = tick(at, total, 0)["comparison"]
        self.assertEqual(first["status"], "ready_after")
        self.plan = B
        self.now = 17000
        self.api.continue_monitor_comparison(self.generation, self.session, first["ticket"], True)
        mixed = tick(18010, 7000, 1001)
        panel_cpu = next(row for row in mixed["sensorSnapshot"]["metrics"] if row["metric"] == "utilization")
        self.assertAlmostEqual(panel_cpu["value"], 49.95)
        self.assertEqual(mixed["comparison"]["after"]["observations"], 0)
        for at, total, idle in ((20010, 9000, 3001), (22010, 11000, 5001), (24010, 13000, 7001)):
            final = tick(at, total, idle)["comparison"]
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["result"]["before_sample_mean"], 100)
        self.assertEqual(final["result"]["after_sample_mean"], 0)
        self.assertEqual(final["result"]["delta"], -100)
        self.assertEqual(monitor.kernel.GetSystemTimes.call_count, 9)
        self.assertEqual(monitor.kernel.GetSystemPowerStatus.call_count, 9)

    def test_plan_bracket_changes_or_missing_context_suppresses_comparison(self):
        self.tick(10000)
        self.begin()
        self.native.side_effect = [A, B]
        state = self.tick(10050)["comparison"]
        self.assertEqual(state["reason"], "plan_or_supply_unverified")
        self.assertIsNone(state["result"])
        self.assertEqual(self.tick(10060)["comparison"], state)
        self.assertEqual(self.native.call_count, 2)

    def test_writer_busy_preserves_default_monitor_and_omits_plan_reads(self):
        self.tick(10000)
        self.begin()
        with self.api._exclusive():
            state = self.tick(10050)["comparison"]
        self.assertEqual(state["reason"], "plan_or_supply_unverified")
        self.native.assert_not_called()
        self.monitor.sample_with_power_evidence.assert_not_called()

    def test_sample_error_does_not_resume_comparison(self):
        self.tick(10000)
        self.begin()
        self.monitor.sample_with_power_evidence.side_effect = OSError("failed sensor")
        with self.assertRaises(OSError):
            self.tick(10050)
        self.assertEqual(self.tick(10100)["comparison"]["reason"], "monitor_sample_failed")
        self.assertEqual(self.native.call_count, 1)

    def test_hide_during_bracket_returns_no_stale_result_and_drops_ticket(self):
        self.tick(10000)
        self.begin()

        def hide_after_read():
            self.api._display_changed(False)
            return A

        self.native.side_effect = hide_after_read
        self.assertIsNone(self.tick(10050))
        self.assertIsNone(self.begin())
        self.monitor.sample_with_power_evidence.assert_not_called()
        self.native.assert_called_once_with()

    def test_pause_and_renderer_or_generation_replacement_never_restore_baseline(self):
        for action in ("pause", "renderer", "generation"):
            with self.subTest(action=action):
                self.setUp()
                baseline = self.first_window()
                if action == "renderer":
                    self.session = self.api.begin_hardware()
                else:
                    self.generation += 1
                    if action == "pause":
                        self.api.pause_hardware(self.generation, self.session)
                        self.generation += 1
                self.assertIsNone(self.api.continue_monitor_comparison(
                    self.generation, self.session, baseline["ticket"], True))
                self.assertNotIn("comparison", self.tick(16500))
                self.assertIsNone(self.api.continue_monitor_comparison(
                    self.generation, self.session, baseline["ticket"], True))
                self.assertEqual(self.native.call_count, 8)


class SupplyReuseTests(unittest.TestCase):
    def test_monitor_comparison_reuses_one_power_read_and_preserves_legacy_fields(self):
        for ac, flags, expected in ((1, 128, "ac"), (0, 0, "battery"), (0, 128, None),
                                    (0, 255, None), (0, 16, None)):
            with self.subTest(ac=ac, flags=flags):
                def fill(buf):
                    status = ct.cast(buf, ct.POINTER(hardware.PowerStatus)).contents
                    status.ac, status.flags, status.percent = ac, flags, 46
                    return 1

                monitor = hardware.Monitor.__new__(hardware.Monitor)
                read = Mock(side_effect=fill)
                monitor.kernel = SimpleNamespace(GetSystemPowerStatus=read)
                monitor.power_info = Mock(return_value=1)
                monitor.lock = threading.Lock()
                monitor.active = True
                monitor.denied = set()
                monitor.counters = monitor.nvidia = monitor.addresses = None
                monitor._cpu = monitor._temperature = Mock()
                with patch.object(hardware.time, "time_ns", return_value=10_000_000_000):
                    default = monitor.sample()
                    read.assert_called_once()
                    read.reset_mock()
                    qualified, verified, _ = monitor.sample_with_power_evidence()
                read.assert_called_once()
                self.assertEqual(verified, expected)
                default.pop("sampleMs")
                qualified.pop("sampleMs")
                self.assertEqual(qualified, default)
                self.assertEqual(default["power"], "接通电源" if ac else "使用电池")

    def test_unfilled_or_failed_power_does_not_qualify_ac_or_dc(self):
        for result in (0, 1):
            monitor = hardware.Monitor.__new__(hardware.Monitor)
            monitor.kernel = SimpleNamespace(GetSystemPowerStatus=Mock(return_value=result))
            monitor.power_info = Mock(return_value=1)
            self.assertIsNone(monitor._power({}, comparison=True))
            monitor.kernel.GetSystemPowerStatus.assert_called_once()


if __name__ == "__main__":
    unittest.main()
