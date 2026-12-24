"""Visibility readback failures retain the API's affected-target protection."""

import copy
from contextlib import nullcontext
from pathlib import Path
import unittest
from unittest.mock import patch

import support
from core.common import app_settings
from core.platform import elevation
from core.monitoring import hardware
from core.power import power_plans, visibility
from desktop.app import api as api_module


class VisibilityReadbackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(hardware, "Monitor"))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.enterContext(patch.object(visibility, "visibility_lock", nullcontext))
        self.enterContext(patch.object(visibility, "get_machine_id", return_value="test-machine"))
        self.enterContext(patch.object(visibility, "visibility_backups_directory",
                                      return_value=Path("mock-backups")))
        self.record = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                       "Phase": "Applied", "Before": 7, "After": 6}
        self.read_record = self.enterContext(patch.object(
            visibility, "read_visibility_record", return_value=self.record))
        self.write_record = self.enterContext(patch.object(visibility, "write_visibility_record"))
        opened = self.enterContext(patch.object(visibility.privileged, "open_session"))
        self.session = opened.return_value.__enter__.return_value
        self.plans = [{"id": support.PLAN_A, "name": "A", "active": True}]
        self.enterContext(patch.object(power_plans, "list_plans", return_value=self.plans))
        self.enterContext(patch.object(power_plans, "get_active_plan_id", return_value=support.PLAN_A))
        self.api = api_module.PlanApi()

    def state(self, value):
        return {"GroupId": support.GROUP, "SettingId": support.RANGE,
                "Exists": True, "Kind": "DWord", "Value": value, "Hidden": bool(value & 1)}

    def values(self, action):
        if action == "reveal":
            return {"snapshot": self.state(7), "name": "test setting"}
        return {"path": "mock-backups/saved.json"}

    def assert_blocked(self):
        self.assertTrue(self.api._unknown_state)
        with self.api._background_guard() as allowed:
            self.assertFalse(allowed)
        with patch.object(power_plans, "activate") as write:
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.activate(support.PLAN_A)
        write.assert_not_called()

    def test_final_read_exception_blocks_until_the_attribute_can_be_read(self):
        for action in ("reveal", "restoreVisibility"):
            for error_type in (RuntimeError, OSError):
                with self.subTest(action=action, error=error_type):
                    self.api = api_module.PlanApi()
                    self.session.reset_mock()
                    before = [self.state(7), self.state(7)] if action == "reveal" else [self.state(6)]
                    with patch.object(visibility, "get_attribute_state",
                                      side_effect=before + [error_type("final read interrupted")]):
                        with self.assertRaises(elevation.ElevationError) as raised:
                            self.api.operation(action, self.values(action))
                    self.assertEqual("unconfirmed", raised.exception.code)
                    self.assertTrue(raised.exception.unconfirmed)
                    self.assertIn("final read interrupted", str(raised.exception))
                    if action == "reveal":
                        self.assertIn("属性备份", str(raised.exception))
                    self.session.set_visibility.assert_called_once_with(
                        *(('clear', 7, 6) if action == "reveal" else ('restore', 6, 7)))
                    self.assert_blocked()
                    with patch.object(visibility, "get_attribute_state", side_effect=OSError("still unreadable")):
                        with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                            self.api.list_plans()
                    self.assert_blocked()
                    with patch.object(visibility, "get_attribute_state", return_value=self.state(10)) as read:
                        self.api.list_plans()
                    read.assert_called_once_with(support.GROUP, support.RANGE)
                    self.assertFalse(self.api._unknown_state)
                    self.assertEqual(1, self.session.set_visibility.call_count)

    def test_restore_keeps_normalized_written_target_after_record_replacement(self):
        self.record.update(GroupId=support.GROUP.upper(), SettingId=support.RANGE.upper())
        with patch.object(visibility, "get_attribute_state",
                          side_effect=[self.state(6), OSError("final read interrupted")]):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.operation("restoreVisibility", self.values("restoreVisibility"))
        self.read_record.assert_called_once()
        self.assertEqual({"kind": "visibility", "group": support.GROUP, "setting": support.RANGE},
                         self.api._pending_recovery)
        self.read_record.reset_mock()
        self.read_record.return_value = dict(self.record, SettingId=support.ENUM)
        with patch.object(visibility, "get_attribute_state", return_value={
                **self.state(6), "SettingId": support.ENUM}) as read:
            with self.assertRaisesRegex(RuntimeError, "继续暂停"):
                self.api.list_plans()
        read.assert_called_once_with(support.GROUP, support.RANGE)
        self.read_record.assert_not_called()
        self.assert_blocked()
        with patch.object(visibility, "get_attribute_state", return_value=self.state(7)) as read:
            self.api.list_plans()
        read.assert_called_once_with(support.GROUP, support.RANGE)
        self.assertFalse(self.api._unknown_state)

    def test_prewrite_read_exception_does_not_mark_unknown(self):
        for action in ("reveal", "restoreVisibility"):
            with self.subTest(action=action), patch.object(
                    visibility, "get_attribute_state", side_effect=OSError("prewrite read interrupted")):
                with self.assertRaisesRegex(OSError, "prewrite read interrupted"):
                    self.api.operation(action, self.values(action))
                self.session.set_visibility.assert_not_called()
                self.assertFalse(self.api._unknown_state)

    def test_phase_record_failure_after_verified_write_does_not_mark_unknown(self):
        for action in ("reveal", "restoreVisibility"):
            with self.subTest(action=action):
                self.api = api_module.PlanApi()
                self.session.reset_mock()
                self.write_record.side_effect = ([None, OSError("phase save failed")]
                                                 if action == "reveal" else OSError("phase save failed"))
                states = ([self.state(7), self.state(7), self.state(6)]
                          if action == "reveal" else [self.state(6), self.state(7)])
                with patch.object(visibility, "get_attribute_state", side_effect=states):
                    with self.assertRaisesRegex((RuntimeError, OSError), "phase save failed") as raised:
                        self.api.operation(action, self.values(action))
                self.assertFalse(getattr(raised.exception, "unconfirmed", False))
                self.assertFalse(self.api._unknown_state)
                self.session.set_visibility.assert_called_once()
