"""Preset CLI evidence regressions; no Windows calls or power writes."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

WINDOWS_TESTS = Path(__file__).resolve().parents[1] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), str(WINDOWS_TESTS.parents[1] / "src"), *sys.path]):
    import power_acceptance as acceptance
    from core import power_plans

BASE = "381b4222-f694-41f0-9685-ff5bb260df2e"
CREATED = "de0cc242-15fd-414b-a9a2-b974b76ec8f5"
GROUP = "54533251-82be-4824-96c1-47b60b740d00"
SETTING = "893dee8e-2bef-41e0-89c6-b55d0929964c"
KEY = GROUP + "/" + SETTING
NAME = "PPM 验收 performance 12345678"


class PresetCliEvidenceTests(unittest.TestCase):
    def run_case(self, cli_output, *, native_name=NAME):
        runner = object.__new__(acceptance.Acceptance)
        runner.original = {BASE: {"values": {KEY: [5, 5]}}}
        runner.owned = {CREATED: {}}
        runner.power = Mock(wraps=power_plans)
        runner.power.get_active_plan_id.side_effect = [BASE, BASE, CREATED]
        runner.power._read_plan_name.return_value = native_name
        runner.power.activate = Mock()
        runner.settings = Mock()
        setting = {"GroupId": GROUP, "SettingId": SETTING, "AcValue": 5, "DcValue": 5,
                   "Min": 0, "Max": 100, "Increment": 1}
        runner.settings.snapshot.return_value = {"Settings": [setting]}
        runner.presets = Mock()
        runner.presets.preview.return_value = {"Items": [
            {"GroupId": GROUP, "SettingId": SETTING, "Key": KEY, "Name": "processor",
             "Selected": True, "Ac": {"Target": 100, "Current": 5, "Changed": True},
             "Dc": {"Target": 5, "Current": 5, "Changed": False}},
        ]}
        runner.presets.create.return_value = {
            "PlanId": CREATED, "Complete": True, "Unconfirmed": False, "Failed": []}
        runner.system = Mock()
        runner.system.powercfg.return_value = cli_output
        runner.plans = Mock()
        runner.verify_values = Mock(return_value="fixture")
        runner.delete_owned = Mock()
        runner.restore_active = Mock()
        with tempfile.TemporaryDirectory() as folder:
            runner.directory = Path(folder)
            backup = runner.directory / "performance.pow"
            backup.write_bytes(b"test only")
            runner.plans.export_plan.return_value = str(backup)
            with patch.object(acceptance.uuid, "uuid4", return_value=Mock(hex="12345678")):
                result = runner.preset_case("performance", 0)
        runner.verify_values.assert_called_once_with(CREATED, {KEY: [99, 5]}, [KEY])
        return result["unicode_name_readback"]

    def test_preset_locates_guid_and_retains_cli_name_as_separate_evidence(self):
        for marker, shown, expected_match in (("", NAME, True), (" *", "PPM ?? (test) 12345678", False)):
            with self.subTest(marker=marker, shown=shown):
                output = (f"Power Scheme GUID: {BASE}  (Balanced) *\n"
                          f"电源方案 GUID: {CREATED.upper()}  ({shown}){marker}\n")
                result = self.run_case(output)
                self.assertTrue(result["native_matches_expected"])
                self.assertEqual(result["cli_matches_native"], expected_match)
                self.assertEqual(result["cli_sha256"], acceptance.digest(shown.encode("utf-8")))

    def test_preset_still_rejects_missing_duplicate_and_malformed_cli_rows(self):
        row = f"Power Scheme GUID: {CREATED}  ({NAME})"
        for output in (f"Power Scheme GUID: {BASE}  ({NAME})", row + "\n" + row,
                       row + f"\nPower Scheme GUID: {CREATED} unexpected",
                       f"Power Scheme GUID: {CREATED} unexpected"):
            with self.subTest(output=output), self.assertRaisesRegex(AssertionError, "CLI name evidence"):
                self.run_case(output)

    def test_matching_cli_cannot_replace_exact_native_name(self):
        with self.assertRaisesRegex(AssertionError, "exact Unicode name"):
            self.run_case(f"Power Scheme GUID: {CREATED}  ({NAME})", native_name="wrong")


if __name__ == "__main__":
    unittest.main()
