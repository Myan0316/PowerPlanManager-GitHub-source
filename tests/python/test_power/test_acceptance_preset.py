"""Preset CLI evidence regressions; no Windows calls or power writes."""

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

WINDOWS_TESTS = Path(__file__).resolve().parents[2] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), str(WINDOWS_TESTS.parents[1] / "src"), *sys.path]):
    from power_cases import power_acceptance as acceptance
    from core.power import power_plans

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


class PartialPresetAcceptanceFixtureTests(unittest.TestCase):
    def case(self, *, native_copy_values=(120, 300), fire_injection=True):
        runner = object.__new__(acceptance.Acceptance)
        runner.original_active = BASE
        runner.owned = {}
        runner.list_ids = lambda: {BASE, *runner.owned}
        runner.settings = Mock()
        runner.settings.get_managed_setting.return_value = {
            "AcValue": 120, "DcValue": 300, "Min": 0, "Max": 600, "Increment": 5}
        runner.presets = Mock()
        runner.presets.SETTINGS = {"display_off": (GROUP, SETTING)}
        runner.power = Mock()
        runner.power.get_active_plan_id.return_value = BASE
        runner.oracle = Mock()
        runner.oracle.read.side_effect = lambda plan, *_: [120, 300] if plan == BASE else list(native_copy_values)
        runner.delete_owned = Mock()
        original_rename = Mock()
        session_cls = SimpleNamespace(rename=original_rename)
        runner.privileged = SimpleNamespace(WriteSession=session_cls)

        class Denied(RuntimeError):
            pass
        runner.elevation = SimpleNamespace(ElevationDenied=Denied)

        def create(base, name, items, *, activate, expected_active):
            self.assertEqual((base, activate, expected_active), (BASE, True, BASE))
            self.assertEqual(items, [{"GroupId": GROUP, "SettingId": SETTING, "Name": "关闭显示器", "Ac": 125}])
            runner.owned[CREATED] = {}
            if fire_injection:
                with self.assertRaisesRegex(Denied, "after real duplication"):
                    session_cls.rename(SimpleNamespace(config=SimpleNamespace(operation="preset")),
                                       CREATED, name, "original")
            return {"Complete": False, "Stage": "rename", "Error": "denied",
                    "PlanId": CREATED, "Activated": False}
        runner.presets.create.side_effect = create
        return runner, session_cls, original_rename

    def test_fixture_requests_real_change_and_verifies_copy_and_cleanup(self):
        runner, session, original_rename = self.case()
        outcome = runner.partial_preset_case()
        self.assertEqual(outcome["requested_changed_ac"], 125)
        self.assertEqual(outcome["native_ac_dc_unmodified"], [120, 300])
        self.assertIs(session.rename, original_rename)
        runner.delete_owned.assert_called_once_with(CREATED)

    def test_fake_success_without_fault_or_preserved_values_does_not_pass(self):
        for options, message in (({"fire_injection": False}, "exactly once"),
                                 ({"native_copy_values": (125, 300)}, "preserve")):
            with self.subTest(options=options):
                runner, session, original_rename = self.case(**options)
                with self.assertRaisesRegex(AssertionError, message):
                    runner.partial_preset_case()
                self.assertIs(session.rename, original_rename)
                runner.delete_owned.assert_not_called()


if __name__ == "__main__":
    unittest.main()
