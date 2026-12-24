"""A provider deadline follows trustworthy observations, not the receipt time or value change."""

from dataclasses import replace
import unittest
from unittest.mock import patch

import support
from core.monitoring.temperature_channel import PackageChannel, ProviderTemperature


class TemperatureChannelTests(unittest.TestCase):
    def setUp(self):
        self.channel = PackageChannel(source="test.sensor", sensor="package00", freshness_ms=2000)
        self.sample = ProviderTemperature("test.sensor", "process-1", "package00", "cpu.package", "°C", 55, 1000, 900)

    def test_constant_value_advances_with_provider_marker_and_frozen_marker_expires(self):
        self.assertEqual(self.channel.poll(self.sample, 1000)["value"], 55)
        self.assertEqual(self.channel.poll(replace(self.sample, observed_at_ms=2200), 2400)["value"], 55)
        repeated = replace(self.sample, observed_at_ms=2200)
        result = self.channel.poll(repeated, 4201)
        self.assertEqual((result["status"], result["value"], result["observed_at_ms"]), ("stale", None, 2200))

    def test_missing_or_denied_source_drops_last_value_and_requires_fresh_update_or_new_session(self):
        self.channel.poll(self.sample, 1020)
        self.assertEqual(self.channel.poll(None, 1100, problem="permission_denied")["reason"], "permission_denied")
        resumed = self.channel.poll(self.sample, 1150)
        self.assertEqual((resumed["value"], resumed["reason"]), (None, "provider_awaiting_new_observation"))
        self.assertEqual(self.channel.poll(replace(self.sample, observed_at_ms=1160), 1170)["value"], 55)
        self.assertEqual(self.channel.poll(None, 1180)["reason"], "provider_missing")
        cached = replace(self.sample, session="process-2", value=56, session_started_at_ms=1175)
        self.assertEqual(self.channel.poll(cached, 1180)["reason"], "invalid_provider_observation")
        reconnected = replace(cached, observed_at_ms=1180)
        self.assertEqual(self.channel.poll(reconnected, 1180)["value"], 56)

    def test_value_cannot_change_without_provider_marker_and_clock_cannot_go_backward(self):
        self.channel.poll(self.sample, 1015)
        for invalid in (replace(self.sample, value=80), replace(self.sample, observed_at_ms=980)):
            result = self.channel.poll(invalid, 1100)
            self.assertEqual((result["value"], result["reason"]), (None, "provider_marker_inconsistent"))
        self.assertIsNone(self.channel.poll(self.sample, 1110)["value"])
        self.assertEqual(self.channel.poll(replace(self.sample, value=0, observed_at_ms=1150), 1150)["value"], 0)

    def test_no_relabeling_unsafe_numbers_or_future_timestamps(self):
        for bad in (replace(self.sample, target="system.thermal_zone"),
                    replace(self.sample, target="cpu.ccd1"), replace(self.sample, unit="°F"),
                    replace(self.sample, sensor="package01"), replace(self.sample, source="another.source"),
                    replace(self.sample, observed_at_ms=1300), replace(self.sample, value=True),
                    replace(self.sample, value=float("inf")), replace(self.sample, value=10**900),
                    replace(self.sample, value=float("nan")), replace(self.sample, session="")):
            with self.subTest(row=bad):
                result = self.channel.poll(bad, 1100)
                self.assertEqual((result["value"], result["reason"]), (None, "invalid_provider_observation"))

    def test_new_session_must_follow_last_observation_and_retired_identity_never_returns(self):
        old = self.sample
        self.channel.poll(old, 1010)
        ambiguous = replace(old, session="ambiguous", observed_at_ms=1040, session_started_at_ms=1000)
        self.assertEqual(self.channel.poll(ambiguous, 1040)["reason"], "provider_session_inconsistent")
        new = replace(old, session="process-2", session_started_at_ms=1080, observed_at_ms=1100, value=70)
        self.assertEqual(self.channel.poll(new, 1110)["value"], 70)
        self.assertEqual(self.channel.poll(None, 1120, problem="read_failed")["reason"], "read_failed")

        for delayed in (old, replace(old, session="different", observed_at_ms=1100),
                        replace(old, observed_at_ms=1150, session_started_at_ms=1140)):
            with self.subTest(sample=delayed):
                rejected = self.channel.poll(delayed, 1150)
                self.assertEqual((rejected["reason"], rejected["value"]), ("provider_session_inconsistent", None))
        # Rejected epochs leave B as the current owner, but not as a cached reading.
        self.assertEqual(self.channel.poll(new, 1151)["reason"], "provider_awaiting_new_observation")
        self.assertEqual(self.channel.poll(replace(new, observed_at_ms=1160), 1161)["value"], 70)

    def test_clock_rollback_cannot_resurrect_stale_values_even_after_catchup(self):
        self.assertEqual(self.channel.poll(self.sample, 1010)["value"], 55)
        self.assertEqual(self.channel.poll(self.sample, 3100)["status"], "stale")
        delayed = replace(self.sample, observed_at_ms=1200)
        self.assertEqual(self.channel.poll(delayed, 1300)["reason"], "local_clock_rollback")
        self.assertEqual(self.channel.poll(
            replace(self.sample, observed_at_ms=3100), 3100)["reason"], "clock_requalification_required")

        rp = replace(self.sample, session="process-2", session_started_at_ms=3050, observed_at_ms=3101)
        self.assertEqual(self.channel.poll(rp, 3102)["reason"], "clock_requalification_required")
        rp = replace(rp, session_started_at_ms=3101, observed_at_ms=3103)
        self.assertEqual(self.channel.poll(rp, 3103)["value"], 55)
        self.assertEqual(self.channel.poll(replace(rp, observed_at_ms=3200), 3200)["value"], 55)
        self.assertEqual(self.channel.poll(delayed, 3201)["reason"], "provider_session_inconsistent")

    def test_missing_or_invalid_samples_advance_and_check_clock_watermark(self):
        for unusable in (None, replace(self.sample, source="other.source")):
            for trigger in (None, unusable):
                with self.subTest(unusable=unusable, trigger=trigger):
                    self.channel = PackageChannel(source="test.sensor", sensor="package00", freshness_ms=2000)
                    self.channel.poll(self.sample, 1010)
                    self.assertIsNone(self.channel.poll(unusable, 5000)["value"])
                    self.assertEqual(self.channel.poll(trigger, 4500)["reason"], "local_clock_rollback")
                    stale_epoch = replace(self.sample, session="process-2", observed_at_ms=5050,
                                          session_started_at_ms=4800)
                    self.assertEqual(self.channel.poll(stale_epoch, 5050)["reason"], "clock_requalification_required")
                    next_epoch = replace(stale_epoch, observed_at_ms=5100, session_started_at_ms=5010)
                    self.assertEqual(self.channel.poll(next_epoch, 5100)["value"], 55)

    def test_rollbacks_without_a_previous_sample_also_require_real_requalification(self):
        self.assertEqual(self.channel.poll(None, 3000, problem="permission_denied")["reason"], "permission_denied")
        self.assertEqual(self.channel.poll(None, 2000)["reason"], "local_clock_rollback")
        self.assertEqual(self.channel.poll(replace(self.sample, observed_at_ms=3000), 3000)["reason"],
                         "clock_requalification_required")
        self.assertEqual(self.channel.poll(replace(self.sample, session_started_at_ms=3001,
                                                   observed_at_ms=3002), 3002)["value"], 55)

    @patch("core.monitoring.temperature_channel._MAX_SESSION_EPOCHS", 2)
    def test_epoch_budget_keeps_exact_retirement_and_fails_closed_after_replacement(self):
        old = self.sample
        self.assertEqual(self.channel.poll(old, 1000)["value"], 55)
        active = replace(old, session="process-2", session_started_at_ms=1100, observed_at_ms=1120)
        self.assertEqual(self.channel.poll(active, 1120)["value"], 55)
        # Merely reaching the cap does not interrupt the ongoing verified epoch.
        active = replace(active, observed_at_ms=1140)
        self.assertEqual(self.channel.poll(active, 1140)["value"], 55)
        forged_old = replace(old, session_started_at_ms=1160, observed_at_ms=1170)
        self.assertEqual(self.channel.poll(forged_old, 1170)["reason"], "provider_session_inconsistent")
        self.assertEqual(self.channel.poll(replace(active, observed_at_ms=1180), 1180)["value"], 55)

        replacement = replace(old, session="process-3", session_started_at_ms=1200, observed_at_ms=1250)
        self.assertEqual(self.channel.poll(replacement, 3300)["status"], "stale")
        # Stale replacement evidence does not consume a slot or exhaust the channel.
        active = replace(active, observed_at_ms=3310)
        self.assertEqual(self.channel.poll(active, 3310)["value"], 55)
        replacement = replace(replacement, session_started_at_ms=3350, observed_at_ms=3360)
        for sample in (replacement, replace(active, observed_at_ms=3370), forged_old, None):
            note = self.channel.poll(sample, 3370)
            self.assertEqual((note["status"], note["value"], note["reason"]),
                             ("unavailable", None, "provider_epoch_limit_requires_requalification"))
        self.assertEqual(self.channel._seen_sessions, {"process-1", "process-2"})


if __name__ == "__main__":
    unittest.main()
