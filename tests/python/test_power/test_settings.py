import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from core.power import power_plans, settings
from core.platform import system


class ParseTests(unittest.TestCase):
    def test_english_and_chinese_ranges(self):
        for language in ("en", "zh"):
            parsed = settings.parse_settings(support.query_output(
                {"ac": 60, "dc": 30}, language
            ))
            self.assertEqual(1, len(parsed))
            item = parsed[0]
            self.assertEqual(support.RANGE, item["SettingId"])
            self.assertEqual(60, item["AcValue"])
            self.assertEqual(30, item["DcValue"])
            self.assertEqual(5, item["Increment"])
            self.assertEqual("", item["MetadataError"])

    def test_missing_dc_and_duplicate_fields_become_read_only(self):
        text = support.query_output({"ac": 60, "dc": 30})
        missing = "\n".join(
            line for line in text.splitlines() if "Current DC" not in line
        )
        item = settings.parse_settings(missing)[0]
        self.assertIn("交流/直流", item["MetadataError"])
        self.assertIsNotNone(settings.read_only_reason(item, "60"))
        duplicate = text.replace(
            "    Current AC Power Setting Index: 0x0000003c",
            "    Current AC Power Setting Index: 0x0000003c\n"
            "    Current AC Power Setting Index: 0x0000003c",
        )
        item = settings.parse_settings(duplicate)[0]
        self.assertIn("重复字段", item["MetadataError"])

    def test_ambiguous_enumeration_is_read_only(self):
        text = f"""Power Scheme GUID: {support.PLAN_B}  (Test)
  Subgroup GUID: {support.GROUP}  (Display)
    Power Setting GUID: {support.ENUM}  (Slide show)
      Possible Setting Index: 010
      Possible Setting Friendly Name: Ten
      Current AC Power Setting Index: 0x00000001
      Current DC Power Setting Index: 0x00000000
"""
        item = settings.parse_settings(text)[0]
        self.assertIsNone(item["Choices"][0]["Value"])
        self.assertIsNotNone(settings.read_only_reason(item, "10"))
        self.assertIsNotNone(settings.read_only_reason(item, "16"))

    def test_explicit_and_alpha_hex_choices(self):
        for raw, expected in (("0x10", 16), ("00a", 10)):
            text = f"""Subgroup GUID: {support.GROUP}  (Display)
    Power Setting GUID: {support.ENUM}  (Slide show)
      Possible Setting Index: {raw}
      Possible Setting Friendly Name: Value
      Current AC Power Setting Index: 0x00000001
      Current DC Power Setting Index: 0x00000000
"""
            item = settings.parse_settings(text)[0]
            self.assertEqual(expected, item["Choices"][0]["Value"])

    def test_setting_without_subgroup_is_read_only_not_a_crash(self):
        text = f"""Power Setting GUID: {support.RANGE}  (Timeout)
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0x00000e10
      Possible Setting Increment: 0x00000005
      Current AC Power Setting Index: 0x0000003c
      Current DC Power Setting Index: 0x0000001e
"""
        item = settings.parse_settings(text)[0]
        self.assertIsNone(item["GroupId"])
        self.assertIn("分组", item["MetadataError"])

    def test_duplicate_setting_guid_and_empty_output_are_errors(self):
        block = f"""Subgroup GUID: {support.GROUP}  (Display)
    Power Setting GUID: {support.RANGE}  (Timeout)
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0x00000e10
      Possible Setting Increment: 0x00000005
      Current AC Power Setting Index: 0x0000003c
      Current DC Power Setting Index: 0x0000001e
"""
        with self.assertRaisesRegex(ValueError, "重复 GUID"):
            settings.parse_settings(block + block)
        with self.assertRaisesRegex(ValueError, "没有读取到"):
            settings.parse_settings("unrecognized output")


