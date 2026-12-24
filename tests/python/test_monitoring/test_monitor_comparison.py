import json
import unittest

from core.monitoring.monitor_comparison import LocalContext, MonitorComparison
from core.monitoring.monitor_metrics import project_sample


BASE = LocalContext("00000001-1111-1111-1111-000000000001", "ac")
AFTER = LocalContext("00000001-1111-1111-1111-000000000002", "ac")
BATTERY = LocalContext(BASE.plan_id, "battery")


def snapshot(at, *, cpu=37, mean=3, supply="接通电源", now=None):
    return project_sample(
        {"sampledAt": at, "cpu": cpu, "mean": mean, "power": supply,
         "thermal": 63, "gpu": [{"name": "Private adapter", "temperature": 51,
                                 "sources": {"temperature": "nvidia.nvml"}}]},
        at if now is None else now,
    )


def usage_row(data):
    return next(row for row in data["metrics"] if row["target"] == "cpu.total"
                and row["metric"] == "utilization")


class ComparisonTests(unittest.TestCase):
    def make(self, metric="utilization", duration=4000):
        return MonitorComparison(metric, duration, same_workload_confirmed=True)

    def finish_first(self, run):
        run.begin(now_ms=0, context=BASE)
        run.observe(snapshot(0, cpu=0), now_ms=0, context=BASE)
        run.observe(snapshot(2000, cpu=20), now_ms=2000, context=BASE)
        return run.advance(now_ms=4000, context=BASE)

    def test_two_explicit_windows_from_existing_projection_keep_zero_and_context(self):
        run = self.make()
        before = self.finish_first(run)
        self.assertEqual(before["status"], "ready_after")
        self.assertEqual(before["before"]["observations"], 2)
        idle = run.observe(snapshot(5000, cpu=99), now_ms=5000, context=BASE)
        self.assertEqual(idle["status"], "ready_after")
        self.assertIsNone(idle["after"])
        self.assertEqual(run.begin(now_ms=6000, context=AFTER)["status"], "capturing_after")
        run.observe(snapshot(6100, cpu=50), now_ms=6100, context=AFTER)
        run.observe(snapshot(8000, cpu=10), now_ms=8000, context=AFTER)
        # A sample received at the deadline may not enter the closed window.
        result = run.observe(snapshot(10000, cpu=80), now_ms=10000, context=AFTER)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["comparison_scope"], "observations_only")
        self.assertEqual(result["workload_basis"], "user_confirmed")
        self.assertEqual(result["result"], {
            "mean_basis": "accepted_samples_not_time_weighted",
            "before_sample_mean": 10, "after_sample_mean": 30, "delta": 20,
            "delta_unit": "percentage_points", "same_plan": False, "power_source": "ac",
        })
        self.assertEqual(result["after"]["observations"], 2)
        self.assertEqual(run.begin(now_ms=10001, context=BASE), result)
        self.assertEqual(run.cancel(), result)
        serialized = json.dumps(result)
        for secret in (BASE.plan_id, AFTER.plan_id, "Private adapter", "thermal", "temperature"):
            self.assertNotIn(secret, serialized)

    def test_frequency_uses_its_own_unit_and_same_plan(self):
        run = self.make("mean_frequency")
        self.finish_first(run)
        run.begin(now_ms=6000, context=BASE)
        run.observe(snapshot(6100, mean=2), now_ms=6100, context=BASE)
        run.observe(snapshot(8100, mean=2.5), now_ms=8100, context=BASE)
        report = run.advance(now_ms=10000, context=BASE)
        self.assertEqual(report["source"], "windows.processor_frequency")
        self.assertEqual(report["result"]["delta"], -0.75)
        self.assertEqual(report["result"]["delta_unit"], "GHz")
        self.assertIs(report["result"]["same_plan"], True)

    def test_do_not_offer_fake_temperature_or_cross_snapshot_gpu(self):
        for metric in ("cpu.package", "cpu.ccd1", "thermal", "temperature", "gpu.observation.1", None):
            with self.subTest(metric=metric), self.assertRaises(ValueError):
                self.make(metric)
        for duration in (-1, True, 3999, 120_001):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.make(duration=duration)
        with self.assertRaises(ValueError):
            MonitorComparison("utilization", 6000, same_workload_confirmed=1)

    def test_outages_not_replaced_or_accepted_from_delayed_receipts(self):
        run = self.make(duration=12_000)
        run.begin(now_ms=0, context=BASE)
        for at in (0, 4000, 8000, 10_000):
            run.observe(snapshot(at, cpu=10), now_ms=at, context=BASE)
        run.observe(snapshot(2000, cpu=99), now_ms=10_001, context=BASE)
        run.observe(snapshot(10_100, cpu=None), now_ms=10_100, context=BASE)
        run.observe(snapshot(10_200, cpu=95, supply=None), now_ms=10_200, context=BASE)
        before = run.advance(now_ms=12_000, context=BASE)
        self.assertEqual(before["before"]["observations"], 4)
        self.assertEqual(before["before"]["missing_observations"], 3)
        run.begin(now_ms=13000, context=AFTER)
        for at in (13000, 16500, 20000, 24000):
            run.observe(snapshot(at, cpu=15), now_ms=at, context=AFTER)
        result = run.advance(now_ms=25000, context=AFTER)
        self.assertEqual(result["result"]["before_sample_mean"], 10)
        self.assertEqual(result["result"]["after_sample_mean"], 15)

    def test_duplicate_timestamp_is_not_an_additional_value(self):
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        run.observe(snapshot(500), now_ms=500, context=BASE)
        run.observe(snapshot(500), now_ms=600, context=BASE)
        result = run.advance(now_ms=4000, context=BASE)
        self.assertIsNone(result["result"])
        self.assertEqual(result["reason"], "not_enough_fresh_observations")
        self.assertEqual(result["before"]["observations"], 1)

    def test_same_marker_changed_value_stops_pair(self):
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        run.observe(snapshot(1000), now_ms=1100, context=BASE)
        result = run.observe(snapshot(1000, cpu=20), now_ms=1200, context=BASE)
        self.assertEqual(result["reason"], "observation_marker_conflict")
        self.assertIsNone(result["result"])

    def test_changed_source_or_unit_blocks_even_if_other_values_are_valid(self):
        for field, changed in (("source", "other.provider"), ("unit", "GHz")):
            with self.subTest(field=field):
                run = self.make()
                self.finish_first(run)
                run.begin(now_ms=5000, context=AFTER)
                packet = snapshot(5500)
                usage_row(packet)[field] = changed
                result = run.observe(packet, now_ms=5500, context=AFTER)
                self.assertEqual(result["reason"], "source_or_unit_changed")
                self.assertIsNone(result["result"])
                self.assertEqual(run.observe(snapshot(6000), now_ms=6000, context=AFTER), result)

    def test_long_unobserved_interval_blocks_partial_measurement(self):
        run = self.make(duration=16_000)
        run.begin(now_ms=0, context=BASE)
        run.observe(snapshot(1000), now_ms=1000, context=BASE)
        run.observe(snapshot(3000), now_ms=3000, context=BASE)
        run.observe(snapshot(15000), now_ms=15000, context=BASE)
        result = run.advance(now_ms=16_000, context=BASE)
        self.assertEqual(result["reason"], "observation_window_has_gap")
        self.assertEqual(result["before"]["maximum_window_gap_ms"], 12_000)
        self.assertIsNone(result["result"])

    def test_plan_and_supply_changes_during_window_are_terminal(self):
        cases = ((AFTER, "plan_changed_during_window"), (BATTERY, "supply_changed"),
                 (LocalContext(BASE.plan_id, None), "plan_or_supply_unverified"),
                 (LocalContext("unknown", "ac"), "plan_or_supply_unverified"))
        for context, reason in cases:
            with self.subTest(reason=reason, context=context):
                run = self.make()
                run.begin(now_ms=0, context=BASE)
                run.observe(snapshot(500), now_ms=500, context=BASE)
                result = run.advance(now_ms=1000, context=context)
                self.assertEqual(result["reason"], reason)
                self.assertEqual(run.observe(snapshot(1500), now_ms=1500, context=BASE), result)
                self.assertIsNone(result["result"])

    def test_supply_changed_between_windows_or_disagrees_with_snapshot(self):
        run = self.make()
        self.finish_first(run)
        report = run.begin(now_ms=5000, context=BATTERY)
        self.assertEqual(report["reason"], "supply_changed")
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        report = run.observe(snapshot(100, supply="使用电池"), now_ms=100, context=BASE)
        self.assertEqual(report["reason"], "supply_changed")
        self.assertIsNone(report["result"])

    def test_clock_rollback_and_cancel_do_not_resume(self):
        run = self.make()
        run.begin(now_ms=1000, context=BASE)
        run.observe(snapshot(2000), now_ms=2000, context=BASE)
        stale = run.advance(now_ms=1999, context=BASE)
        self.assertEqual(stale["reason"], "clock_unverified")
        self.assertEqual(run.begin(now_ms=2500, context=BASE), stale)
        run = self.make()
        self.finish_first(run)
        cancelled = run.cancel()
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(cancelled["result"])
        self.assertEqual(run.begin(now_ms=4500, context=BASE), cancelled)

    def test_waiting_between_windows_enforces_clock_even_without_sample_capture(self):
        for event in ("observe", "advance"):
            with self.subTest(event=event):
                run = self.make()
                before = self.finish_first(run)
                if event == "observe":
                    waiting = run.observe(snapshot(90_000, cpu=99), now_ms=90_000, context=AFTER)
                else:
                    waiting = run.advance(now_ms=90_000, context=AFTER)
                # Bookkeeping alone cannot consume the waiting sample, start
                # a trial, or overwrite the completed baseline.
                self.assertEqual(waiting, before)
                rejected = run.begin(now_ms=20_000, context=AFTER)
                self.assertEqual(rejected["reason"], "clock_unverified")
                self.assertIsNone(rejected["result"])
                for at in (21_000, 23_000, 91_000):
                    next_report = run.observe(snapshot(at, cpu=60), now_ms=at, context=AFTER)
                    self.assertEqual(next_report, rejected)
                self.assertEqual(run.advance(now_ms=92_000, context=AFTER), rejected)

    def test_clustered_samples_are_not_a_time_weighted_window_average(self):
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        run.observe(snapshot(0, cpu=0), now_ms=0, context=BASE)
        run.observe(snapshot(1, cpu=20), now_ms=1, context=BASE)
        run.advance(now_ms=4000, context=BASE)
        run.begin(now_ms=6000, context=AFTER)
        run.observe(snapshot(6000, cpu=40), now_ms=6000, context=AFTER)
        run.observe(snapshot(6001, cpu=60), now_ms=6001, context=AFTER)
        report = run.advance(now_ms=10000, context=AFTER)
        self.assertEqual(report["result"]["mean_basis"], "accepted_samples_not_time_weighted")
        self.assertEqual(report["result"]["before_sample_mean"], 10)
        self.assertEqual(report["before"]["observed_span_ms"], 1)
        self.assertEqual(report["before"]["maximum_window_gap_ms"], 3999)
        self.assertEqual(report["after"]["observed_span_ms"], 1)

    def test_unbounded_or_malformed_projected_input_gets_no_value(self):
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        rows = (snapshot(0, cpu=float("nan")), snapshot(500, cpu=True),
                snapshot(750, cpu=100_000), snapshot(1000))
        usage_row(rows[3])["observed_at_ms"] = 999
        for at, packet in zip((0, 500, 750, 1000), rows):
            run.observe(packet, now_ms=at, context=BASE)
        report = run.advance(now_ms=4000, context=BASE)
        self.assertEqual(report["before"]["observations"], 0)
        self.assertEqual(report["before"]["missing_observations"], 4)
        self.assertIsNone(report["result"])

    def test_event_bound_does_not_allow_data_to_overrun_capture(self):
        run = self.make()
        run.begin(now_ms=0, context=BASE)
        for tick in range(257):
            report = run.observe(snapshot(tick), now_ms=tick, context=BASE)
        self.assertEqual(report["reason"], "observation_limit")
        self.assertIsNone(report["result"])


if __name__ == "__main__":
    unittest.main()
