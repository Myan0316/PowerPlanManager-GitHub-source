"""Dual mode, read-only previews and one-rule lifecycle. No real plan changes."""

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import support
from core import app_settings, appearance, hardware, home_presets, power_plans, presets, processes
from desktop.api import PlanApi
from desktop.autoswitch import AutoSwitchUnconfirmed
from desktop.placement import bounds, ZONES

A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


class PlacementTests(unittest.TestCase):
    def test_grid_negative_coordinates_and_odd_pixels(self):
        area = (-2579, -90, 2561, 1441)
        for dpi in (96, 120, 144, 192):
            grid = {key: bounds(area, dpi, "Standard", zone=key) for key in ZONES}
            for x, y, w, h in grid.values():
                self.assertTrue(-2579 <= x < x + w <= -18)
                self.assertTrue(-90 <= y < y + h <= 1351)
            self.assertEqual(2561, grid["left"][2] + grid["right"][2])
            self.assertEqual(grid["right"][0], grid["left"][0] + grid["left"][2])
            self.assertEqual(2561, sum(grid[k + "Third"][2] for k in ("left", "middle", "right")))
            self.assertEqual(grid["rightWide"][0], grid["middleThird"][0])
            self.assertEqual(1441, grid["topRight"][3] + grid["bottomRight"][3])

    def test_clamp_monitor_removal_and_small_zones(self):
        self.assertEqual((0, 41, 1300, 680),
                         bounds((0, 41, 1300, 680), 144, "Large", [-1500, -400]))
        self.assertEqual((0, 41, 800, 560),
                         bounds((0, 41, 1300, 680), 96, "Compact", [-1500, -400]))
        for invalid in ("topLeft", "rightThird", "untrusted", []):
            with self.assertRaises(ValueError):
                bounds((0, 41, 1300, 680), 192, "Large", zone=invalid)

    def test_preference_merge_and_validation(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"LOCALAPPDATA": d}):
            appearance.save_appearance("Light", "Ocean", size="Compact", position=[-200, 52])
            appearance.save_appearance("Dark", "System", workspace="pro")
            appearance.save_appearance("System", "Forest", size="Large")
            saved = appearance.read_appearance()
            self.assertEqual(saved, dict(Mode="System", Accent="Forest", Workspace="pro",
                                        Position=[-200, 52], WindowSize="Large"))
            for params in ({"position": [1, False]}, {"workspace": "root"}):
                with self.assertRaises(ValueError):
                    appearance.save_appearance("Dark", "System", **params)
            self.assertEqual(appearance.read_appearance(), saved)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": directory}))
        self.enterContext(patch.object(hardware, "Monitor"))
        self.api = PlanApi()
        self.switch = self.api._switcher
        self.running = {"GAME.EXE", "studio.exe"}
        self.switch._list_processes = lambda: self.running
        self.writes = []
        self.current = A
        self.now = 0
        self.switch._clock = lambda: self.now
        self.switch._get_active = lambda: self.current
        self.switch._set_active = self.write
        self.inventory = [{"name": "日常", "active": True, "id": A},
                          {"name": "游戏", "active": False, "id": B},
                          {"name": "工作", "active": False, "id": C}]
        self.enterContext(patch.object(power_plans, "list_plans", return_value=self.inventory))

    def write(self, key):
        self.writes.append(key)
        self.current = key

    def begin(self, **kwargs):
        rule = app_settings.validate_autoswitch(dict(
            Enabled=True, Processes=["game.exe", "studio.exe"], TargetPlan=B, **kwargs))
        self.api._settings["AutoSwitch"] = rule
        self.switch.configure(rule)
        self.switch.tick()
        return self.switch.status()["round"]

    def test_trial_match_has_no_side_effects(self):
        with patch.object(processes, "process_names", return_value=self.running):
            self.assertEqual(["game.exe"], self.api.check_processes(["Game.exe", "game.exe", "z.exe"]))
            for invalid in ([], ["../game.exe"], [4]):
                with self.assertRaises(ValueError):
                    self.api.check_processes(invalid)
        self.assertFalse(self.switch.status()["enabled"])
        self.assertFalse(app_settings.settings_file().exists())
        self.assertEqual(self.writes, [])

    def test_runtime_status_match_cooldown_and_preferences(self):
        self.begin()
        self.assertIn("2 个应用", self.api.home_status()["summary"])
        self.running.remove("studio.exe")
        self.switch.tick()
        self.assertEqual(self.switch.status()["count"], 1)
        self.running.clear()
        self.switch.tick()
        self.now = 5
        self.api.set_workspace("pro")
        self.api.set_workspace("normal")
        self.api.save_behavior(dict(self.api._settings, CloseAction="tray"))
        self.assertEqual(3, self.switch.status()["cooldownRemaining"])
        self.assertIn("等待", self.api.home_status()["summary"])
        self.now = 9
        self.switch.tick()
        self.assertEqual([B, A], self.writes)

    def test_restore_now_latches_override_through_reentry(self):
        round_id = self.begin(Restore="plan", RestorePlan=C)
        self.api.switch_control("restore", None, round_id)
        with self.assertRaises(ValueError):
            self.api.switch_control("restore", None, round_id)
        self.switch.tick()
        self.running.clear()
        self.switch.tick()
        self.running.add("game.exe")
        self.now += 3
        self.switch.tick()
        self.assertIn("跳过", self.api.home_status()["summary"])
        self.running.clear()
        self.switch.tick()
        self.now += 9
        self.switch.tick()
        self.assertFalse(self.switch.status()["engaged"])
        self.running.add("game.exe")
        self.switch.tick()
        self.assertEqual([B, C, B], self.writes)
        with self.assertRaises(ValueError):
            self.api.switch_control("restore", None, round_id)

    def test_fixed_fallback_even_when_already_target(self):
        self.current = B
        round_id = self.begin(Restore="plan", RestorePlan=C)
        self.assertIn("已在目标", self.api.home_status()["summary"])
        self.api.switch_control("restore", None, round_id)
        self.assertEqual([C], self.writes)

    def test_cancel_keep_restore_and_external_intervention(self):
        round_id = self.begin()
        self.assertFalse(self.api._begin_close(lambda unknown: None))
        self.assertTrue(self.switch.status()["engaged"])
        with self.assertRaises(ValueError):
            self.api.save_behavior(app_settings.defaults())
        self.assertTrue(self.api._settings["AutoSwitch"]["Enabled"])
        self.current = C
        self.api.save_behavior(app_settings.defaults(), "restore", round_id)
        self.assertEqual(self.writes, [B])
        self.assertFalse(self.switch.status()["enabled"])
        self.assertEqual(C, self.current)

    def test_exit_restore_and_shutdown_once(self):
        self.begin()
        self.assertTrue(self.api._begin_close(lambda unknown: "restore"))
        self.switch.tick()
        self.assertEqual(self.writes, [B, A])

    def test_unknown_keeps_guard_and_allows_explicit_keep_exit(self):
        round_id = self.begin()
        self.switch._set_active = Mock(side_effect=AutoSwitchUnconfirmed("结果未确认"))
        with self.assertRaises(AutoSwitchUnconfirmed):
            self.api.switch_control("restore", None, round_id)
        self.assertTrue(self.api.home_status()["unknown"])
        with self.assertRaises(RuntimeError):
            self.api.apply_scenario("quiet", "bad", "new")
        with self.assertRaises(RuntimeError):
            self.api.switch_control("resume")
        self.assertTrue(self.api._begin_close(lambda unknown: "keep" if unknown else None))
        self.switch._set_active.assert_called_once()

    def test_manual_pause_resume_and_failed_save(self):
        round_id = self.begin()
        with self.assertRaises(ValueError):
            self.api.switch_control("pause")
        self.api.switch_control("pause", "keep", round_id)
        self.switch._list_processes = Mock(return_value=self.running)
        self.switch.tick()
        self.switch._list_processes.assert_not_called()
        self.api.switch_control("resume")
        self.switch.tick()
        self.assertEqual(self.writes, [B])
        with patch.object(app_settings, "save_settings", side_effect=OSError("写入失败")):
            with self.assertRaises(OSError):
                self.api.save_behavior(app_settings.defaults())
        self.assertTrue(self.api._settings["AutoSwitch"]["Enabled"])
        self.assertTrue(self.switch.status()["enabled"])

    def test_history_is_bounded_and_cleared(self):
        for n in range(25):
            self.api._notify({"type": "cooldown", "message": str(n), "ignored": "private"})
        events = self.api.home_status()["history"]
        self.assertEqual(20, len(events))
        self.assertEqual("24", events[0]["message"])
        self.assertNotIn("ignored", events[0])
        self.api.clear_history()
        self.assertEqual([], self.api.home_status()["history"])

    def scenario(self):
        item = dict(Name="上限", GroupId=A, SettingId=B, Status="ok", Selected=True,
                    Ac={"Note": "", "Target": 99}, Dc={"Note": "保持基底", "Target": 20})
        self.recipe = {"Items": [item, dict(Name="无线网", Status="missing", Note="本机无此项")],
                       "Name": "原始名称", "BaseName": "日常"}
        self.enterContext(patch.object(presets, "preview", return_value=self.recipe))
        self.stamp = self.enterContext(patch.object(home_presets, "fingerprint", return_value="before"))
        self.create = self.enterContext(patch.object(presets, "create", return_value={
            "PlanId": B, "Name": "清凉静音", "Complete": True, "Activated": True,
            "Unconfirmed": False}))
        self.activate = self.enterContext(patch.object(power_plans, "activate", return_value=self.inventory))
        return self.api.preview_scenario("quiet")

    def test_confirm_only_copy_reuse_custom_and_recovery(self):
        preview = self.scenario()
        self.create.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual("new", preview["default"])
        self.assertNotIn("Dc", preview["targets"][0])
        self.assertEqual(len(preview["skipped"]), 1)
        self.api.apply_scenario("quiet", preview["token"], "new")
        self.create.assert_called_once_with(A, "清凉静音", preview["targets"], True, expected_active=A)
        self.assertEqual({"from": B, "to": A}, self.api.home_status()["previous"])
        with self.assertRaises(ValueError):
            self.api.restore_previous(B, C)
        self.api.restore_previous(B, A)
        self.activate.assert_called_once_with(A, expected_active=B)
        preview = self.api.preview_scenario("quiet")
        self.assertEqual(preview["default"], B)
        self.assertFalse(preview["create"])
        self.api.apply_scenario("quiet", preview["token"], B)
        self.create.assert_called_once()
        self.activate.assert_called_with(B, expected_active=A)
        self.stamp.return_value = "changed"
        with self.assertRaises(ValueError):
            self.api.apply_scenario("quiet", preview["token"], B)
        revised = self.api.preview_scenario("quiet")
        self.assertEqual("custom", revised["options"][0]["kind"])
        self.assertTrue(revised["create"])
        self.assertFalse(revised["default"])

    def test_name_conflict_not_adopted_and_partial_never_recorded(self):
        self.inventory[1]["name"] = "清凉静音"
        preview = self.scenario()
        self.assertEqual("sameName", preview["options"][0]["kind"])
        self.assertEqual("清凉静音 (2)", preview["newName"])
        self.assertFalse(preview["default"])
        self.create.return_value.update(Complete=False, Activated=False, Unconfirmed=True,
                                        RecoverySettings=[])
        self.api.apply_scenario("quiet", preview["token"], "new")
        self.assertTrue(self.api._unknown_state)
        self.assertIsNone(self.api._previous)
        self.assertEqual(home_presets.labels([B]), {})
        self.activate.assert_not_called()

    def test_unsupported_and_stale_preview_do_not_write(self):
        preview = self.scenario()
        self.recipe["Items"].pop(0)
        with self.assertRaises(ValueError):
            self.api.apply_scenario("quiet", preview["token"], "new")
        new = self.api.preview_scenario("quiet")
        self.assertFalse(new["create"])
        with self.assertRaises(ValueError):
            self.api.apply_scenario("quiet", new["token"], "new")
        self.create.assert_not_called()
        self.activate.assert_not_called()
