import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from core.power import plans, power_plans
from core.platform import system


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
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

    def test_list_names_nested_parentheses_and_active_marker(self):
        self.fake.plans[support.PLAN_A]["name"] = "平衡 (默认)"
        listed = power_plans.list_plans()
        self.assertEqual(2, len(listed))
        self.assertEqual({"id", "name", "active", "timeouts"}, set(listed[0]))
        self.assertEqual("平衡 (默认)", listed[0]["name"])
        self.assertTrue(listed[0]["active"])
        self.assertFalse(listed[1]["active"])

    def test_malformed_and_duplicate_active_lists_fail(self):
        self.fake.malformed_list = True
        with self.assertRaises(ValueError):
            power_plans.list_plans()

    def test_active_guid_ignores_guid_inside_name(self):
        self.fake.plans[support.PLAN_A]["name"] = f"name ({support.PLAN_B})"
        self.assertEqual(support.PLAN_A, power_plans.get_active_plan_id())

    def test_copy_creates_new_inactive_guid_and_preserves_name(self):
        name = '中文 (高效) & ! % "quoted" \\'
        created = plans.copy_plan(support.PLAN_A, name)
        self.assertNotIn(created["id"], (support.PLAN_A, support.PLAN_B))
        self.assertEqual(name, self.fake.plans[created["id"]]["name"])
        self.assertEqual(support.PLAN_A, self.fake.active)
        self.assertIn("/duplicatescheme", self.fake.verbs())
        self.assertIn("/changename", self.fake.verbs())

    def test_unicode_copy_uses_native_names_when_cli_replaces_characters(self):
        def lossy_output(*arguments, **options):
            output = self.fake(*arguments, **options)
            if arguments[0] == "/list":
                return output.encode("cp1252", errors="replace").decode("cp1252")
            return output

        name = "PPM 验收 (中文) performance"
        with patch.object(system, "powercfg", side_effect=lossy_output):
            created = plans.copy_plan(support.PLAN_A, name)
            listed = {item["id"]: item for item in power_plans.list_plans()}
        self.assertEqual(name, created["name"])
        self.assertEqual(name, listed[created["id"]]["name"])
        self.assertEqual("平衡 (默认)", listed[support.PLAN_A]["name"])
        self.assertEqual(1, self.fake.verbs().count("/duplicatescheme"))
        self.assertEqual(1, self.fake.verbs().count("/changename"))

    def test_native_name_read_failure_does_not_fall_back_to_cli(self):
        for failed_id in (support.PLAN_A, support.PLAN_B):
            with self.subTest(failed_id=failed_id):
                def read_name(plan_id):
                    if plan_id == failed_id:
                        raise OSError("native name unavailable")
                    return self.fake.native_plan_name(plan_id)

                with patch.object(power_plans, "_read_plan_name", side_effect=read_name):
                    with self.assertRaisesRegex(power_plans.PlanListError,
                                                failed_id + ".*native name unavailable") as caught:
                        power_plans.list_plans()
                    surviving, = caught.exception.plans
                    self.assertNotEqual(failed_id, surviving["id"])
                    self.assertEqual(self.fake.native_plan_name(surviving["id"]), surviving["name"])
                    self.assertFalse(surviving["active"])
        self.assertEqual([], self.fake.writes())

    def test_duplicate_guids_and_unverified_active_plan_block_cached_target(self):
        original = self.fake("/list").splitlines()
        normal = "\r\n".join(original)
        variants = (
            (normal + "\r\n" + original[0], support.PLAN_B, "重复项"),
            (normal.replace(" *", ""), support.PLAN_B, "无法唯一确认"),
            (normal + " *", support.PLAN_B, "无法唯一确认"),
            (normal.replace(" *", "") + " *", support.PLAN_B, "不一致"),
            (original[1] + " *", support.PLAN_B, "不一致"),
        )
        cached_target = power_plans.list_plans()[1]["id"]
        def command(*args, **kwargs):
            return listing if args[0] == "/list" else self.fake(*args, **kwargs)

        for listing, readable, message in variants:
            with self.subTest(message=message, listing=listing), patch.object(system, "powercfg", command):
                with self.assertRaisesRegex(power_plans.PlanListError, message) as caught:
                    power_plans.activate(cached_target)
                self.assertIn(readable, [plan["id"] for plan in caught.exception.plans])
                self.assertFalse(any(plan["active"] for plan in caught.exception.plans))
                if "重复" in message:
                    self.assertNotIn(support.PLAN_A, [plan["id"] for plan in caught.exception.plans])
        self.assertEqual([], self.fake.writes())

    def test_copy_failure_reports_generated_guid_and_keeps_state(self):
        self.fake.fail_duplicate = True
        with self.assertRaisesRegex(RuntimeError, "新 GUID"):
            plans.copy_plan(support.PLAN_A, "副本")
        self.assertEqual(2, len(self.fake.plans))
        self.assertEqual(support.PLAN_A, self.fake.active)

    def test_invalid_guid_rejected_before_native_operation(self):
        for value in (support.PLAN_B + " & calc", "00000000-0000-0000-0000-000000000000", ""):
            with self.assertRaises(ValueError):
                plans.get_managed_plan(value)
        self.assertEqual([], self.fake.writes())

    def test_blank_name_rejected_before_mutation(self):
        for name in (" ", "", "x" * 129, "bad\nname"):
            with self.assertRaises(ValueError):
                plans.copy_plan(support.PLAN_A, name)
        self.assertEqual([], self.fake.writes())

    def test_rename_backs_up_and_verifies(self):
        updated, backup = plans.rename_plan(
            support.PLAN_B, "新名称 & (副本)", "测试计划",
            backup_root=self.root / "Backups",
        )
        self.assertEqual("新名称 & (副本)", updated["name"])
        self.assertTrue(Path(backup).is_file())

    def test_rename_backup_failure_and_stale_name_block_write(self):
        with self.assertRaises(ValueError):
            plans.rename_plan(support.PLAN_B, "new", "stale")
        self.assertNotIn("/changename", self.fake.verbs())
        self.fake.fail_export = True
        with self.assertRaises(RuntimeError):
            plans.rename_plan(support.PLAN_B, "new", "测试计划",
                              backup_root=self.root / "Backups")
        self.assertNotIn("/changename", self.fake.verbs())

    def test_rename_conflict_during_backup_blocks_write(self):
        self.fake.rename_after_export = True
        with self.assertRaises(ValueError):
            plans.rename_plan(support.PLAN_B, "new", "测试计划",
                              backup_root=self.root / "Backups")
        self.assertNotIn("/changename", self.fake.verbs())

    def test_rename_silent_failure_is_rejected(self):
        self.fake.silent_rename = True
        with self.assertRaisesRegex(RuntimeError, "未得到完整确认"):
            plans.rename_plan(support.PLAN_B, "new", "测试计划",
                              backup_root=self.root / "Backups")

    def test_active_or_last_plan_cannot_be_deleted(self):
        with self.assertRaisesRegex(ValueError, "当前活动计划"):
            plans.delete_plan(support.PLAN_A, "平衡 (默认)",
                              backup_root=self.root / "Backups")
        self.fake.plans.pop(support.PLAN_B)
        with self.assertRaisesRegex(ValueError, "最后一个"):
            plans.delete_plan(support.PLAN_A, "平衡 (默认)",
                              backup_root=self.root / "Backups")
        self.assertEqual([], self.fake.writes())

    def test_delete_backup_failure_and_activity_change_block_delete(self):
        self.fake.fail_export = True
        with self.assertRaises(RuntimeError):
            plans.delete_plan(support.PLAN_B, "测试计划",
                              backup_root=self.root / "Backups")
        self.assertNotIn("/delete", self.fake.verbs())

        self.fake.fail_export = False
        self.fake.activate_after_export = True
        with self.assertRaisesRegex(RuntimeError, "已取消删除"):
            plans.delete_plan(support.PLAN_B, "测试计划",
                              backup_root=self.root / "Backups")
        self.assertNotIn("/delete", self.fake.verbs())

    def test_delete_verifies_removal_and_keeps_backup(self):
        backup = plans.delete_plan(
            support.PLAN_B, "测试计划", backup_root=self.root / "Backups"
        )
        self.assertNotIn(support.PLAN_B, self.fake.plans)
        self.assertTrue(Path(backup).is_file())
        self.assertIn("/delete", self.fake.verbs())

    def test_export_and_import_preserve_values_without_activation(self):
        path = self.root / "backup with spaces.pow"
        exported = plans.export_plan(support.PLAN_B, str(path))
        self.assertEqual(str(path), exported)
        imported = plans.import_plan(str(path))
        self.assertNotIn(imported["id"], (support.PLAN_A, support.PLAN_B))
        self.assertEqual(60, self.fake.plans[imported["id"]]["ac"])
        self.assertEqual(support.PLAN_A, self.fake.active)

    def test_export_requires_overwrite_and_preserves_old_file(self):
        path = self.root / "existing.pow"
        path.write_text("preserve original contents", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "覆盖确认"):
            plans.export_plan(support.PLAN_B, str(path))
        self.assertEqual("preserve original contents", path.read_text(encoding="utf-8"))

        plans.export_plan(support.PLAN_B, str(path), overwrite=True)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("测试计划", saved["name"])
        self.assertEqual([], list(self.root.glob("*.tmp")))

    def test_empty_export_and_bad_paths_are_rejected(self):
        self.fake.empty_export = True
        with self.assertRaisesRegex(ValueError, "没有找到"):
            plans.export_plan(support.PLAN_B, str(self.root / "empty.pow"))
        with self.assertRaises(ValueError):
            plans.export_plan(support.PLAN_B, str(self.root / "missing" / "x.pow"))
        with self.assertRaises(ValueError):
            plans.export_plan(support.PLAN_B, str(self.root / "x.txt"))
        with self.assertRaises(ValueError):
            plans.export_plan(support.PLAN_B, str(self.root / "x.pow:stream"))

    def test_import_missing_truncated_and_failed_files_block_write(self):
        with self.assertRaises(ValueError):
            plans.import_plan(str(self.root / "missing.pow"))
        tiny = self.root / "tiny.pow"
        tiny.write_text("bad", encoding="utf-8")
        with self.assertRaises(ValueError):
            plans.import_plan(str(tiny))
        self.assertNotIn("/import", self.fake.verbs())

        good = self.root / "good.pow"
        good.write_text(json.dumps({"name": "ok", "ac": 1, "dc": 2}), encoding="utf-8")
        self.fake.fail_import = True
        with self.assertRaisesRegex(RuntimeError, "新 GUID"):
            plans.import_plan(str(good))
        self.assertEqual(2, len(self.fake.plans))


if __name__ == "__main__":
    unittest.main()
