from dataclasses import replace
import unittest

import support  # Set up source imports like the rest of the suite.
from core.monitoring.cpu_temperature_probe import (
    Capture, CpuTemperatureProbe, FreshnessOrigin, ProviderPin, ProviderRun,
    SensorPin, SensorReading,
)


RUN = ProviderRun("fixture", "1.0", "socket0-verified-cpu-group", 550, 1000)
PINS = (
    SensorPin("cpu.tctl_tdie", "control:14", "CPU (Tctl/Tdie)"),
    SensorPin("cpu.ccd1", "die:41", "CPU CCD1 (Tdie)"),
    SensorPin("cpu.ccd2", "die:42", "CPU CCD2 (Tdie)"),
)
PIN = ProviderPin(RUN.source, RUN.version, RUN.cpu_group, PINS)


def frame(sequence, stamp, *, run=RUN):
    return Capture(run, tuple(
        SensorReading(pin.sensor, pin.original_label, "°C", True,
                      FreshnessOrigin.SENSOR_SUCCESS, sequence, stamp, value)
        for pin, value in zip(PINS, (62.0, 57.0, 53.0))
    ))


def change_row(capture, index, **updates):
    rows = list(capture.readings)
    rows[index] = replace(rows[index], **updates)
    return replace(capture, readings=tuple(rows))


