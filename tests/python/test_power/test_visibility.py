import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import support
from core.power import visibility

GROUP = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SETTING = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SECOND = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
UNGROUPED = "fea3413e-7e05-4911-9a71-700331f1c294"


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "VisibilityBackups"
        self.values = {}
        self.writes = 0
        self.fault = ""
        self.reset()
        self.stack = [
            patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}),
            patch.object(visibility, "visibility_lock", nullcontext),
            patch.object(visibility, "get_machine_id", return_value="test-machine"),
            patch.object(visibility, "get_attribute_state", side_effect=self.get_state),
            patch.object(visibility, "write_attribute_value", side_effect=self.write_state),
        ]
        for patcher in self.stack:
            patcher.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for patcher in reversed(self.stack):
            patcher.stop()

    def reset(self):
        self.values = {
            GROUP + "/": {"Exists": True, "Kind": "DWord", "Value": 7},
            GROUP + "/" + SETTING: {"Exists": True, "Kind": "DWord", "Value": 7},
            GROUP + "/" + SECOND: {"Exists": True, "Kind": "DWord", "Value": 7},
        }
        self.writes = 0
        self.fault = ""

    def get_state(self, group, setting):
        key = group + "/" + (setting or "")
        if key not in self.values:
            raise RuntimeError("missing node")
        value = self.values[key]
        return {
            "GroupId": group,
            "SettingId": setting or "",
            "Exists": value["Exists"],
            "Kind": value["Kind"],
            "Value": value["Value"],
            "Hidden": value["Kind"] == "DWord" and bool(value["Value"] & 1),
        }

    def write_state(self, group, setting, value):
        self.writes += 1
        if self.fault == "denied":
            raise RuntimeError("access denied")
        if self.fault == "readback":
            return
        self.values[group + "/" + (setting or "")]["Value"] = value

    def snapshot(self, setting=SETTING):
        return self.get_state(GROUP, setting)

    def test_reveal_clears_only_bit0_and_restore_returns_exact_value(self):
        path = visibility.enable_visibility(
            self.snapshot(), "test setting", backup_root=self.root
        )
        self.assertEqual(1, self.writes)
        self.assertEqual(6, self.values[GROUP + "/" + SETTING]["Value"])
        self.assertEqual(7, self.values[GROUP + "/"]["Value"])
        self.assertEqual(7, self.values[GROUP + "/" + SECOND]["Value"])
        record = visibility.read_visibility_record(path, self.root)
        self.assertEqual((7, 6, "Applied"), (record["Before"], record["After"], record["Phase"]))
        visibility.restore_visibility(path, self.root)
        self.assertEqual(7, self.values[GROUP + "/" + SETTING]["Value"])
        with self.assertRaisesRegex(RuntimeError, "已经恢复"):
            visibility.restore_visibility(path, self.root)

    def test_high_bits_survive_reveal_and_restore(self):
        self.values[GROUP + "/" + SETTING]["Value"] = 2147483649
        path = visibility.enable_visibility(
            self.snapshot(), "high bit", backup_root=self.root
        )
        self.assertEqual(2147483648, self.values[GROUP + "/" + SETTING]["Value"])
        visibility.restore_visibility(path, self.root)
        self.assertEqual(2147483649, self.values[GROUP + "/" + SETTING]["Value"])

    def test_group_reveal_does_not_rewrite_children(self):
        path = visibility.enable_visibility(
            self.snapshot(""), "group", backup_root=self.root
        )
        self.assertEqual(6, self.values[GROUP + "/"]["Value"])
        self.assertEqual(7, self.values[GROUP + "/" + SETTING]["Value"])
        visibility.restore_visibility(path, self.root)

    def test_stale_snapshot_and_invalid_kind_write_nothing(self):
        stale = self.snapshot()
        self.values[GROUP + "/" + SETTING]["Value"] = 3
        with self.assertRaisesRegex(RuntimeError, "其他程序"):
            visibility.enable_visibility(stale, "stale", backup_root=self.root)
        self.assertEqual(0, self.writes)

        for kind in ("Missing", "String"):
            self.reset()
            self.values[GROUP + "/" + SETTING]["Kind"] = kind
            self.values[GROUP + "/" + SETTING]["Exists"] = kind != "Missing"
            with self.assertRaisesRegex(RuntimeError, "没有可解除"):
                visibility.enable_visibility(
                    self.snapshot(), "invalid", backup_root=self.root
                )
            self.assertEqual(0, self.writes)

    def test_backup_failure_stops_before_native_write(self):
        blocked = Path(self.temp.name) / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")
        with self.assertRaises(OSError):
            visibility.enable_visibility(
                self.snapshot(), "backup failure", backup_root=blocked
            )
        self.assertEqual(0, self.writes)

    def test_failed_write_or_readback_reports_backup_and_never_succeeds(self):
        for fault in ("denied", "readback"):
            self.reset()
            self.fault = fault
            with self.assertRaisesRegex(RuntimeError, "属性备份"):
                visibility.enable_visibility(
                    self.snapshot(), "failure", backup_root=self.root
                )
            self.assertEqual(7, self.values[GROUP + "/" + SETTING]["Value"])
            record = json.loads(next(self.root.glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual("Prepared", record["Phase"])

    def test_restore_refuses_external_change(self):
        path = visibility.enable_visibility(
            self.snapshot(), "restore conflict", backup_root=self.root
        )
        self.values[GROUP + "/" + SETTING]["Value"] = 10
        count = self.writes
        with self.assertRaisesRegex(RuntimeError, "外部改动"):
            visibility.restore_visibility(path, self.root)
        self.assertEqual(count, self.writes)
        self.assertEqual(10, self.values[GROUP + "/" + SETTING]["Value"])

    def test_tampered_or_foreign_records_are_rejected(self):
        path = Path(visibility.enable_visibility(
            self.snapshot(), "tamper", backup_root=self.root
        ))
        record = visibility.read_visibility_record(path, self.root)
        count = self.writes

        record["Machine"] = "another-device"
        visibility.write_visibility_record(record, path)
        with self.assertRaisesRegex(ValueError, "其他电脑"):
            visibility.restore_visibility(path, self.root)

        record["Machine"] = "test-machine"
        record["Before"] = 31
        record["After"] = 6
        visibility.write_visibility_record(record, path)
        with self.assertRaisesRegex(ValueError, "备份无效"):
            visibility.restore_visibility(path, self.root)

        path.write_text("broken json", encoding="utf-8")
        with self.assertRaises(ValueError):
            visibility.restore_visibility(path, self.root)

        outside = Path(self.temp.name) / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "备份目录"):
            visibility.read_visibility_record(outside, self.root)
        self.assertEqual(count, self.writes)

    def test_visibility_entries_include_category_and_settings(self):
        def item(group, setting, name):
            return {
                "GroupId": group, "GroupName": "测试分类", "SettingId": setting,
                "Name": name, "AcValue": 1, "DcValue": 0, "Choices": [],
                "MetadataError": "",
            }

        all_settings = [
            item(GROUP, SETTING, "隐藏测试"),
            item(GROUP, SECOND, "普通设置"),
            item(UNGROUPED, SECOND, "无分组"),
        ]
        self.values[UNGROUPED + "/" + SECOND] = {
            "Exists": True, "Kind": "DWord", "Value": 7
        }
        with patch.object(visibility.settings, "snapshot", return_value={
            "Settings": all_settings, "SettingsError": ""
        }):
            entries = visibility.visibility_entries(support.PLAN_A)
        keys = [entry["Key"] for entry in entries]
        self.assertEqual(GROUP + "/", keys[0])
        self.assertEqual(GROUP + "/" + SETTING, keys[1])
        self.assertNotIn(UNGROUPED + "/", keys)
        self.assertEqual("整个分类", entries[0]["Kind"])
        self.assertEqual(2, entries[0]["Count"])
        self.assertEqual("单个设置", entries[1]["Kind"])
        self.assertTrue(entries[1]["ParentHidden"])

    def test_visibility_data_collects_active_records_and_invalid_files(self):
        applied = visibility.enable_visibility(
            self.snapshot(), "applied", backup_root=self.root
        )
        restored_record = visibility.read_visibility_record(applied, self.root)
        visible_path = self.root / "visible.json"
        restored_record["Phase"] = "Restored"
        visibility.write_visibility_record(restored_record, visible_path)
        broken = self.root / "broken.json"
        broken.write_text("broken", encoding="utf-8")

        with patch.object(visibility, "visibility_entries", return_value=[]):
            data = visibility.visibility_data(support.PLAN_A, backup_root=self.root)
        self.assertEqual(1, data["invalid"])
        self.assertEqual([applied], list(data["records"].values()))


class AttributePathTests(unittest.TestCase):
    class FakeKey:
        def __init__(self):
            self.closed = False

        def Close(self):
            self.closed = True

    def setUp(self):
        self.key = self.FakeKey()
        self.paths = []
        self.open_patch = patch.object(
            visibility.winreg, "OpenKey", side_effect=self.open_key
        )
        self.open_patch.start()
        self.addCleanup(self.open_patch.stop)

    def open_key(self, root, path, reserved, access):
        self.paths.append(path)
        return self.key

    def test_ungrouped_setting_lives_directly_under_power_settings(self):
        with patch.object(
            visibility.winreg, "QueryValueEx",
            return_value=(2, visibility.winreg.REG_DWORD),
        ):
            state = visibility.get_attribute_state(UNGROUPED, SETTING)
        self.assertEqual([visibility.SETTINGS_KEY + "\\" + SETTING], self.paths)
        self.assertEqual({
            "GroupId": UNGROUPED, "SettingId": SETTING, "Exists": True,
            "Kind": "DWord", "Value": 2, "Hidden": False,
        }, state)

    def test_normal_group_and_setting_paths_stay_separate(self):
        with patch.object(
            visibility.winreg, "QueryValueEx",
            return_value=(7, visibility.winreg.REG_DWORD),
        ):
            group = visibility.get_attribute_state(GROUP, "")
            setting = visibility.get_attribute_state(GROUP, SETTING)
        self.assertEqual([
            visibility.SETTINGS_KEY + "\\" + GROUP,
            visibility.SETTINGS_KEY + "\\" + GROUP + "\\" + SETTING,
        ], self.paths)
        self.assertEqual(7, group["Value"])
        self.assertEqual(7, setting["Value"])

    def test_absent_attributes_value_is_missing_kind(self):
        with patch.object(
            visibility.winreg, "QueryValueEx", side_effect=FileNotFoundError
        ):
            state = visibility.get_attribute_state(GROUP, SETTING)
        self.assertEqual({
            "GroupId": GROUP, "SettingId": SETTING, "Exists": False,
            "Kind": "Missing", "Value": None, "Hidden": False,
        }, state)

    def test_ungrouped_category_does_not_open_the_registry(self):
        with patch.object(
            visibility.winreg, "OpenKey",
            side_effect=AssertionError("group node must not be opened"),
        ):
            state = visibility.get_attribute_state(UNGROUPED, "")
        self.assertEqual("Missing", state["Kind"])
        self.assertFalse(state["Exists"])


if __name__ == "__main__":
    unittest.main()