class ValidationTests(unittest.TestCase):
    def test_uint32_and_range_validation(self):
        setting = {"Min": 0, "Max": 4294967295, "Increment": 1, "Choices": [],
                   "MetadataError": ""}
        self.assertIsNone(settings.read_only_reason(setting, "0"))
        self.assertIsNone(settings.read_only_reason(setting, "4294967295"))
        for bad in ("-1", "4294967296", "1.5", "NaN", "1e3", "0x10", "", " "):
            self.assertIsNotNone(settings.read_only_reason(setting, bad), bad)
        offset = {"Min": 3, "Max": 23, "Increment": 5, "Choices": [],
                  "MetadataError": ""}
        self.assertIsNone(settings.read_only_reason(offset, "8"))
        self.assertIsNotNone(settings.read_only_reason(offset, "10"))
        self.assertIsNotNone(settings.read_only_reason(offset, "24"))

    def test_enumeration_and_unknown_metadata(self):
        setting = {"Choices": [{"Value": 0}, {"Value": 1}], "MetadataError": ""}
        self.assertIsNone(settings.read_only_reason(setting, "1"))
        self.assertIsNotNone(settings.read_only_reason(setting, "2"))
        unknown = {"Min": None, "Max": None, "Increment": None,
                   "Choices": [], "MetadataError": ""}
        self.assertIsNotNone(settings.read_only_reason(unknown, "1"))


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fake = support.MockPowerCfg()
        self.stack = []
        for patcher in (
            patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}),
            patch.object(power_plans, "read_timeouts", return_value={}),
            patch.object(power_plans, "_read_plan_name", side_effect=self.fake.native_plan_name),
            patch.object(system, "powercfg", self.fake),
        ):
            patcher.start()
            self.stack.append(patcher)
        self.addCleanup(self._stop)

    def _stop(self):
        for patcher in reversed(self.stack):
            patcher.stop()

    def baseline(self):
        return settings.get_managed_setting(support.PLAN_B, support.GROUP, support.RANGE)

    def test_invalid_setting_payload_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "设置数据无效"):
            settings.save_setting(support.PLAN_B, None, "120", "65")
        self.assertEqual([], self.fake.writes())

    def test_valid_transaction_writes_and_verifies(self):
        baseline = self.baseline()
        result = settings.save_setting(
            support.PLAN_B, baseline, "120", "65",
            backup_root=Path(self.temp.name) / "Backups",
        )
        self.assertTrue(result["Changed"])
        self.assertEqual(120, self.fake.plans[support.PLAN_B]["ac"])
        self.assertEqual(65, self.fake.plans[support.PLAN_B]["dc"])
        self.assertTrue(Path(result["BackupPath"]).is_file())
        verbs = self.fake.verbs()
        self.assertIn("/setacvalueindex", verbs)
        self.assertIn("/setdcvalueindex", verbs)

    def test_noop_issues_no_write_and_no_backup(self):
        baseline = self.baseline()
        fake = self.fake
        result = settings.save_setting(support.PLAN_B, baseline, "60", "30")
        self.assertFalse(result["Changed"])
        self.assertIsNone(result["BackupPath"])
        self.assertEqual([], fake.writes())

    def test_backup_failure_blocks_all_writes(self):
        baseline = self.baseline()
        self.fake.fail_export = True
        with self.assertRaisesRegex(RuntimeError, "export failed"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertEqual([], self.fake.writes())
        self.assertEqual(60, self.fake.plans[support.PLAN_B]["ac"])

    def test_conflict_during_backup_blocks_write(self):
        baseline = self.baseline()
        self.fake.conflict_after_export = True
        with self.assertRaisesRegex(RuntimeError, "其他程序"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertNotIn("/setacvalueindex", self.fake.verbs())
        self.assertEqual(155, self.fake.plans[support.PLAN_B]["ac"])

    def test_dc_failure_rolls_back_this_transaction_ac(self):
        baseline = self.baseline()
        self.fake.fail_dc = True
        with self.assertRaisesRegex(RuntimeError, "交流值已恢复并核对"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertEqual(60, self.fake.plans[support.PLAN_B]["ac"])
        self.assertEqual(30, self.fake.plans[support.PLAN_B]["dc"])
        self.assertEqual(2, self.fake.verbs().count("/setacvalueindex"))

    def test_rollback_does_not_overwrite_external_change(self):
        baseline = self.baseline()
        self.fake.external_ac_on_dc_failure = True
        with self.assertRaisesRegex(RuntimeError, "未覆盖"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertEqual(155, self.fake.plans[support.PLAN_B]["ac"])
        self.assertEqual(1, self.fake.verbs().count("/setacvalueindex"))

    def test_silent_write_is_never_reported_as_applied(self):
        baseline = self.baseline()
        self.fake.silent_ac = True
        with self.assertRaisesRegex(RuntimeError, "设置修改未完成"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertEqual(60, self.fake.plans[support.PLAN_B]["ac"])
        self.assertEqual(30, self.fake.plans[support.PLAN_B]["dc"])

    def test_stale_baseline_and_invalid_values_block_writes(self):
        baseline = self.baseline()
        self.fake.plans[support.PLAN_B]["ac"] = 155
        with self.assertRaisesRegex(RuntimeError, "其他程序"):
            settings.save_setting(support.PLAN_B, baseline, "120", "65")
        self.assertEqual([], self.fake.writes())

        baseline = self.baseline()
        for ac in ("121", "4294967296"):
            with self.assertRaises(ValueError):
                settings.save_setting(support.PLAN_B, baseline, ac, "65")
        self.assertEqual([], self.fake.writes())

    def test_snapshot_parse_failure_is_reported_not_raised(self):
        with patch.object(system, "powercfg", return_value="unrecognized output"):
            data = settings.snapshot(support.PLAN_B)
        self.assertEqual([], data["Settings"])
        self.assertTrue(data["SettingsError"])


if __name__ == "__main__":
    unittest.main()