class CpuTemperatureProbeTests(unittest.TestCase):
    def setUp(self):
        self.probe = CpuTemperatureProbe(PIN, freshness_ms=500)

    def inspect(self, capture, now, run=RUN):
        return self.probe.inspect(capture, now_ms=now, verified_run=run)

    def test_exact_distinct_channels_and_constant_temperatures_can_advance(self):
        self.assertFalse(self.inspect(frame(1, 1100), 1100)["ready_for_same_host_comparison"])
        result = self.inspect(frame(2, 1200), 1200)
        self.assertTrue(result["evidence_only"])
        self.assertTrue(result["ready_for_same_host_comparison"])
        self.assertEqual([(r["target"], r["value"]) for r in result["readings"]],
                         [("cpu.tctl_tdie", 62.0), ("cpu.ccd1", 57.0), ("cpu.ccd2", 53.0)])
        repeat = self.inspect(frame(2, 1200), 1250)
        self.assertTrue(all(not row["new_sample"] for row in repeat["readings"]))
        self.assertEqual([row["fresh_successes"] for row in repeat["readings"]], [2, 2, 2])

    def test_same_provider_poll_is_not_a_per_reading_marker(self):
        whole_table = change_row(frame(1, 1100), 2, origin=FreshnessOrigin.PROVIDER_POLL)
        first = self.inspect(whole_table, 1100)["readings"]
        self.assertEqual(first[2]["reason"], "no_per_sensor_success_marker")
        self.assertIsNone(first[2]["value"])
        later = change_row(frame(2, 1210), 2, origin=FreshnessOrigin.PROVIDER_POLL)
        result = self.inspect(later, 1211)
        self.assertFalse(result["ready_for_same_host_comparison"])
        self.assertEqual([row["fresh_successes"] for row in result["readings"]], [2, 2, 0])

    def test_individual_frozen_ccd_expires_while_other_readings_advance(self):
        initial = frame(1, 1100)
        self.inspect(initial, 1100)
        newer = frame(2, 1601)
        result = self.inspect(replace(newer, readings=(*newer.readings[:2], initial.readings[2])), 1610)
        one, two, frozen = result["readings"]
        self.assertEqual((one["status"], two["status"], frozen["status"]),
                         ("available", "available", "stale"))
        self.assertEqual(frozen["observed_at_ms"], 1100)
        self.assertIsNone(frozen["value"])
        self.assertFalse(result["ready_for_same_host_comparison"])

    def test_failed_read_cannot_be_repaired_by_the_same_prior_sample(self):
        self.inspect(frame(1, 1100), 1100)
        self.inspect(frame(2, 1200), 1200)
        failed = change_row(frame(3, 1250), 1, success=False)
        self.assertEqual(self.inspect(failed, 1250)["readings"][1]["reason"], "sensor_read_not_successful")
        retry = self.inspect(frame(2, 1200), 1300)["readings"][1]
        self.assertEqual(retry["reason"], "awaiting_new_sensor_success")
        self.assertIsNone(retry["value"])
        self.assertFalse(self.inspect(frame(4, 1310), 1310)["ready_for_same_host_comparison"])
        self.assertTrue(self.inspect(frame(5, 1320), 1320)["ready_for_same_host_comparison"])

    def test_provider_exit_and_restart_require_fresh_evidence_without_rollback(self):
        self.inspect(frame(1, 1100), 1100)
        gone = self.inspect(frame(1, 1100), 1110, run=None)
        self.assertTrue(all(row["value"] is None for row in gone["readings"]))
        new = replace(RUN, started_at_ms=1200)  # PID reuse is a new instance.
        self.assertEqual(self.inspect(frame(2, 1205), 1205, new)["readings"][0]["reason"],
                         "capture_does_not_match_verified_run")
        self.assertFalse(self.inspect(frame(1, 1210, run=new), 1210, new)["ready_for_same_host_comparison"])
        rolled_back = self.inspect(frame(3, 1215), 1215)
        self.assertTrue(all(row["reason"] == "provider_session_rolled_back" for row in rolled_back["readings"]))
        self.assertFalse(self.inspect(frame(2, 1220, run=new), 1220, new)["ready_for_same_host_comparison"])
        self.assertTrue(self.inspect(frame(3, 1230, run=new), 1230, new)["ready_for_same_host_comparison"])

    def test_wrong_provider_build_group_and_boot_do_not_inherit_proof(self):
        for changed in (replace(RUN, source="other"), replace(RUN, version="2.0"),
                        replace(RUN, cpu_group="socket1")):
            with self.subTest(changed=changed):
                result = self.inspect(frame(1, 1100, run=changed), 1100, changed)
                self.assertTrue(all(row["reason"] == "provider_identity_unverified" for row in result["readings"]))
        self.inspect(frame(1, 1200), 1200)
        reused_start = replace(RUN, pid=551)
        rolled_back = self.inspect(frame(2, 1250, run=reused_start), 1250, reused_start)
        self.assertTrue(all(row["reason"] == "provider_session_rolled_back" for row in rolled_back["readings"]))

    def test_disallows_inferred_targets_and_identical_bindings(self):
        for other_target in ("cpu.package", "system.thermal_zone", "cpu.ccd_average"):
            with self.subTest(other_target=other_target), self.assertRaises(ValueError):
                CpuTemperatureProbe(replace(PIN, sensors=(replace(PINS[0], target=other_target), *PINS[1:])),
                                    freshness_ms=500)
        for key, value in (("sensor", PINS[1].sensor), ("original_label", PINS[1].original_label)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                CpuTemperatureProbe(replace(PIN, sensors=(PINS[0], PINS[1], replace(PINS[2], **{key: value}))),
                                    freshness_ms=500)

    def test_never_maps_unrecognized_or_ambiguous_rows_to_ccd2(self):
        baseline = frame(1, 1100)
        suspicious = [
            (change_row(baseline, 2, unit="°F"), "sensor_label_or_unit_changed"),
            (change_row(baseline, 2, original_label="L3 (CCD2)"), "sensor_label_or_unit_changed"),
            (change_row(baseline, 2, sensor="cpu-thermal-zone:0"), "sensor_missing"),
            (replace(baseline, readings=(*baseline.readings, baseline.readings[2])), "duplicate_sensor"),
            (change_row(baseline, 2, value=float("nan")), "invalid_sensor_measurement"),
            (change_row(baseline, 2, observed_at_ms=1150), "invalid_sensor_measurement"),
        ]
        for supplied, reason in suspicious:
            with self.subTest(reason=reason):
                channel = self.inspect(supplied, 1100)["readings"][2]
                self.assertEqual(channel["reason"], reason)
                self.assertIsNone(channel["value"])

    def test_same_marker_changed_value_and_reordered_markers_fail(self):
        self.inspect(frame(3, 1200), 1200)
        contradictory = change_row(frame(3, 1200), 1, value=40.0)
        self.assertEqual(self.inspect(contradictory, 1210)["readings"][1]["reason"], "sensor_marker_inconsistent")
        self.assertEqual(self.inspect(frame(2, 1220), 1220)["readings"][1]["reason"], "sensor_marker_inconsistent")
        self.assertEqual(self.inspect(frame(4, 1190), 1230)["readings"][1]["reason"], "sensor_marker_inconsistent")
        self.assertEqual(self.inspect(frame(4, 1240), 1240)["readings"][1]["fresh_successes"], 1)

    def test_clock_rollback_does_not_resurrect_expired_rows(self):
        self.inspect(frame(1, 1100), 1100)
        self.assertEqual(self.inspect(frame(1, 1100), 1800)["readings"][0]["status"], "stale")
        after_rewind = self.inspect(frame(1, 1100), 1200)
        self.assertTrue(all(row["reason"] == "assessment_clock_rolled_back" for row in after_rewind["readings"]))


if __name__ == "__main__":
    unittest.main()
