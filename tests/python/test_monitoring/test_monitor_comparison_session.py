import json
import unittest

from core.monitoring.monitor_metrics import project_sample
from desktop.monitoring.monitor_comparison_session import MonitorComparisonSession, NativeSampleContext


A = "00000001-1111-1111-1111-000000000001"
B = "00000001-1111-1111-1111-000000000002"


def sample(at, value=10, source="ac"):
    return project_sample({"sampledAt": at, "cpu": value,
                           "power": {"ac": "接通电源", "battery": "使用电池"}.get(source)}, at)


class ComparisonSessionTests(unittest.TestCase):
    def setUp(self):
        self.session = MonitorComparisonSession()
        self.epoch = self.session.enter()
        self.total = self.idle = 0

    def counter(self, value):
        self.total += 1000
        self.idle += 1000 - value * 10
        return self.total, self.idle

    def request(self, now=0, *, epoch=None, confirm=True):
        return self.session.request_before(self.epoch if epoch is None else epoch,
                                           metric="utilization", duration_ms=6000,
                                           same_workload_confirmed=confirm, now_ms=now)

    def feed(self, at, *, now=None, plan=A, after=None, power="ac", context_epoch=None, snapshot_at=None,
             value=10):
        evidence = NativeSampleContext(self.epoch if context_epoch is None else context_epoch,
                                       at, plan, plan if after is None else after, power, self.counter(value))
        return self.session.observe(self.epoch, sample(at if snapshot_at is None else snapshot_at, value, power),
                                    evidence=evidence, now_ms=at if now is None else now)

    def before(self):
        self.request(now=100)
        self.feed(200, now=230)
        self.feed(2200, now=2220)
        self.feed(4200, now=4220)
        return self.feed(6200, now=6220)

    def test_two_explicit_windows_existing_samples_no_auto_after(self):
        self.assertFalse(self.session.needs_context(self.epoch))
        self.assertIsNone(self.feed(0))
        with self.assertRaises(ValueError):
            self.request(confirm=1)
        before = self.before()
        self.assertEqual(before["status"], "ready_after")
        self.assertEqual(before["before"]["observations"], 2)
        self.assertFalse(self.session.needs_context(self.epoch))
        # The same old, now idle monitor may continue rendering its normal
        # views. Those frames cannot start comparison or need context.
        waiting = self.session.observe(self.epoch, sample(7500, 99), now_ms=7500)
        self.assertEqual(waiting, before)
        unconfirmed = self.session.request_after(
            self.epoch, before["ticket"], same_workload_confirmed=False, now_ms=8000)
        self.assertEqual(unconfirmed, before)
        armed = self.session.request_after(
            self.epoch, before["ticket"], same_workload_confirmed=True, now_ms=8000)
        self.assertEqual(armed["status"], "armed_after")
        self.assertTrue(self.session.needs_context(self.epoch))
        self.assertEqual(self.feed(7980, now=8015, plan=B)["status"], "armed_after")
        self.feed(8100, now=8120, plan=B, value=90)  # anchor, never included
        self.feed(10100, now=10120, plan=B, value=35)
        self.feed(12100, now=12120, plan=B, value=25)
        finished = self.feed(14100, now=14120, plan=B, value=99)
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["after"]["observations"], 2)
        self.assertEqual(finished["result"]["delta"], 20)
        self.assertIs(finished["result"]["same_plan"], False)
        self.assertFalse(self.session.needs_context(self.epoch))
        rendered = json.dumps(finished)
        self.assertNotIn(A, rendered)
        self.assertNotIn(B, rendered)

    def test_late_pre_activation_sample_ignored_and_no_request_during_idle(self):
        started = self.request(now=1000)
        self.assertEqual(started["status"], "armed_before")
        self.assertTrue(self.session.needs_context(self.epoch))
        self.assertEqual(self.feed(900, now=1050)["status"], "armed_before")
        current = self.feed(1100, now=1130)
        self.assertEqual(current["status"], "capturing_before")
        self.assertEqual(current["before"]["started_at_ms"], 1100)
        self.assertEqual(current["before"]["observations"], 0)
        self.assertEqual(self.request(now=1200), current)

    def test_native_epoch_and_plan_supply_evidence_do_not_fall_back_to_snapshot(self):
        for kind in ("missing", "wrong_epoch", "different_plan", "timestamp", "unknown_supply"):
            with self.subTest(kind=kind):
                self.setUp()
                self.request(now=0)
                if kind == "missing":
                    rejected = self.session.observe(self.epoch, sample(100), now_ms=100)
                elif kind == "wrong_epoch":
                    rejected = self.feed(100, context_epoch=object())
                elif kind == "different_plan":
                    rejected = self.feed(100, after=B)
                elif kind == "timestamp":
                    rejected = self.feed(100, snapshot_at=90)
                else:
                    evidence = NativeSampleContext(self.epoch, 100, A, A, None)
                    rejected = self.session.observe(self.epoch, sample(100), evidence=evidence, now_ms=100)
                self.assertEqual(rejected["status"], "not_comparable")
                self.assertEqual(rejected["reason"], "plan_or_supply_unverified")
                self.assertIsNone(rejected["result"])
                self.assertFalse(self.session.needs_context(self.epoch))
                self.assertEqual(self.feed(200), rejected)

    def test_closing_receipt_requires_fresh_unique_coherent_supply_projection(self):
        cases = {
            "battery": "supply_changed",
            "unavailable": "plan_or_supply_unverified",
            "old_marker": "plan_or_supply_unverified",
            "duplicate": "plan_or_supply_unverified",
            "wrong_source": "plan_or_supply_unverified",
            "wrong_unit": "plan_or_supply_unverified",
            "replayed_frame": "plan_or_supply_unverified",
            "coherent": None,
        }
        for damage, reason in cases.items():
            with self.subTest(damage=damage):
                self.setUp()
                before = self.before()
                self.session.request_after(self.epoch, before["ticket"],
                                           same_workload_confirmed=True, now_ms=7900)
                self.feed(8000, plan=B, value=90)
                self.feed(10000, plan=B, value=25)
                self.feed(12000, plan=B, value=30)
                at = 12000 if damage == "replayed_frame" else 13999
                packet = sample(at, source="battery" if damage == "battery" else "ac")
                row = next(row for row in packet["metrics"] if row["target"] == "system.power")
                if damage == "unavailable":
                    row.update(status="unavailable", value=None)
                elif damage == "old_marker":
                    row["observed_at_ms"] = 12000
                elif damage == "duplicate":
                    packet["metrics"].append(dict(row))
                elif damage == "wrong_source":
                    row["source"] = "other"
                elif damage == "wrong_unit":
                    row["unit"] = "%"
                evidence = NativeSampleContext(self.epoch, at, B, B, "ac", self.counter(10))
                result = self.session.observe(self.epoch, packet, evidence=evidence, now_ms=14000)
                self.assertEqual(result["reason"], reason)
                if reason:
                    self.assertEqual(result["status"], "not_comparable")
                    self.assertIsNone(result["result"])
                    self.assertEqual(self.feed(14_500, plan=B), result)
                else:
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(result["after"]["observations"], 2)

    def test_late_older_receipt_does_not_mix_capture_and_receipt_clock(self):
        self.request(now=100)
        self.assertEqual(self.session.observe(self.epoch, sample(90), now_ms=250)["status"],
                         "armed_before")
        valid = self.feed(200, now=251)
        self.assertEqual(valid["status"], "capturing_before")
        self.assertEqual(valid["before"]["started_at_ms"], 200)
        self.assertEqual(valid["before"]["observations"], 0)
        rollback = self.feed(240, now=250)
        self.assertEqual(rollback["reason"], "clock_unverified")
        self.assertIsNone(rollback["result"])
        self.assertEqual(self.feed(1000), rollback)

    def test_invalid_context_at_final_tick_does_not_complete_even_after_good_observations(self):
        intermediate = self.before()
        self.session.request_after(self.epoch, intermediate["ticket"],
                                   same_workload_confirmed=True, now_ms=7000)
        self.feed(7100, plan=B, value=90)
        self.feed(9100, plan=B, value=25)
        self.feed(11100, plan=B, value=30)
        # At deadline the last context is no longer a current confirmation.
        stale = self.feed(13100, now=18101, plan=B)
        self.assertEqual(stale["status"], "not_comparable")
        self.assertEqual(stale["reason"], "plan_or_supply_unverified")
        self.assertIsNone(stale["result"])

    def test_armed_before_does_not_run_late_automatically_and_clock_rollbacks_fail(self):
        self.request(now=100)
        expired = self.feed(10_101)
        self.assertEqual(expired["reason"], "waiting_for_fresh_sample_expired")
        self.assertFalse(self.session.needs_context(self.epoch))
        self.assertIsNone(expired["before"])
        self.request(now=11000)
        backwards = self.feed(10_000)
        self.assertEqual(backwards["reason"], "clock_unverified")

    def test_ready_after_accepts_clock_event_but_no_context_or_observation(self):
        before = self.before()
        self.assertEqual(self.session.observe(self.epoch, sample(90_000), now_ms=90_000), before)
        result = self.session.request_after(
            self.epoch, before["ticket"], same_workload_confirmed=True, now_ms=20_000)
        self.assertEqual(result["reason"], "clock_unverified")
        self.assertIsNone(result["result"])
        self.assertEqual(self.feed(91_000, plan=B), result)

    def test_leave_invalidates_waiting_baseline_and_old_epoch_is_never_reused(self):
        before = self.before()
        stale = self.epoch
        self.session.leave(stale)
        self.assertIsNone(self.session.report(stale))
        self.assertFalse(self.session.needs_context(stale))
        self.assertIsNone(self.session.request_after(stale, before["ticket"],
                                                     same_workload_confirmed=True, now_ms=5000))
        self.epoch = self.session.enter()
        self.assertIsNone(self.session.report(self.epoch))
        self.assertIsNone(self.session.observe(stale, sample(6000), now_ms=8000))
        current = self.request(now=6100)
        self.session.leave(stale)
        self.assertEqual(self.session.report(self.epoch), current)
        self.assertEqual(self.session.request_before(stale, metric="utilization", duration_ms=6000,
                                                     same_workload_confirmed=True, now_ms=7000), None)

    def test_cancel_clears_capture_and_stale_commands_cannot_cancel_new_one(self):
        requested = self.request(now=100)
        self.feed(200)
        cancelled = self.session.cancel(self.epoch, requested["ticket"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse(self.session.needs_context(self.epoch))
        self.assertEqual(self.feed(500), cancelled)
        next_run = self.request(now=600)
        self.assertNotEqual(next_run["ticket"], requested["ticket"])
        self.assertIsNone(self.session.cancel(self.epoch, requested["ticket"]))
        self.assertIsNone(self.session.cancel(self.epoch, True))
        self.assertEqual(self.session.report(self.epoch), next_run)

    def test_old_frames_cannot_reanchor_a_window_to_pre_confirmation_busy_time(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                self.setUp()
                before = self.before()
                self.session.request_after(self.epoch, before["ticket"],
                                           same_workload_confirmed=True, now_ms=10000)
                # Busy only before the new phase (9000–10000), then idle.
                timeline = [(10000, 10000), (12000, 12000), (11999, 12001), (9000, 12002)]
                if duplicate:
                    timeline.append((12000, 12003))
                timeline += [(13000, 13000), (15000, 15000), (16000, 16000)]
                for at, received in timeline:
                    counters = (at, at - 1000 if at >= 10000 else at)
                    evidence = NativeSampleContext(self.epoch, at, B, B, "ac", counters)
                    result = self.session.observe(self.epoch, sample(at, 99),
                                                  evidence=evidence, now_ms=received)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["after"]["observations"], 3)
                self.assertEqual(result["result"]["after_sample_mean"], 0)

    def test_newer_frame_without_utilization_fences_older_frames(self):
        before = self.before()
        self.session.request_after(self.epoch, before["ticket"], same_workload_confirmed=True, now_ms=10000)
        timeline = [(10000, 10000, 9000), (12000, 12000, 10000), (11000, 12001, 10000),
                    (13000, 13000, 11000), (14000, 14000, 12000), (15000, 15000, 13000),
                    (16000, 16000, 14000)]
        for at, received, idle in timeline:
            packet = sample(at, 99)
            if at == 12000:
                packet["metrics"] = [row for row in packet["metrics"] if row["metric"] != "utilization"]
            evidence = NativeSampleContext(self.epoch, at, B, B, "ac", (at, idle))
            result = self.session.observe(self.epoch, packet, evidence=evidence, now_ms=received)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["after"]["observations"], 2)  # 13000 is a new anchor, not a delta
        self.assertEqual(result["result"]["after_sample_mean"], 0)

    def test_missing_failed_and_rolled_back_cpu_counts_never_bridge_to_a_new_delta(self):
        self.session.request_before(self.epoch, metric="utilization", duration_ms=12000,
                                    same_workload_confirmed=True, now_ms=0)
        points = [(100, (1000, 0)), (1100, (2000, 500)), (2100, None),
                  (3100, (8000, 6000)), (4100, (7500, 6500)), (5100, (9000, 7000))]
        points.extend((at, (9000 + i * 1000, 7000 + i * 500))
                      for i, at in enumerate(range(6100, 12101, 1000), 1))
        for at, times in points:
            evidence = NativeSampleContext(self.epoch, at, A, A, "ac", times)
            progress = self.session.observe(self.epoch, sample(at, 99), evidence=evidence, now_ms=at)
        self.assertEqual(progress["status"], "ready_after")
        self.assertEqual(progress["before"]["observations"], 7)
        self.assertEqual(progress["before"]["missing_observations"], 5)
        self.session.request_after(self.epoch, progress["ticket"], same_workload_confirmed=True, now_ms=15000)
        for at in range(15100, 27101, 2000):
            after = self.feed(at, plan=B, value=50)
        self.assertEqual(after["status"], "completed")
        self.assertEqual(after["result"]["before_sample_mean"], 50)
        self.assertEqual(after["result"]["after_sample_mean"], 50)

    def test_contexts_match_actual_sample_or_fail_across_and_within_windows(self):
        before = self.before()
        self.session.request_after(self.epoch, before["ticket"], same_workload_confirmed=True, now_ms=7000)
        change = self.feed(7010, plan=B, power="battery")
        self.assertEqual(change["reason"], "supply_changed")
        self.assertIsNone(change["result"])
        self.request(now=8000)
        self.feed(8010, plan=A)
        change = self.feed(9010, plan=B)
        self.assertEqual(change["reason"], "plan_changed_during_window")
        self.assertIsNone(change["result"])


if __name__ == "__main__":
    unittest.main()
