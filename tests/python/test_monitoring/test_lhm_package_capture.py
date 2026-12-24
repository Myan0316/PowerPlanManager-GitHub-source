import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import support  # Match existing source import setup.
from core.monitoring import lhm_package_capture as probe


HARDWARE = "/intelcpu/0"
SENSOR = "/intelcpu/0/temperature/7"  # Fixture only; not a real CPU mapping.


def sensor(sensor_id=SENSOR, label="CPU Package", kind="Temperature", value="59.0"):
    return {"SensorId": sensor_id, "Text": label, "Type": kind,
            "RawValue": value, "Value": "fixture text", "Children": []}


def machine(*rows, hardware=HARDWARE):
    return {"Children": [{"Text": "fixture host", "Children": [
        {"HardwareId": hardware, "Text": "fixture processor", "Children": [
            {"Text": "fixture category", "Children": list(rows)}
        ]}
    ]}]}


class LhmPackageCaptureTests(unittest.TestCase):
    def inspect(self, obj, pin=SENSOR, hardware=HARDWARE, version="0.9.6"):
        return probe.inspect_capture(json.dumps(obj).encode(), expected_version=version,
                                     hardware_id=hardware, sensor_pin=pin)

    def test_structurally_identified_package_stays_unavailable_without_source_read_evidence(self):
        same_name_power = sensor("/intelcpu/0/power/0", kind="Power", value="30")
        core = sensor("/intelcpu/0/temperature/2", label="CPU Core #1")
        claimed_time = {**sensor(), "timestamp": 123, "success": True, "sequence": 600}
        result = self.inspect(machine(claimed_time, same_name_power, core))
        self.assertEqual(result["reason"], "no_per_sensor_acquisition_evidence")
        self.assertEqual(result["candidate_sensor_ids"], [SENSOR])
        self.assertEqual(result["target"], "cpu.package")
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["value"])
        self.assertIsNone(result["observed_at_ms"])
        self.assertNotIn("fixture host", json.dumps(result))
        self.assertNotIn("59.0", json.dumps(result))

    def test_other_measured_objects_are_not_package_candidates(self):
        for row in (
            sensor("/intelcpu/0/power/0", kind="Power"),
            sensor(label="CPU Core #1"),
            sensor(label="Core Average"),
            sensor(label="CPU CCD1 (Tdie)"),
            sensor("/gpu-nvidia/0/temperature/7"),
            sensor("/acpi/0/temperature/0"),
            sensor("/amdcpu/0/temperature/7", label="CPU (Tctl/Tdie)"),
            sensor("/intelcpu/1/temperature/7"),
        ):
            with self.subTest(row=row):
                result = self.inspect(machine(row))
                self.assertEqual(result["reason"], "package_temperature_candidate_missing")
                self.assertEqual(result["candidate_sensor_ids"], [])

    def test_candidate_can_be_identified_without_approving_a_mapping(self):
        unpinned = self.inspect(machine(sensor()), pin=None)
        self.assertEqual(unpinned["reason"], "package_temperature_candidate_needs_pin")
        self.assertIsNone(unpinned["value"])
        changed = self.inspect(machine(sensor("/intelcpu/0/temperature/8")))
        self.assertEqual(changed["reason"], "pinned_package_sensor_changed")
        self.assertIsNone(changed["value"])
        self.assertEqual(self.inspect(machine(sensor()), pin="/intelcpu/1/temperature/7")["reason"],
                         "sensor_pin_outside_selected_package")
        self.assertEqual(self.inspect(machine(sensor(), hardware="/intelcpu/1"))["reason"],
                         "selected_intel_package_missing")

    def test_selected_host_path_alone_cannot_resolve_duplicate_packages(self):
        ambiguous = self.inspect(machine(sensor(), sensor("/intelcpu/0/temperature/9")))
        self.assertEqual(ambiguous["reason"], "package_temperature_candidates_ambiguous")
        self.assertIsNone(ambiguous["value"])
        self.assertEqual(self.inspect(machine(sensor(), sensor()))["reason"], "invalid_capture")

    def test_unknown_build_and_non_intel_hardware_refuse_import(self):
        self.assertEqual(self.inspect(machine(sensor()), version="0.9.5")["reason"],
                         "provider_version_not_reviewed")
        self.assertEqual(self.inspect(machine(sensor()), hardware="/amdcpu/0", pin=None)["reason"],
                         "unsupported_or_unpinned_intel_package")

    def test_empty_package_value_is_not_the_same_as_a_zero_string(self):
        self.assertEqual(self.inspect(machine(sensor(value="   ")))["reason"], "pinned_sensor_value_missing")
        zero = self.inspect(machine(sensor(value="0")))
        self.assertEqual(zero["reason"], "no_per_sensor_acquisition_evidence")
        self.assertIsNone(zero["value"])

    def test_unbounded_malformed_and_duplicate_field_inputs_fail_closed(self):
        for raw, reason in (
            (b" " * (probe.MAX_BYTES + 1), "capture_missing_or_over_limit"),
            (b'{"Children":[],"Children":[]}', "invalid_capture"),
            (b'{"Children":[NaN]}', "invalid_capture"),
            (bytes([255]), "invalid_capture"),
            (b'{"Children":[{}]}', "invalid_capture"),
            (b'{"Children":[' * 2048 + b'{"Children":[]}' + b"]}" * 2048, "invalid_capture"),
        ):
            with self.subTest(length=len(raw), reason=reason):
                self.assertEqual(probe.inspect_capture(raw, expected_version="0.9.6",
                                                      hardware_id=HARDWARE)["reason"], reason)

    def test_offline_cli_on_disposable_fixture_does_not_publish_a_temperature(self):
        source = Path(__file__).resolve().parents[3] / "src"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "captured-data.json"
            original = json.dumps(machine(sensor())).encode()
            path.write_bytes(original)
            result = subprocess.run(
                [sys.executable, "-B", "-m", "core.monitoring.lhm_package_capture", str(path), "--version", "0.9.6",
                 "--hardware-id", HARDWARE, "--sensor-pin", SENSOR],
                env={**os.environ, "PYTHONPATH": str(source)}, capture_output=True,
                check=True, timeout=7,
            )
            decoded = json.loads(result.stdout)
            self.assertEqual(decoded["reason"], "no_per_sensor_acquisition_evidence")
            self.assertEqual(decoded["status"], "unavailable")
            self.assertIsNone(decoded["value"])
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
