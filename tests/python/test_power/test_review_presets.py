"""Preset completion failures must leave the original plan active."""

import unittest
from unittest.mock import patch

import support
from core.platform import elevation, elevation_server
from core.power import power_plans, presets
from core.platform import privileged
from core.power import settings
from core.platform import system


class PresetCompletionTests(unittest.TestCase):
    def setUp(self):
        self.windows = support.MockPowerCfg()
        self.enterContext(patch.object(system, "powercfg", self.windows))
        self.enterContext(patch.object(power_plans, "_read_plan_name", side_effect=self.windows.native_plan_name))
        self.enterContext(patch.object(power_plans, "read_timeouts", return_value={}))
        self.enterContext(patch.object(elevation, "is_process_elevated", return_value=False))
        self.item = {"GroupId": support.GROUP, "SettingId": support.RANGE,
                     "Ac": 300, "Dc": 120}

    def create(self, *, activate=True, extra=()):
        return presets.create(support.PLAN_A, "核对后启用", [self.item, *extra], activate)

    def assert_preserved(self, result, stage):
        self.assertFalse(result["Complete"])
        self.assertFalse(result["Activated"])
        self.assertEqual(support.PLAN_A, self.windows.active)
        self.assertIn(result["PlanId"], self.windows.plans)
        self.assertEqual(stage, result["Stage"])
        self.assertEqual([{"GroupId": support.GROUP, "SettingId": support.RANGE}],
                         result["RecoverySettings"])
        self.assertNotIn("/delete", self.windows.verbs())
        self.assertNotIn("/setactive", self.windows.verbs())

    def test_success_verifies_batch_before_optional_activation(self):
        snapshot = settings.snapshot
        observations = []

        def read(plan_id, hidden):
            if plan_id != support.PLAN_A:
                observations.append((self.windows.active, "/setactive" in self.windows.verbs()))
            return snapshot(plan_id, hidden)

        with patch.object(settings, "snapshot", side_effect=read):
            result = self.create()
        self.assertTrue(observations)
        self.assertTrue(all(item == (support.PLAN_A, False) for item in observations))
        self.assertTrue(result["Complete"])
        self.assertTrue(result["Activated"])
        self.assertEqual(result["PlanId"], self.windows.active)
        self.assertEqual("complete", result["Stage"])
        self.assertEqual(1, self.windows.verbs().count("/setactive"))

    def test_external_change_after_side_readback_prevents_activation(self):
        original = privileged.WriteSession.set_plan_value

        def change_after_write(writer, plan_id, group, setting, side, value, ac, dc):
            response = original(writer, plan_id, group, setting, side, value, ac, dc)
            if side == "Dc":
                self.windows.plans[plan_id]["ac"] = 555
            return response

        with patch.object(privileged.WriteSession, "set_plan_value", change_after_write):
            result = self.create()
        self.assert_preserved(result, "verify")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual(555, self.windows.plans[result["PlanId"]]["ac"])
        self.assertTrue(any(item["Side"] == "Ac" for item in result["Failed"]))

    def test_final_readback_failure_prevents_activation(self):
        snapshot = settings.snapshot
        original = privileged.WriteSession.set_plan_value
        finished = False

        def complete_write(writer, plan_id, group, setting, side, value, ac, dc):
            nonlocal finished
            response = original(writer, plan_id, group, setting, side, value, ac, dc)
            if side == "Dc":
                finished = True
            return response

        def unreadable(plan_id, hidden):
            if finished and plan_id != support.PLAN_A:
                return {"Settings": [], "SettingsError": "读取失败"}
            return snapshot(plan_id, hidden)

        with patch.object(privileged.WriteSession, "set_plan_value", complete_write), \
                patch.object(settings, "snapshot", side_effect=unreadable):
            result = self.create()
        self.assert_preserved(result, "verify")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual(2, len(result["Applied"]))
        self.assertIn("最终核对", result["Error"])

    def test_success_without_activation_keeps_original_active_plan(self):
        result = self.create(activate=False)
        self.assertTrue(result["Complete"])
        self.assertFalse(result["Activated"])
        self.assertEqual(support.PLAN_A, self.windows.active)
        self.assertNotIn("/setactive", self.windows.verbs())

    def test_empty_or_all_unchanged_selection_never_creates_a_copy(self):
        for items in ([], [dict(self.item, Ac=60, Dc=30)]):
            with self.subTest(items=items):
                with self.assertRaisesRegex(ValueError, "没有有效变更"):
                    presets.create(support.PLAN_A, "无变更", items, True)
                self.assertEqual([], self.windows.writes())
                self.assertEqual(support.PLAN_A, self.windows.active)
                self.assertEqual(2, len(self.windows.plans))

    def test_approval_requires_a_complete_matching_final_snapshot(self):
        snapshot = settings.snapshot
        write = privileged.WriteSession.set_plan_value
        for fault in ("wrong_plan", "empty", "read_error"):
            finished = False

            def complete_write(writer, plan_id, group, setting, side, value, ac, dc):
                nonlocal finished
                result = write(writer, plan_id, group, setting, side, value, ac, dc)
                if side == "Dc":
                    finished = True
                return result

            def read(plan_id, hidden):
                value = snapshot(plan_id, hidden)
                if plan_id != support.PLAN_A and finished:
                    if fault == "wrong_plan":
                        value["PlanId"] = support.PLAN_A
                    else:
                        value["Settings"] = []
                        value["SettingsError"] = "读取失败" if fault == "read_error" else ""
                return value

            with self.subTest(fault=fault), patch.object(settings, "snapshot", side_effect=read), \
                    patch.object(privileged.WriteSession, "set_plan_value", complete_write):
                result = self.create()
                self.assert_preserved(result, "verify")
                self.assertTrue(result["Unconfirmed"])

    def unchanged_fixture(self, *, change_after_copy=False):
        snapshot = settings.snapshot
        item = {"GroupId": support.GROUP, "SettingId": support.ENUM,
                "Name": "继承项", "Ac": 60, "Dc": 30}

        def read(plan_id, hidden):
            value = snapshot(plan_id, hidden)
            dc = 55 if change_after_copy and plan_id not in (support.PLAN_A, support.PLAN_B) else 30
            row = dict(value["Settings"][0], SettingId=support.ENUM, Name="继承项",
                       AcValue=60, DcValue=dc)
            return {**value, "Settings": [*value["Settings"], row]}

        return item, patch.object(settings, "snapshot", side_effect=read)

    def test_unchanged_request_is_skipped_but_retained_for_recovery(self):
        item, fixture = self.unchanged_fixture()
        with fixture:
            result = self.create(extra=[item])
        self.assertTrue(result["Complete"])
        self.assertTrue(result["Activated"])
        self.assertEqual(["继承项"], result["Skipped"])
        self.assertEqual([{"GroupId": support.GROUP, "SettingId": setting}
                          for setting in (support.RANGE, support.ENUM)], result["RecoverySettings"])
        self.assertEqual({support.RANGE}, {call[3] for call in self.windows.writes()
                                          if call[0] in ("/setacvalueindex", "/setdcvalueindex")})

    def test_unchanged_request_is_checked_for_external_changes(self):
        item, fixture = self.unchanged_fixture(change_after_copy=True)
        with fixture:
            result = self.create(extra=[item])
        self.assertFalse(result["Complete"])
        self.assertFalse(result["Activated"])
        self.assertEqual("verify", result["Stage"])
        self.assertTrue(result["Unconfirmed"])
        self.assertIn(result["PlanId"], self.windows.plans)
        self.assertEqual(support.PLAN_A, self.windows.active)
        self.assertNotIn("/setactive", self.windows.verbs())
        self.assertEqual(["继承项"], result["Skipped"])
        self.assertEqual([("继承项", "Dc")], [(failed["Name"], failed["Side"]) for failed in result["Failed"]])

    def test_matching_values_with_incomplete_final_metadata_prevent_activation(self):
        snapshot = settings.snapshot

        def incomplete_snapshot(plan_id, hidden):
            value = snapshot(plan_id, hidden)
            if plan_id != support.PLAN_A and self.windows._dc_writes:
                value["Settings"][0]["Max"] = None
            return value

        with patch.object(settings, "snapshot", side_effect=incomplete_snapshot):
            result = self.create()
        self.assert_preserved(result, "verify")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual({"Ac", "Dc"}, {item["Side"] for item in result["Failed"]})

    def test_final_check_includes_inherited_side(self):
        self.item.pop("Dc")
        original = privileged.WriteSession.set_plan_value

        def change_inherited_side(writer, plan_id, group, setting, side, value, ac, dc):
            response = original(writer, plan_id, group, setting, side, value, ac, dc)
            self.windows.plans[plan_id]["dc"] = 55
            return response

        with patch.object(privileged.WriteSession, "set_plan_value", change_inherited_side):
            result = self.create()
        self.assert_preserved(result, "verify")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual("Dc", result["Failed"][0]["Side"])

    def test_partial_write_failure_keeps_guid_and_original_active_plan(self):
        self.windows.silent_dc = True
        result = self.create()
        self.assert_preserved(result, "write")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual(300, self.windows.plans[result["PlanId"]]["ac"])
        self.assertEqual(30, self.windows.plans[result["PlanId"]]["dc"])

    def test_cancel_after_copy_retains_guid_without_retry(self):
        with patch.object(privileged.WriteSession, "rename",
                          side_effect=elevation.ElevationCancelled("已取消")) as rename:
            result = self.create()
        self.assert_preserved(result, "rename")
        self.assertFalse(result["Unconfirmed"])
        self.assertEqual(1, rename.call_count)
        self.assertEqual(1, self.windows.verbs().count("/duplicatescheme"))

    def test_rename_write_then_mismatch_retains_guid_as_unknown(self):
        def raced(*arguments, **options):
            result = self.windows(*arguments, **options)
            if arguments[0] == "/changename":
                self.windows.plans[arguments[1]]["name"] = "external after rename"
            return result

        with patch.object(system, "powercfg", side_effect=raced):
            result = self.create()
        self.assert_preserved(result, "rename")
        self.assertTrue(result["Unconfirmed"])
        self.assertEqual([], result["Applied"])
        self.assertEqual(1, self.windows.verbs().count("/duplicatescheme"))
        self.assertEqual(1, self.windows.verbs().count("/changename"))
        self.assertNotIn("/setacvalueindex", self.windows.verbs())

    def test_external_active_change_during_creation_is_not_overwritten(self):
        snapshot = settings.snapshot

        def external_switch(plan_id, hidden):
            value = snapshot(plan_id, hidden)
            if plan_id != support.PLAN_A:
                self.windows.active = support.PLAN_B
            return value

        with patch.object(settings, "snapshot", side_effect=external_switch):
            result = self.create()
        self.assertFalse(result["Complete"])
        self.assertFalse(result["Activated"])
        self.assertEqual("activate", result["Stage"])
        self.assertEqual(support.PLAN_B, self.windows.active)
        self.assertNotIn("/setactive", self.windows.verbs())

    def test_one_helper_remains_open_through_final_check_and_activation(self):
        clients = []
        windows = self.windows
        snapshot = settings.snapshot
        attempts = []

        class Helper:
            def __init__(self, config):
                self.config, self.closed, self.calls = config, False, []
                clients.append(self)

            def start(self):
                return self

            def request(self, command, payload):
                self.calls.append(command)
                return elevation_server.execute_local(self.config, command, payload)

            def close(self):
                self.closed = True

        def deny_first_copy(*args, **kwargs):
            if args[0] == "/duplicatescheme":
                attempts.append(args)
                if len(attempts) == 1:
                    raise system.PowerCfgError("拒绝访问", access_denied=True)
            return windows(*args, **kwargs)

        def read_while_open(plan_id, hidden):
            if plan_id != support.PLAN_A:
                self.assertEqual(1, len(clients))
                self.assertFalse(clients[0].closed)
                self.assertNotIn("setactive", clients[0].calls)
            return snapshot(plan_id, hidden)

        with patch.object(system, "powercfg", side_effect=deny_first_copy), \
                patch.object(elevation, "ElevationClient", Helper), \
                patch.object(settings, "snapshot", side_effect=read_while_open):
            result = self.create()
        self.assertTrue(result["Complete"])
        self.assertEqual(1, len(clients))
        self.assertTrue(clients[0].closed)
        self.assertEqual(["duplicate", "changename", "setvalue", "setvalue", "setactive"],
                         clients[0].calls)


if __name__ == "__main__":
    unittest.main()
