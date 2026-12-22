"""A provider deadline follows trustworthy observations, not the receipt time or value change."""

from dataclasses import replace
import unittest

import support
from core.temperature_channel import PackageChannel, ProviderTemperature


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


if __name__ == "__main__":
    unittest.main()
