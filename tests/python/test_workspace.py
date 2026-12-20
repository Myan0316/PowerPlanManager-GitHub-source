"""Dual mode, read-only previews and one-rule lifecycle. No real plan changes."""

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import support
from core import app_settings, appearance, elevation, hardware, home_presets, power_plans, presets, processes, system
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

    def test_picker_failure_still_allows_manual_configuration(self):
        with patch.object(processes, "desktop_apps", side_effect=OSError("private title")):
            state = self.api.behavior()
        self.assertEqual([], state["apps"])
        self.assertIn("手动", state["appsError"])
        self.assertNotIn("private", str(state))
        self.assertEqual(app_settings.defaults(), state["settings"])

    def test_focus_probe_does_not_block_refresh_or_a_tray_panel(self):
        def read():
            self.assertEqual("ready", self.api.plan_overview()["status"])
            with patch("desktop.api.execute", return_value={"value": []}):
                self.assertEqual([], self.api.operation("presets", {})["value"])
            return A

        with patch.object(power_plans, "get_active_plan_id", side_effect=read) as probe:
            self.assertEqual(A, self.api.active_plan())
            with self.api._exclusive():
                self.assertIsNone(self.api.active_plan())
            self.api._mark_unknown({"kind": "active"})
            self.assertIsNone(self.api.active_plan())
            self.assertTrue(self.api.home_status()["unknown"])
            probe.assert_called_once()

    def test_failed_scan_is_not_an_exit_or_a_success(self):
        self.begin()
        self.running.clear()
        self.switch.tick()
        self.now = 100
        with patch.object(self.switch, "_list_processes", side_effect=OSError("private path")):
            for _ in range(3):
                self.switch.tick()
        self.assertEqual([B], self.writes)
        home = self.api.home_status()
        self.assertTrue(home["status"]["engaged"])
        self.assertIn("无法读取进程", home["summary"])
        self.assertNotIn("private", str(home))
        self.assertEqual(1, sum(e["type"] == "unavailable" for e in home["history"]))
        self.running.add("game.exe")
        self.switch.tick()
        self.assertFalse(self.switch.status()["cooling"])
        self.assertNotIn("无法", self.api.home_status()["summary"])
        self.assertEqual([B], self.writes)

    def test_failed_active_read_blocks_expired_cooldown_and_tracks_reentry(self):
        self.begin()
        self.running.clear()
        self.switch.tick()
        self.now = 12
        with patch.object(self.switch, "_get_active", side_effect=OSError("private path")):
            self.switch.tick()
            self.assertIn("无法读取当前计划", self.api.home_status()["summary"])
            self.running.add("game.exe")
            self.switch.tick()
        self.assertFalse(self.switch.status()["cooling"])
        self.running.clear()
        self.switch.tick()
        self.assertEqual([B], self.writes)
        self.assertIn("等待", self.api.home_status()["summary"])
        self.now += 9
        self.switch.tick()
        self.assertEqual([B, A], self.writes)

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

    def test_failed_keep_save_does_not_release_the_old_round(self):
        old = self.begin()
        with patch.object(app_settings, "save_settings", side_effect=OSError("read-only")):
            with self.assertRaises(OSError):
                self.api.save_behavior(app_settings.defaults(), "keep", old)
        self.assertFalse(self.switch.status()["overridden"])
        self.running.clear()
        self.switch.tick()
        self.now += 9
        self.switch.tick()
        self.assertEqual([B, A], self.writes)

    def test_failed_save_after_requested_restore_does_not_reengage(self):
        old = self.begin()
        with patch.object(app_settings, "save_settings", side_effect=OSError("read-only")):
            with self.assertRaisesRegex(RuntimeError, "已按规则恢复"):
                self.api.save_behavior(app_settings.defaults(), "restore", old)
        self.assertTrue(self.switch.status()["skipped"])
        self.assertTrue(self.api._settings["AutoSwitch"]["Enabled"])
        self.switch.tick()
        self.assertEqual([B, A], self.writes)

    def test_external_unknown_needs_explicit_refresh_then_manual_resume(self):
        self.begin()
        self.api._mark_unknown({"kind": "active"})
        self.assertTrue(self.switch.status()["paused"])
        with patch.object(power_plans, "get_active_plan_id", return_value=A) as read:
            self.assertEqual("partial", self.api.plan_overview(False)["status"])
            read.assert_not_called()
            self.assertTrue(self.api._unknown_state)
            self.assertEqual("ready", self.api.plan_overview()["status"])
        self.assertFalse(self.api._unknown_state)
        self.assertTrue(self.switch.status()["paused"])
        self.api.switch_control("resume")
        self.assertFalse(self.switch.status()["paused"])

    def test_expired_target_cannot_be_enabled_or_guessed_by_name(self):
        self.begin()
        self.inventory.pop()
        self.inventory[0]["name"] = "工作"
        new = dict(self.api._settings["AutoSwitch"], Restore="plan", RestorePlan=C)
        with self.assertRaisesRegex(ValueError, "不存在"):
            self.api.save_behavior({"AutoSwitch": new}, "restore", self.switch.status()["round"])
        self.assertEqual(self.writes, [B])
        self.assertEqual(self.api._settings["AutoSwitch"]["Restore"], "previous")
        self.assertFalse(app_settings.settings_file().exists())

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


