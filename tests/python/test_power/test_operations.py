import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from core.common import appearance
from desktop.power import operations


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_legacy_window_options_do_not_override_workspace_or_theme(self):
        path = appearance.appearance_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"Mode":"Light","Accent":"Rose","Workspace":"pro",'
                        '"WindowSize":"Compact","Position":[-900,52]}', encoding="utf-8")
        self.assertEqual(appearance.read_appearance(), dict(Mode="Light", Accent="Rose", Workspace="pro"))
        appearance.save_appearance("Dark", "Ocean")
        self.assertEqual(appearance.read_appearance(), dict(Mode="Dark", Accent="Ocean", Workspace="pro"))
        with self.assertRaises(ValueError):
            appearance.save_appearance("Dark", "Ocean", workspace="root")

    def test_default_round_trip_and_damaged_fallback(self):
        self.assertEqual(appearance.DEFAULT, appearance.read_appearance())
        appearance.save_appearance("Dark", "Ocean")
        self.assertEqual(
            {"Mode": "Dark", "Accent": "Ocean"}, appearance.read_appearance()
        )
        self.assertEqual([], list(appearance.appearance_file().parent.glob("*.tmp")))

        appearance.appearance_file().write_text("{broken", encoding="utf-8")
        self.assertEqual(appearance.DEFAULT, appearance.read_appearance())
        appearance.appearance_file().write_text("x" * 5000, encoding="utf-8")
        self.assertEqual(appearance.DEFAULT, appearance.read_appearance())

    def test_invalid_values_are_rejected_without_replacing_file(self):
        appearance.save_appearance("Light", "Rose")
        with self.assertRaises(ValueError):
            appearance.save_appearance("Blue", "Rose")
        with self.assertRaises(ValueError):
            appearance.save_appearance("Light", "Purple")
        self.assertEqual(
            {"Mode": "Light", "Accent": "Rose"}, appearance.read_appearance()
        )


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.plan = {"id": support.PLAN_B, "name": "测试计划", "active": False}
        self.backup = str(Path(self.temp.name) / "backup.pow")

    def test_every_action_is_connected(self):
        with patch.object(operations.plans, "copy_plan", return_value=self.plan), \
                patch.object(operations.plans, "rename_plan",
                             return_value=(self.plan, self.backup)), \
                patch.object(operations.plans, "delete_plan", return_value=self.backup), \
                patch.object(operations.plans, "export_plan", return_value="x.pow"), \
                patch.object(operations.plans, "import_plan", return_value=self.plan), \
                patch.object(operations.plans, "get_managed_plan", return_value=self.plan), \
                patch.object(operations.settings, "snapshot", return_value={
                    "Settings": [], "SettingsError": "", "PlanId": support.PLAN_B,
                    "RawOutput": "",
                }), \
                patch.object(operations.settings, "save_setting", return_value={
                    "BackupPath": self.backup, "Changed": True, "PlanId": support.PLAN_B,
                }), \
                patch.object(operations.visibility, "visibility_data", return_value={
                    "entries": [], "records": {}, "invalid": 0,
                }), \
                patch.object(operations.visibility, "enable_visibility",
                             return_value=self.backup), \
                patch.object(operations.visibility, "restore_visibility"), \
                patch.object(operations.appearance, "read_appearance",
                             return_value=appearance.DEFAULT), \
                patch.object(operations.appearance, "save_appearance",
                             return_value={"Mode": "Dark", "Accent": "Ocean"}):
            calls = {
                "copy": {"id": support.PLAN_B, "name": "副本"},
                "rename": {"id": support.PLAN_B, "name": "新名", "expected": "测试计划"},
                "delete": {"id": support.PLAN_B, "expected": "测试计划"},
                "export": {"id": support.PLAN_B, "path": "x.pow", "overwrite": False},
                "import": {"path": "x.pow"},
                "snapshot": {"id": support.PLAN_B, "hidden": True},
                "save": {"id": support.PLAN_B, "setting": {}, "ac": "60", "dc": "30"},
                "visibility": {"id": support.PLAN_B},
                "reveal": {"snapshot": {}, "name": "x"},
                "restoreVisibility": {"path": self.backup},
                "appearance": {},
                "setAppearance": {"mode": "Dark", "accent": "Ocean"},
            }
            results = {action: operations.execute(action, **values)
                       for action, values in calls.items()}
        self.assertEqual({"Id": support.PLAN_B, "Name": "测试计划", "IsActive": False},
                         results["copy"]["value"])
        self.assertEqual({"Id": support.PLAN_B, "Name": "测试计划", "IsActive": False},
                         results["rename"]["value"])
        self.assertEqual({"Id": support.PLAN_B, "Name": "测试计划", "IsActive": False},
                         results["import"]["value"])
        self.assertEqual(self.backup, results["rename"]["backup"])
        self.assertEqual(self.backup, results["delete"]["value"])
        self.assertEqual(self.backup, results["delete"]["backup"])
        self.assertEqual(self.backup, results["save"]["backup"])
        self.assertEqual(self.backup, results["reveal"]["backup"])
        self.assertIsNone(results["copy"]["backup"])
        self.assertIsNone(results["import"]["backup"])
        self.assertIsNone(results["restoreVisibility"]["backup"])

    def test_plan_actions_use_legacy_field_names(self):
        with patch.object(operations.plans, "copy_plan", return_value=self.plan), \
                patch.object(operations.plans, "rename_plan",
                             return_value=(self.plan, self.backup)), \
                patch.object(operations.plans, "import_plan", return_value=self.plan):
            values = [
                operations.execute("copy", id=support.PLAN_B, name="副本")["value"],
                operations.execute("rename", id=support.PLAN_B, name="新名",
                                   expected="测试计划")["value"],
                operations.execute("import", path="x.pow")["value"],
            ]
        expected = {"Id": support.PLAN_B, "Name": "测试计划", "IsActive": False}
        for value in values:
            self.assertEqual(expected, value)
            self.assertNotIn("id", value)
            self.assertNotIn("name", value)
            self.assertNotIn("active", value)

    def test_boolean_arguments_are_strict_and_rejected_before_business_calls(self):
        with patch.object(operations.plans, "export_plan") as export, \
                patch.object(operations.plans, "get_managed_plan") as managed, \
                patch.object(operations.settings, "snapshot") as snapshot:
            for bad in ("false", "true", 1, 0, None, []):
                with self.assertRaisesRegex(ValueError, "布尔值"):
                    operations.execute("export", id=support.PLAN_B, path="x.pow",
                                       overwrite=bad)
                with self.assertRaisesRegex(ValueError, "布尔值"):
                    operations.execute("snapshot", id=support.PLAN_B, hidden=bad)
            export.assert_not_called()
            managed.assert_not_called()
            snapshot.assert_not_called()

        with patch.object(operations.plans, "export_plan", return_value="x.pow") as export, \
                patch.object(operations, "_snapshot", return_value={}) as snapshot:
            operations.execute("export", id=support.PLAN_B, path="x.pow")
            operations.execute("snapshot", id=support.PLAN_B)
        self.assertIs(False, export.call_args.args[2])
        self.assertIs(False, snapshot.call_args.args[1])

    def test_backup_does_not_leak_between_calls(self):
        with patch.object(operations.plans, "delete_plan", return_value=self.backup), \
                patch.object(operations.plans, "copy_plan", return_value=self.plan):
            first = operations.execute("delete", id=support.PLAN_B, expected="测试计划")
            second = operations.execute("copy", id=support.PLAN_B, name="副本")
        self.assertEqual(self.backup, first["backup"])
        self.assertIsNone(second["backup"])

    def test_snapshot_adds_read_only_reason(self):
        writable = {
            "GroupId": support.GROUP, "GroupName": "显示", "SettingId": support.RANGE,
            "Name": "显示超时", "AcValue": 60, "DcValue": 30, "Unit": "秒",
            "Min": 0, "Max": 3600, "Increment": 5, "Choices": [],
            "MetadataError": "",
        }
        blocked = dict(writable, MetadataError="设置元数据含重复字段，保持只读。")
        with patch.object(operations.plans, "get_managed_plan", return_value=self.plan), \
                patch.object(operations.settings, "snapshot", return_value={
                    "PlanId": support.PLAN_B, "RawOutput": "",
                    "Settings": [writable, blocked], "SettingsError": "",
                }):
            result = operations.execute("snapshot", id=support.PLAN_B, hidden=False)
        self.assertEqual("", result["value"]["Settings"][0]["ReadOnlyReason"])
        self.assertIn("重复字段", result["value"]["Settings"][1]["ReadOnlyReason"])

    def test_unknown_action_and_missing_arguments_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "未知操作"):
            operations.execute("explode")
        with self.assertRaisesRegex(ValueError, "缺少参数"):
            operations.execute("copy", id=support.PLAN_B)


if __name__ == "__main__":
    unittest.main()
