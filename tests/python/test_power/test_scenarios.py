"""Scenario flows with simulated Windows writes and a deterministic clock."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
from core.common import app_settings
from core.monitoring import diagnostics
from core.platform import elevation
from core.monitoring import hardware
from core.power import power_plans, presets
from core.platform import system
from desktop.power import operations
from desktop.rules.autoswitch import AutoSwitcher


class PresetTests(unittest.TestCase):
    def setUp(self):
        self.windows = support.MockPowerCfg()
        self.enterContext(patch.object(system, "powercfg", self.windows))
        self.enterContext(patch.object(power_plans, "_read_plan_name", side_effect=self.windows.native_plan_name))
        self.enterContext(patch.object(power_plans, "read_timeouts", return_value={}))
        self.item = {"GroupId": support.GROUP, "SettingId": support.RANGE, "Ac": 300, "Dc": 120}

    def create(self):
        return operations.execute("createPreset", id=support.PLAN_A, name="夜间",
                                  items=[self.item], activate=True)["value"]

    def test_preview_and_clone(self):
        modes = operations.execute("presets")["value"]
        self.assertEqual(4, len(modes))
        preview = operations.execute("previewPreset", id=support.PLAN_A, preset="overnight")["value"]
        self.assertEqual(1, sum(row["Selected"] for row in preview["Items"]))
        self.assertTrue(any(row["Status"] == "missing" for row in preview["Items"]))
        result = self.create()
        self.assertTrue(result["Complete"])
        self.assertEqual(result["PlanId"], self.windows.active)
        self.assertEqual({"name": "夜间", "ac": 300, "dc": 120}, self.windows.plans[self.windows.active])
        self.assertEqual(60, self.windows.plans[support.PLAN_A]["ac"])

    def test_reject_bad_step_before_clone(self):
        self.item["Ac"] = 301
        with self.assertRaises(ValueError):
            self.create()
        self.assertFalse(self.windows.writes())

    def test_partial_failure_preserves_guid_and_does_not_activate(self):
        self.windows.silent_dc = True
        result = self.create()
        self.assertIn(result["PlanId"], self.windows.plans)
        self.assertFalse(result["Complete"])
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual("Dc", result["Failed"][0]["Side"])
        self.assertEqual(support.PLAN_A, self.windows.active)

    def test_cancel_before_duplicate(self):
        with patch("core.platform.privileged.WriteSession.duplicate", side_effect=elevation.ElevationCancelled("取消")):
            with self.assertRaisesRegex(elevation.ElevationError, "取消"):
                self.create()
        self.assertFalse(self.windows.writes())

    def test_alignment_and_missing_choice(self):
        self.assertEqual(9, presets.align_value({"Min": 1, "Max": 10, "Increment": 4}, 11)[0])
        self.assertIsNone(presets.align_value({"Choices": [{"Value": 0}]}, 1)[0])


class DiagnosticTests(unittest.TestCase):
    def test_modes_and_reasons(self):
        en = ("The following sleep states are available on this system:\n"
              "Standby (S0 Low Power Idle) Network Connected\nHibernate\n"
              "The following sleep states are not available on this system:\n"
              "Standby (S3)\nDisabled by firmware\nHybrid Sleep\n")
        zh = "此系统上有以下睡眠状态:\n待机(S0 低电量待机)\n休眠\n此系统上没有以下睡眠状态:\n待机 (S3)\n固件不支持\n混合睡眠"
        for raw in (en, zh):
            rows = diagnostics.sleep_states(raw)
            self.assertIn("现代待机 · 可用", rows[0])
            self.assertIn("不可用 ", rows[1])
            self.assertIn("混合睡眠 · 不可用", rows[3])

    def test_sources_and_timers(self):
        for text in ("Wake Source [0]\nFriendly Name: USB Mouse", "唤醒源 [0]\n描述: USB Mouse"):
            self.assertIn("USB Mouse", diagnostics.last_wake(text)[0])
        for text in ("Timer set by service\nReason: Update", "进程设置的计时器\n原因: Update"):
            self.assertEqual(1, len(diagnostics.timers(text)))
            self.assertIn("Update", diagnostics.timers(text)[0])

    def test_sleep_diagnostic_results_are_independent(self):
        outputs = {"/a": "unknown locale", "/requests": "DISPLAY:\nNone.\nSYSTEM:\nNone.",
                   "/lastwake": "Wake History Count - 0", "/waketimers": ""}
        with patch.object(system, "powercfg", side_effect=outputs.__getitem__) as run:
            report = operations.execute("diagnostics")["value"]
            self.assertEqual(run.call_count, 4)
            self.assertIn("未发现记录", report["requests"]["lines"][0])
            self.assertIn("未发现记录", report["lastwake"]["lines"][0])
            self.assertIn("系统未提供", report["waketimers"]["lines"][0])
            self.assertIn("未识别", report["a"]["lines"][0])
            self.assertEqual(report["a"]["raw"], "unknown locale")

    def test_initial_queries_cannot_prompt(self):
        self.assertTrue(system.classify_failure(1, "此命令需要管理员权限")[0])
        denied = system.PowerCfgError("拒绝访问", access_denied=True)
        with patch.object(system, "powercfg", side_effect=denied), patch("core.platform.privileged.open_session") as open_session:
            report = operations.execute("diagnostics")["value"]
            self.assertTrue(report["requests"]["admin"])
            with self.assertRaises(ValueError):
                operations.execute("adminReport", command="setactive")
            open_session.assert_not_called()


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.windows = support.MockPowerCfg()
        self.enterContext(patch.object(system, "powercfg", self.windows))
        self.enterContext(patch.object(power_plans, "_read_plan_name", side_effect=self.windows.native_plan_name))
        self.running = {"Game.exe"}
        self.events = []
        self.clock = 0
        self.switch = AutoSwitcher(list_processes=lambda: self.running, clock=lambda: self.clock,
                                   get_active=lambda: power_plans.get_active_plan_id(),
                                   notify=self.events.append)
        self.config = dict(Enabled=True, Processes=["game.exe"], TargetPlan=support.PLAN_B)
        self.switch.configure(self.config)

    def tick(self, second):
        self.clock = second
        self.switch.tick()

    def test_cooldown_restart_and_return(self):
        self.tick(0)
        self.assertEqual(support.PLAN_B, self.windows.active)
        self.running.clear()
        self.tick(4)
        self.running.add("game.exe")
        self.tick(8)
        self.running.clear()
        self.tick(12)
        self.tick(16)
        self.assertEqual(support.PLAN_B, self.windows.active)
        self.tick(20)
        self.assertEqual(support.PLAN_A, self.windows.active)
        self.assertEqual(2, len(self.windows.writes()))

    def test_manual_override(self):
        self.tick(0)
        self.windows.active = support.PLAN_A
        self.switch.note_manual_switch(support.PLAN_A)
        self.tick(4)
        self.running.clear()
        self.tick(8)
        self.tick(16)
        self.assertEqual(1, len(self.windows.writes()))
        self.assertFalse(self.switch.status()["engaged"])

    def test_denial_pauses_once_without_uac(self):
        denial = system.PowerCfgError("拒绝访问", access_denied=True)
        verified = power_plans.list_plans()
        with patch.object(power_plans, "list_plans", return_value=verified), \
                patch("core.platform.privileged.open_session") as session, patch.object(
                power_plans, "get_active_plan_id", return_value=support.PLAN_A), patch.object(
                system, "powercfg", side_effect=denial) as command:
            self.tick(0)
            self.tick(4)
            self.assertTrue(self.switch.status()["paused"])
            self.assertEqual(1, len(self.events))
            command.assert_called_once_with("/setactive", support.PLAN_B)
            session.assert_not_called()

    def test_live_supply_gate_restores_after_verified_cooldown_and_respects_override(self):
        self.switch.configure({**self.config, "Supply": "ac"})
        source = "battery"
        self.switch._read_supply = lambda: {"source": source, "battery_present": True}
        self.tick(0)
        self.assertEqual(self.windows.writes(), [])
        self.assertEqual(self.switch.status()["supplyState"], "not_met")

        source = "ac"
        self.tick(4)
        self.assertEqual(self.windows.active, support.PLAN_B)
        source = "battery"
        self.tick(8)
        self.assertEqual(self.switch.status()["cooldownCause"], "supply")
        source = None
        self.tick(12)
        self.assertFalse(self.switch.status()["cooling"])
        source = "battery"
        self.tick(16)
        self.tick(20)
        self.assertEqual(self.windows.active, support.PLAN_B)
        self.tick(24)
        self.assertEqual(self.windows.active, support.PLAN_A)

        source = "ac"
        self.tick(28)
        self.windows.active = support.PLAN_A
        self.switch.note_manual_switch(support.PLAN_A)
        source = "battery"
        self.tick(32)
        self.tick(44)
        source = "ac"
        self.tick(48)
        self.assertEqual(self.windows.active, support.PLAN_A)
        self.assertTrue(self.switch.status()["overridden"])
        self.assertEqual(len(self.windows.writes()), 3)

    def test_condition_is_rechecked_after_last_active_query_before_automatic_submission(self):
        self.switch.configure({**self.config, "Supply": "ac"})
        active = power_plans.get_active_plan_id
        inventory = power_plans.list_plans
        self.switch._get_active = active
        self.switch._read_supply = lambda: {"source": source, "battery_present": True}

        def verify_with_change(after_query):
            # Keep the inventory helper's own active query distinct; only
            # activate_unprivileged's final active query triggers the change.
            rows = inventory()
            def final_read():
                nonlocal source
                current = active()
                source = after_query
                return current
            return patch.multiple(power_plans, get_active_plan_id=final_read, list_plans=lambda: rows)

        for i, changed in enumerate(("battery", None)):
            with self.subTest(changed=changed):
                source = "ac"
                with verify_with_change(changed):
                    self.tick(i)
                self.assertEqual(self.windows.writes(), [])
                self.assertFalse(self.switch.status()["engaged"])
                self.assertFalse(self.switch.status()["paused"])
                self.assertIn("已变化", self.switch.status()["issue"])

        source = "ac"
        self.tick(4)
        self.assertEqual(self.windows.active, support.PLAN_B)
        source = "battery"
        self.tick(8)
        with verify_with_change("ac"):
            self.tick(16)
        self.assertEqual(self.windows.active, support.PLAN_B)
        self.assertEqual(len(self.windows.writes()), 1)
        self.assertFalse(self.switch.status()["cooling"])

        # A new matching process is also observed after the active query.
        self.running.clear()
        self.tick(20)
        rows = inventory()
        def reentry():
            current = active()
            self.running.add("game.exe")
            return current
        with patch.multiple(power_plans, get_active_plan_id=reentry, list_plans=lambda: rows):
            self.tick(28)
        self.assertEqual(len(self.windows.writes()), 1)
        self.assertFalse(self.switch.status()["cooling"])

    def test_supply_rule_storage_is_inert_to_old_readers(self):
        cfg = {**self.config, "Supply": "ac"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            self.assertTrue(app_settings.save_settings({"AutoSwitch": cfg}, path)["AutoSwitch"]["Enabled"])
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(on_disk["AutoSwitch"]["Enabled"], False)
            self.assertEqual(app_settings.read_settings(path, strict=True)["AutoSwitch"],
                             app_settings.validate_autoswitch(cfg))
            on_disk["AutoSwitch"]["Enabled"] = True
            path.write_text(json.dumps(on_disk), encoding="utf-8")
            with self.assertRaises(ValueError):
                app_settings.read_settings(path, strict=True)

    def test_preferences_and_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            app_settings.save_settings({"CloseAction": "tray", "AutoSwitch": self.config}, path)
            app_settings.save_settings({}, path)
            self.assertEqual("tray", app_settings.read_settings(path.with_suffix(".json.bak"))["CloseAction"])
            self.assertEqual("exit", app_settings.read_settings(path)["CloseAction"])
            with self.assertRaises(ValueError):
                app_settings.validate_process_name(r"C:\Game.exe")


class MonitorTests(unittest.TestCase):
    def test_engine_usage_is_busiest_engine_per_device(self):
        loads = hardware.engine_loads({"pid_1_luid_a_phys_0_eng_0": 40,
                                       "pid_2_luid_a_phys_0_eng_0": 30,
                                       "pid_3_luid_a_phys_0_eng_1": 60})
        self.assertEqual([{"usage": 70}], loads)

    def test_hide_static_thermal_zones(self):
        monitor = hardware.Monitor()
        with patch("core.monitoring.hardware.time.monotonic", side_effect=[1, 3, 64]):
            for value, present in ((314, False), (315, True), (315, False)):
                result = {}
                monitor._temperature(result, {"zone": value})
                self.assertEqual(present, "thermal" in result)