class ScenarioIntegrationTests(unittest.TestCase):
    """Real bridge, preset processing, backup and guards over an in-memory Windows boundary."""

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": directory}))
        self.windows = support.MockPowerCfg()
        self.enterContext(patch.object(system, "powercfg", self.windows))
        self.enterContext(patch.object(power_plans, "_read_plan_name",
                                       side_effect=self.windows.native_plan_name))
        self.enterContext(patch.object(power_plans, "read_timeouts", return_value={}))
        self.enterContext(patch.object(elevation, "is_process_elevated", return_value=False))
        self.enterContext(patch.object(hardware, "Monitor"))
        self.api = PlanApi()

    def create(self):
        data = self.api.preview_scenario("overnight")
        self.assertFalse(self.windows.writes())
        self.assertEqual(data["default"], "new")
        return self.api.apply_scenario("overnight", data["token"], "new")

    def test_initial_copy_restore_relaunch_reuse_and_custom(self):
        base = self.windows.plans[A].copy()
        result = self.create()
        new = result["PlanId"]
        self.assertTrue(result["Complete"] and result["Activated"])
        self.assertEqual(new, self.windows.active)
        self.assertEqual(self.windows.plans[new]["ac"], 300)
        self.assertEqual(self.windows.plans[new]["dc"], base["dc"])
        self.assertEqual(base, self.windows.plans[A])
        self.assertNotIn("/setdcvalueindex", self.windows.verbs())
        self.api.restore_previous(new, A)
        self.assertEqual(self.windows.active, A)
        self.assertEqual(3, len(self.windows.plans))

        self.api = PlanApi()
        self.windows.plans[new]["name"] = "重命名后仍应复用"
        data = self.api.preview_scenario("overnight")
        self.assertEqual(new, data["default"])
        self.assertFalse(data["create"])
        self.assertTrue(self.api.apply_scenario("overnight", data["token"], new)["Reused"])
        self.assertEqual(3, len(self.windows.plans))
        self.assertEqual(1, self.windows.verbs().count("/duplicatescheme"))
        entry = self.api.operation("snapshot", {"id": new, "hidden": True})["value"]["Settings"][0]
        result = self.api.operation("save", {"id": new, "setting": entry, "ac": 450, "dc": 30})
        self.assertTrue(os.path.isfile(result["backup"]))
        self.assertEqual("ready", self.api.plan_overview()["status"])
        self.assertTrue(self.api.home_status()["copies"][new]["custom"])
        data = self.api.preview_scenario("overnight")
        self.assertEqual("", data["default"])
        self.assertEqual(data["options"][0]["kind"], "custom")
        self.assertTrue(data["create"])
        self.assertEqual(450, self.windows.plans[new]["ac"])
        self.assertEqual(base, self.windows.plans[A])

    def test_professional_creation_respects_previewed_active_and_can_restore(self):
        data = self.api.preview_scenario("overnight")
        options = dict(id=data["base"], name="夜间下载自用", items=data["targets"],
                       activate=True, preset="overnight", expectedActive=A)
        self.windows.active = B
        with self.assertRaisesRegex(ValueError, "已改变"):
            self.api.operation("createPreset", options)
        self.assertEqual([], self.windows.writes())
        self.windows.active = A
        result = self.api.operation("createPreset", options)["value"]
        self.assertTrue(result["Activated"])
        self.assertEqual({"to": A, "from": result["PlanId"]}, self.api.home_status()["previous"])
        self.api.restore_previous(result["PlanId"], A)
        self.assertEqual(A, self.windows.active)

    def test_edited_earlier_copy_is_never_adopted_even_after_rename(self):
        result = self.create()
        new = result["PlanId"]
        self.api.restore_previous(new, A)
        data = self.api.preview_scenario("overnight")
        self.windows.plans[new]["dc"] = 600
        with self.assertRaises(ValueError):
            self.api.apply_scenario("overnight", data["token"], new)
        self.assertEqual(self.windows.active, A)
        self.assertEqual(1, self.windows.verbs().count("/duplicatescheme"))
        self.api.plan_overview()
        self.assertTrue(self.api.home_status()["copies"][new]["custom"])

    def test_disputed_restore_never_touches_an_external_plan(self):
        new = self.create()["PlanId"]
        self.windows.active = B
        writes = len(self.windows.writes())
        with self.assertRaisesRegex(ValueError, "已改变"):
            self.api.restore_previous(new, A)
        self.assertEqual(writes, len(self.windows.writes()))
        self.assertEqual(self.windows.active, B)
        self.api.plan_overview()
        self.assertIsNone(self.api.home_status()["previous"])

    def test_partial_copy_preserves_active_plan_and_guards_all_writers(self):
        self.windows.silent_ac = True
        result = self.create()
        self.assertFalse(result["Activated"])
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual(A, self.windows.active)
        self.assertNotIn("/setactive", self.windows.verbs())
        self.assertIsNone(self.api.home_status()["previous"])
        self.assertEqual(self.api.home_status()["copies"], {})
        with self.assertRaises(RuntimeError):
            self.api.activate(B)
        self.assertEqual("ready", self.api.plan_overview()["status"])
        preview = self.api.preview_scenario("overnight")
        self.assertEqual("sameName", preview["options"][0]["kind"])
        self.assertFalse(preview["default"])

    def test_battery_capability_guard_survives_stale_client(self):
        with patch.object(hardware, "battery_present", return_value=True):
            preview = self.api.preview_scenario("battery")
        with patch.object(hardware, "battery_present", return_value=False):
            fresh = self.api.preview_scenario("battery")
            self.assertIn("未检测到电池", fresh["unavailable"])
            for token in (preview["token"], fresh["token"]):
                with self.assertRaises(ValueError):
                    self.api.apply_scenario("battery", token, "new")
        self.assertEqual(self.windows.writes(), [])
