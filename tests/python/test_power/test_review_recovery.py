"""Unknown writes stay blocked until their own target can be read again."""

import copy
from contextlib import nullcontext
import unittest
from unittest.mock import patch

import support
from core.common import app_settings
from core.platform import elevation
from core.monitoring import hardware
from core.power import power_plans, presets, settings, visibility
from desktop.app import api as api_module


class UnknownTargetRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(hardware, "Monitor"))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.api = api_module.PlanApi()
        self.plans = [{"id": support.PLAN_A, "name": "A", "active": True},
                      {"id": support.PLAN_B, "name": "B", "active": False}]
        self.enterContext(patch.object(power_plans, "list_plans", return_value=self.plans))
        self.enterContext(patch.object(power_plans, "get_active_plan_id", return_value=support.PLAN_A))
        self.setting = settings.parse_settings(support.query_output({"ac": 60, "dc": 30}))[0]

    def uncertain_save(self):
        values = {"id": support.PLAN_B, "setting": self.setting, "ac": 300, "dc": 120}
        with patch.object(api_module, "execute", side_effect=elevation.ElevationUnconfirmed("未知")):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.operation("save", values)

    def snapshot(self, row=None):
        return {"PlanId": support.PLAN_B, "SettingsError": "",
                "Settings": [dict(self.setting if row is None else row)]}

    def assert_blocked(self):
        self.assertTrue(self.api._unknown_state)
        with self.api._background_guard() as allowed:
            self.assertFalse(allowed)
        with patch.object(power_plans, "activate") as write:
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.activate(support.PLAN_A)
        write.assert_not_called()

    def test_plan_list_success_does_not_clear_unreadable_setting(self):
        self.uncertain_save()
        with patch.object(settings, "snapshot", return_value={
                "PlanId": support.PLAN_B, "Settings": [], "SettingsError": "读取失败"}):
            with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                self.api.list_plans()
        self.assert_blocked()

    def test_snapshot_exception_does_not_clear_guard(self):
        self.uncertain_save()
        with patch.object(settings, "snapshot", side_effect=OSError("query interrupted")):
            with self.assertRaisesRegex(RuntimeError, "query interrupted"):
                self.api.list_plans()
        self.assert_blocked()

    def test_unrelated_readonly_snapshot_cannot_clear_pending_target(self):
        self.uncertain_save()
        with patch.object(api_module, "execute", return_value={"value": self.snapshot()}):
            self.api.operation("snapshot", {"id": support.PLAN_A})
        self.assert_blocked()

    def test_missing_duplicate_or_incomplete_sides_remain_blocked(self):
        self.uncertain_save()
        invalid = [self.snapshot(dict(self.setting, SettingId=support.ENUM)),
                   self.snapshot(dict(self.setting, DcValue=None)),
                   self.snapshot(dict(self.setting, MetadataError="ambiguous metadata"))]
        duplicate = self.snapshot()
        duplicate["Settings"].append(dict(self.setting))
        invalid.append(duplicate)
        for data in invalid:
            with self.subTest(data=data), patch.object(settings, "snapshot", return_value=data):
                with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                    self.api.list_plans()
            self.assert_blocked()

    def test_current_values_can_be_reconciled_without_overwriting_external_change(self):
        self.uncertain_save()
        data = self.snapshot(dict(self.setting, AcValue=155, DcValue=30))
        with patch.object(settings, "snapshot", return_value=data) as read, \
                patch.object(api_module, "execute") as write:
            self.assertEqual(self.plans, self.api.list_plans())
        read.assert_called_once_with(support.PLAN_B, True)
        write.assert_not_called()
        self.assertFalse(self.api._unknown_state)
        with self.api._background_guard() as allowed:
            self.assertTrue(allowed)
        self.assertEqual(155, data["Settings"][0]["AcValue"])

    def test_confirmed_absent_target_is_known_state(self):
        self.uncertain_save()
        with patch.object(power_plans, "list_plans", return_value=[self.plans[0]]), \
                patch.object(settings, "snapshot") as read:
            self.api.list_plans()
        read.assert_not_called()
        self.assertFalse(self.api._unknown_state)

    def uncertain_visibility(self, action="reveal"):
        target = {"GroupId": support.GROUP, "SettingId": support.RANGE}
        values = {"snapshot": target} if action == "reveal" else {"path": "saved-record.json"}
        error = elevation.ElevationUnconfirmed("未知")
        if action == "restoreVisibility":
            error.recovery_target = {"kind": "visibility", "group": support.GROUP,
                                     "setting": support.RANGE}
        with patch.object(visibility, "read_visibility_record", return_value=target), \
                patch.object(api_module, "execute", side_effect=error):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.operation(action, values)

    def test_visibility_failure_cannot_be_cleared_by_plan_list(self):
        for action in ("reveal", "restoreVisibility"):
            with self.subTest(action=action):
                self.api = api_module.PlanApi()
                self.uncertain_visibility(action)
                with patch.object(visibility, "get_attribute_state", side_effect=OSError("registry denied")):
                    with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                        self.api.list_plans()
                self.assert_blocked()

    def test_restore_recovery_captures_ids_before_record_becomes_unreadable(self):
        self.uncertain_visibility("restoreVisibility")
        state = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                 "Exists": True, "Kind": "DWord", "Value": 6}
        with patch.object(visibility, "read_visibility_record", side_effect=OSError("removed")) as record, \
                patch.object(visibility, "get_attribute_state", return_value=state) as read:
            self.api.list_plans()
        record.assert_not_called()
        read.assert_called_once_with(support.GROUP, support.RANGE)
        self.assertFalse(self.api._unknown_state)

    def test_restore_recovery_uses_record_actually_used_for_the_write(self):
        target = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                  "Phase": "Applied", "Before": 7, "After": 6}
        replacement = dict(target, SettingId=support.ENUM)
        state = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                 "Exists": True, "Kind": "DWord", "Value": 6}
        with patch.object(visibility, "visibility_lock", nullcontext), \
                patch.object(visibility, "read_visibility_record", side_effect=[target, replacement]) as record, \
                patch.object(visibility, "get_attribute_state", return_value=state), \
                patch.object(visibility.privileged, "open_session") as session:
            session.return_value.__enter__.return_value.set_visibility.side_effect = \
                elevation.ElevationUnconfirmed("write/readback interrupted")
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.operation("restoreVisibility", {"path": "saved-record.json"})
        record.assert_called_once()
        self.assertEqual(support.RANGE, self.api._pending_recovery["setting"])
        with patch.object(visibility, "read_visibility_record", return_value=replacement) as reread, \
                patch.object(visibility, "get_attribute_state", side_effect=OSError("actual target unreadable")) as read:
            with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                self.api.list_plans()
        reread.assert_not_called()
        read.assert_called_once_with(support.GROUP, support.RANGE)
        self.assert_blocked()

    def test_wrong_attribute_target_or_type_does_not_clear_guard(self):
        self.uncertain_visibility()
        valid = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                 "Exists": True, "Kind": "DWord", "Value": 6}
        for state in (dict(valid, SettingId=support.ENUM), dict(valid, Kind="String"),
                      dict(valid, Value=None), dict(valid, Value=True)):
            with self.subTest(state=state), patch.object(visibility, "get_attribute_state", return_value=state):
                with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                    self.api.list_plans()
            self.assert_blocked()

    def test_preset_recovery_uses_created_guid_and_all_requested_settings(self):
        result = {"Unconfirmed": True, "Activated": False, "PlanId": support.PLAN_B,
                  "RecoverySettings": [{"GroupId": support.GROUP, "SettingId": support.RANGE}]}
        with patch.object(api_module, "execute", return_value={"value": result}) as execute:
            with self.assertRaisesRegex(ValueError, "请先预览"):
                self.api.operation("createPreset", {"id": support.PLAN_A, "preset": "overnight"})
            execute.assert_not_called()
            self.api.operation("createPreset", {"id": support.PLAN_A, "preset": "overnight",
                                                "version": presets.CLASSIC, "token": "fixture-confirmed-preview"})
        self.assert_blocked()
        with patch.object(settings, "snapshot", return_value=self.snapshot()) as read:
            self.api.list_plans()
        read.assert_called_once_with(support.PLAN_B, True)
        self.assertFalse(self.api._unknown_state)

    def test_active_readback_must_agree_with_refreshed_list(self):
        self.api._notify({"type": "paused", "unconfirmed": True, "recovery": {"kind": "active"}})
        with patch.object(power_plans, "get_active_plan_id", return_value=support.PLAN_B):
            with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                self.api.list_plans()
        self.assert_blocked()
        self.api.list_plans()
        self.assertFalse(self.api._unknown_state)

    def test_missing_recovery_metadata_fails_closed(self):
        self.api._notify({"type": "paused", "unconfirmed": True})
        with self.assertRaisesRegex(RuntimeError, "核对目标"):
            self.api.list_plans()
        self.assert_blocked()


if __name__ == "__main__":
    unittest.main()
