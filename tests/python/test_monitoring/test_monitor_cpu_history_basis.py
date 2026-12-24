"""Native history admission uses the same sampled GetSystemTimes call."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import support  # noqa: F401
from core.monitoring.hardware import Monitor, Processor
from core.monitoring.monitor_metrics import project_sample


class CpuHistoryBasisTests(unittest.TestCase):
    def device(self, times, groups, *, is_desktop=True):
        def counters(idle, kernel, user):
            source = next(times)
            if source is None:
                return 0
            idle._obj.value, kernel._obj.value, user._obj.value = source
            return 1

        monitor = Monitor.__new__(Monitor)
        monitor._desktop_cpu_history = is_desktop
        monitor._history_cpu_counters = None
        monitor._active_cpu_groups = Mock(side_effect=groups)
        monitor.kernel = SimpleNamespace(GetSystemTimes=Mock(side_effect=counters))
        monitor.previous = None
        monitor.processors = (Processor * 4)()
        monitor.power_info = Mock(return_value=1)
        return monitor

    def capture(self, monitor):
        data = {}
        comparison = monitor._cpu(data, {})
        return data, comparison

    def test_existing_live_and_comparison_values_unchanged_with_verified_history(self):
        # A true 0% interval is all idle: kernel grows by the idle increment
        # and user time does not grow. Identical percentages can still be new.
        monitor = self.device(iter([(30, 50, 50), (40, 70, 70), (60, 90, 70),
                                    (60, 110, 70), (60, 130, 70)]), [1] * 10)
        results = [self.capture(monitor) for _ in range(5)]
        self.assertEqual([data.get("cpu") for data, _ in results], [None, 75, 0, 100, 100])
        self.assertEqual([count for _, count in results],
                         [(100, 30), (140, 40), (160, 60), (180, 60), (200, 60)])
        self.assertEqual([data["cpuHistoryBasis"] for data, _ in results],
                         ["unverified_delta"] + ["single_group_system_times"] * 4)
        self.assertEqual(monitor.kernel.GetSystemTimes.call_count, 5)

    def test_impossible_native_deltas_and_endpoints_never_become_history(self):
        initial = (10, 40, 30)
        for label, rejected in (
            ("idle_delta_outgrows_kernel_delta", (40, 45, 65)),
            ("kernel_rolls_back", (12, 35, 65)),
            ("user_rolls_back", (12, 60, 25)),
            ("idle_rolls_back", (8, 50, 40)),
            ("idle_exceeds_absolute_kernel", (41, 40, 200)),
            ("no_new_elapsed_ticks", initial),
        ):
            with self.subTest(label=label):
                monitor = self.device(iter([initial, rejected, (100, 150, 80),
                                            (110, 160, 80), (120, 170, 80)]), [1] * 10)
                self.assertEqual(self.capture(monitor)[0]["cpuHistoryBasis"], "unverified_delta")
                result, comparison = self.capture(monitor)
                self.assertEqual(result["cpuHistoryBasis"], "unverified_delta")
                self.assertIsNone(monitor._history_cpu_counters)
                self.assertEqual(comparison, (rejected[1] + rejected[2], rejected[0]))
                # Keep the original live-reader semantics, even when a value
                # would have been accepted (or clamped) without native proof.
                legacy_total = rejected[1] + rejected[2] - initial[1] - initial[2]
                expected_live = (max(0, min(100, 100 * (1 - (rejected[0] - initial[0]) / legacy_total)))
                                 if legacy_total > 0 else None)
                self.assertEqual(result.get("cpu"), expected_live)
                self.assertEqual(self.capture(monitor)[0]["cpuHistoryBasis"], "unverified_delta")
                for _ in range(2):
                    recent, _ = self.capture(monitor)
                    self.assertEqual(recent["cpu"], 0)
                    self.assertEqual(recent["cpuHistoryBasis"], "single_group_system_times")
                self.assertEqual(monitor.kernel.GetSystemTimes.call_count, 5)

    def test_impossible_first_endpoint_does_not_prime_a_future_delta(self):
        monitor = self.device(iter([(500, 300, 1000), (510, 530, 1030), (520, 540, 1030)]), [1] * 6)
        first, baseline, accepted = [self.capture(monitor)[0] for _ in range(3)]
        self.assertEqual(first["cpuHistoryBasis"], "unverified_delta")
        self.assertEqual(baseline["cpuHistoryBasis"], "unverified_delta")
        self.assertEqual(accepted["cpuHistoryBasis"], "single_group_system_times")

    def test_denied_counter_and_unverified_group_break_history_eligibility(self):
        times = iter([(20, 50, 50), (25, 60, 60), None, (30, 70, 70), (35, 80, 80),
                      (39, 90, 90), (45, 100, 100), (50, 110, 110)])
        groups = [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1]
        monitor = self.device(times, groups)
        batches = [self.capture(monitor)[0] for _ in range(8)]
        self.assertEqual([batch["cpuHistoryBasis"] for batch in batches], [
            "unverified_delta", "single_group_system_times", "unverified_delta",
            "unverified_delta", "single_group_system_times", "unverified_scope",
            "unverified_delta", "single_group_system_times",
        ])
        self.assertEqual(monitor.kernel.GetSystemTimes.call_count, 8)

    def test_missing_scope_api_is_not_whole_cpu_evidence(self):
        monitor = self.device(iter([(5, 10, 10), (10, 20, 20)]), [])
        monitor._active_cpu_groups = None
        self.assertEqual(self.capture(monitor)[0]["cpuHistoryBasis"], "unverified_scope")
        current, comparison = self.capture(monitor)
        self.assertEqual(current["cpu"], 75)
        self.assertEqual(current["cpuHistoryBasis"], "unverified_scope")
        self.assertEqual(comparison, (40, 10))

    def test_default_agent_sampling_has_no_scope_calls_or_history_in_public_projection(self):
        monitor = self.device(iter([(10, 50, 50), (15, 60, 60)]), [], is_desktop=False)
        self.capture(monitor)
        batch, _ = self.capture(monitor)
        monitor._active_cpu_groups.assert_not_called()
        self.assertNotIn("cpuHistoryBasis", batch)
        projected = project_sample({**batch, "sampledAt": 50, "cpuHistoryBasis": "single_group_system_times"}, 55)
        self.assertNotIn("cpuHistoryBasis", projected)
        self.assertFalse(any("history" in row["metric"] for row in projected["metrics"]))


if __name__ == "__main__":
    unittest.main()
