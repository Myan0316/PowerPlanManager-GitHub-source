"""Simulated UIA providers, no desktop access or system writes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "windows"), *sys.path]):
    from desktop_cases import desktop_acceptance as desktop
    from distribution_cases import distribution_acceptance as distribution
    import packaged_tray_probe as probe


class DistributionHostTests(unittest.TestCase):
    def test_explicit_host_must_be_absolute_pwsh(self):
        with self.assertRaises(ValueError):
            distribution.evidence_host(Path("pwsh.exe"))
        with self.assertRaises(ValueError):
            distribution.evidence_host(Path(sys.executable))

    def test_controller_host_with_spaces_uses_file_without_policy_changes(self):
        with tempfile.TemporaryDirectory(prefix="test host ") as directory:
            path = Path(directory) / "pwsh.exe"
            path.touch()
            host = distribution.evidence_host(path)
            with patch.object(distribution.subprocess, "run", return_value=Mock(
                    returncode=0, stdout=b"ok")) as run:
                self.assertEqual(distribution.powershell("Write-Output ok", directory=path.parent,
                                                        host=host), "ok")
            command = run.call_args.args[0]
            self.assertEqual(command[:-1], [str(path.resolve()), "-NoProfile", "-NonInteractive", "-STA", "-File"])
            self.assertEqual(Path(command[-1]).read_text(encoding="utf-8-sig"), "Write-Output ok")


class PackagedTrayProbeTests(unittest.TestCase):
    def test_read_only_probe_uses_current_general_controls_and_writes_no_rule(self):
        for draft_close in (None, "exit", "tray"):
            with self.subTest(draft_close=draft_close), tempfile.TemporaryDirectory() as folder:
                ui = Mock(child=None, record={})
                ui.control.return_value.selected_text.return_value = "退出程序"
                config = Path(folder) / "PowerPlanManager" / "settings.json"
                if draft_close == "tray":
                    config.parent.mkdir()
                    config.write_text('{"AutoSwitch":{"Enabled":false},"CloseAction":"tray"}', encoding="utf-8")
                probe.open_settings_for_probe(ui, {"LOCALAPPDATA": folder}, draft_close)
                self.assertEqual(ui.click.mock_calls, [call("常规"), call("完成")])
                if draft_close == "tray":
                    ui.select.assert_called_once_with("关闭窗口时", "收入托盘")
                else:
                    ui.select.assert_not_called()
                ui.checkbox.assert_not_called()
                ui.set_text.assert_not_called()
                self.assertTrue(ui.record["settings_opened_from_tray"])

    def test_diagnostic_blocks_if_requested_tray_setting_is_not_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            ui = Mock(child=None, record={})
            ui.control.return_value.selected_text.return_value = "收入托盘"
            with self.assertRaisesRegex(desktop.native.Blocked, "not saved"):
                probe.open_settings_for_probe(ui, {"LOCALAPPDATA": folder}, "tray")
            self.assertFalse(ui.record)
            ui.select.assert_not_called()


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        self.ui = Mock(child=None)
        self.control = self.ui.control.return_value

    def test_settings_route_is_current_and_keeps_persisted_rule_gate(self):
        self.ui.test_plan_names = set()
        self.ui.record = {}
        self.ui.control.return_value.selected_text.return_value = "old"
        self.ui.matches.return_value = [Mock()]
        mode = {"close": "tray", "auto": True}
        plans = Mock(copies=[{"name": "A", "id": "a"}, {"name": "B", "id": "b"}], suffix="isolated")
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "PowerPlanManager" / "settings.json"
            config.parent.mkdir()
            expected = {"CloseAction": "tray", "AutoSwitch": {
                "Enabled": True, "TargetPlan": "b", "Processes": ["ppm_absent_isolated.exe"]}}
            config.write_text(json.dumps(expected), encoding="utf-8")
            env = {"LOCALAPPDATA": folder}
            desktop.DesktopUI.configure(self.ui, mode, plans, env)
            self.assertEqual(self.ui.click.mock_calls, [
                call("设置"), call("常规"), call("‹ 返回"), call("自动切换"), call("添加应用"),
                call("输入进程名"), call("添加"), call("保存规则"), call("完成")])
            self.assertEqual(self.ui.select.mock_calls, [call("关闭窗口时", "收入托盘"), call("应用运行时启用", "B")])
            self.ui.checkbox.assert_called_once_with("启用自动切换", True, switch=True)
            self.ui.set_text.assert_called_once_with("输入进程名，用逗号分隔", "ppm_absent_isolated.exe")
            self.assertTrue(self.ui.record["preferences_set_through_ui"])
            self.ui.record = {}
            expected["AutoSwitch"]["TargetPlan"] = "a"
            config.write_text(json.dumps(expected), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "exact close action and absent-trigger rule"):
                desktop.DesktopUI.configure(self.ui, mode, plans, env)
            self.assertNotIn("preferences_set_through_ui", self.ui.record)

    def test_aria_switch_uses_its_toggle_pattern_and_exact_readback(self):
        self.control.iface_toggle.CurrentToggleState = 0
        live = Mock()
        live.iface_toggle.CurrentToggleState = 1
        self.ui.matches.return_value = [live]
        desktop.DesktopUI.checkbox(self.ui, "switch", True, switch=True)
        self.ui.control.assert_called_once_with("switch", ("CheckBox", "Button"))
        self.control.iface_toggle.Toggle.assert_called_once_with()
        self.control.toggle.assert_not_called()

    def test_wait_for_live_checkbox_without_repeating_toggle(self):
        self.control.get_toggle_state.return_value = 0
        live = Mock()
        live.get_toggle_state.side_effect = [2, 0, 1]
        self.ui.matches.side_effect = [[], [live, live], [live], [live], [live]]
        with patch.object(desktop.time, "sleep"):
            desktop.DesktopUI.checkbox(self.ui, "box", True)
        self.control.toggle.assert_called_once_with()
        self.assertEqual(live.get_toggle_state.call_count, 3)

    def test_indeterminate_is_not_checked(self):
        self.control.get_toggle_state.return_value = 2
        with self.assertRaises(desktop.native.Blocked):
            desktop.DesktopUI.checkbox(self.ui, "box", True)
        self.control.toggle.assert_not_called()

    def test_unchanged_state_times_out(self):
        self.control.get_toggle_state.return_value = 1
        self.ui.matches.return_value = [self.control]
        with patch.object(desktop.time, "monotonic", side_effect=[0, 1, 16]), \
                patch.object(desktop.time, "sleep"), self.assertRaises(desktop.native.Blocked):
            desktop.DesktopUI.checkbox(self.ui, "box", False)
        self.control.toggle.assert_called_once_with()

    def test_input_waits_for_focus_and_readback(self):
        self.control.has_keyboard_focus.side_effect = [False, True, True, True, True, True]
        self.ui.input_value.side_effect = ["old", "app.exe", "app.exe"]
        with patch.object(desktop.time, "sleep"):
            desktop.DesktopUI.set_text(self.ui, "name", "app.exe")
        self.assertEqual([c.args[0] for c in self.control.type_keys.call_args_list],
                         ["^a", "app.exe", "{TAB}"])

    def test_incomplete_edit_rechecks_unique_focused_field_before_replacing(self):
        self.ui.record = {}
        fresh = Mock()
        self.ui.control.side_effect = [self.control, fresh]
        self.ui.input_value.side_effect = ["36", "36", "360", "360"]
        with patch.object(desktop.time, "monotonic", side_effect=range(0, 40, 3)):
            with patch.object(desktop.time, "sleep"), patch.dict(sys.modules, {"pywinauto.uia_defines": Mock()}):
                desktop.DesktopUI.set_text(self.ui, "value", "360", numeric=True)
        self.assertEqual([c.args[0] for c in self.control.type_keys.call_args_list], ["^a", "360"])
        fresh.iface_value.SetValue.assert_called_once_with("360")
        self.assertEqual([c.args[0] for c in fresh.type_keys.call_args_list], ["{TAB}"])

    def test_lost_focus_stops_input(self):
        self.control.has_keyboard_focus.side_effect = [True, True, False]
        with self.assertRaises(desktop.native.Blocked):
            desktop.DesktopUI.set_text(self.ui, "value", "360", numeric=True)
        self.assertEqual(self.control.type_keys.call_count, 1)

    def test_refetched_unfocused_field_never_receives_uia_value(self):
        fresh = Mock()
        fresh.has_keyboard_focus.return_value = False
        self.ui.control.side_effect = [self.control, fresh]
        self.ui.input_value.return_value = "old"
        with patch.object(desktop.time, "monotonic", side_effect=range(0, 40, 3)), patch.object(desktop.time, "sleep"):
            with self.assertRaisesRegex(desktop.native.Blocked, "Lost keyboard focus"):
                desktop.DesktopUI.set_text(self.ui, "name", "app.exe")
        fresh.iface_value.SetValue.assert_not_called()
        fresh.type_keys.assert_not_called()

    def test_close_uses_system_command_for_owned_window(self):
        desktop.DesktopUI.close_request(self.ui)
        self.ui.win.user.PostMessageW.assert_called_once_with(self.ui.hwnd, 0x0112, 0xF060, 0)

    def test_collapsed_picker_reopens_once_before_selection(self):
        self.ui.record = {}
        item = Mock()
        item.rectangle.return_value = Mock(left=0, top=0, right=30, bottom=20)
        self.ui.matches.side_effect = [[self.control], [item]]
        self.control.is_expanded.side_effect = [False, False, False, True, False]
        self.control.selected_text.return_value = "B"
        with patch.object(desktop.time, "monotonic", side_effect=range(20)), patch.object(desktop.time, "sleep"):
            desktop.DesktopUI.select(self.ui, "target", "B")
        self.assertEqual(self.control.expand.call_count, 2)
        item.click_input.assert_called_once_with()
        self.assertTrue(self.ui.record["selectors"][0]["reopened"])

    def test_overflow_reopens_only_when_gone_and_no_matching_icon(self):
        self.ui.record = {}
        self.ui.tray_containers_seen = set()
        self.ui.tray_roots.side_effect = [[Mock()], []]
        item = Mock()
        self.ui.tray_entries.side_effect = [[], [], [], [], [("NotifyIconOverflowWindow", item)]]
        with patch.object(desktop.time, "monotonic", side_effect=range(20)), patch.object(desktop.time, "sleep"):
            self.assertIs(desktop.DesktopUI.tray_icon(self.ui), item)
        self.ui.invoke.assert_called_once_with(self.ui.overflow_button.return_value)

    def test_offscreen_taskbar_requires_real_visible_hwnd_and_live_buttons(self):
        taskbar, overflow, button = Mock(), Mock(), Mock()
        taskbar.element_info.class_name = "Shell_TrayWnd"
        taskbar.element_info.handle = 4
        taskbar.is_visible.return_value = False
        taskbar.descendants.return_value = [button]
        button.element_info.class_name = "SystemTray.NormalButton"
        button.is_visible.return_value = button.is_enabled.return_value = True
        overflow.element_info.class_name = "NotifyIconOverflowWindow"
        overflow.is_visible.return_value = False
        self.ui.desktop.windows.return_value = [taskbar, overflow]
        self.ui.record = {}
        self.ui.win.user.IsWindowVisible.return_value = True
        self.assertEqual([taskbar], desktop.DesktopUI.tray_roots(self.ui))
        self.assertTrue(self.ui.record["native_taskbar_visibility_confirmed"])
        self.ui.win.user.IsWindowVisible.return_value = False
        self.assertEqual([], desktop.DesktopUI.tray_roots(self.ui))
        self.ui.win.user.IsWindowVisible.return_value = True
        button.is_visible.return_value = False
        self.assertEqual([], desktop.DesktopUI.tray_roots(self.ui))
        self.assertEqual([taskbar, overflow], desktop.DesktopUI.tray_roots(self.ui, include_hidden=True))

    def test_missing_tray_popup_reacquires_icon_only_once(self):
        self.ui.record = {}
        self.ui.owned_windows.return_value = []
        first, second = Mock(), Mock()
        self.ui.tray_icon.side_effect = [first, second]
        self.ui.menu_snapshot.side_effect = [None, None, None, {"A": self.control}]
        with patch.object(desktop.time, "monotonic", side_effect=range(20)), patch.object(desktop.time, "sleep"):
            menu = desktop.DesktopUI.open_tray_menu(self.ui, "A")
        self.assertIs(menu["A"], self.control)
        for icon in (first, second):
            icon.click_input.assert_called_once_with(button="right")
        self.assertEqual(self.ui.record["tray_menu_reopens"], 1)
        self.control.invoke.assert_not_called()

    def test_existing_ambiguous_popup_prevents_reopen_even_after_disappearing(self):
        self.ui.record = {}
        self.ui.owned_windows.side_effect = [[Mock()], []]
        self.ui.menu_snapshot.return_value = None
        with patch.object(desktop.time, "monotonic", side_effect=range(20)), patch.object(desktop.time, "sleep"):
            with self.assertRaises(desktop.native.Blocked):
                desktop.DesktopUI.open_tray_menu(self.ui, "A")
        self.ui.tray_icon.assert_called_once_with()

    def test_panel_title_alone_does_not_allow_close(self):
        self.ui.text_present.return_value = True
        self.ui.control.side_effect = desktop.native.Blocked("still loading")
        with self.assertRaises(desktop.native.Blocked):
            desktop.DesktopUI.exercise_workspace_tools(self.ui)
        self.ui.control.assert_called_once_with("创建独立计划", "Button", timeout=45)
        self.ui.close_panel.assert_not_called()
        self.ui.invoke.assert_not_called()

    def test_tools_use_workspace_route_and_wait_before_closing(self):
        self.ui.record = {}
        self.ui.text_present.return_value = True
        self.ui.matches.side_effect = [[], [Mock()], [], [Mock()]]
        desktop.DesktopUI.exercise_workspace_tools(self.ui)
        self.assertEqual(self.ui.click.call_args_list, [
            call("计划与工具"), call("从预设创建"), call("返回详情"),
            call("计划与工具"), call("工具"), call("睡眠问题诊断"), call("返回详情")])
        self.assertEqual(self.ui.control.call_args_list, [
            call("创建独立计划", "Button", timeout=45), call("高级设置", "Button"),
            call("重新诊断", "Button", timeout=45), call("高级设置", "Button")])
        self.assertEqual(self.ui.close_panel.call_count, 2)
        self.assertEqual(self.ui.record["workspace_tools_verified"], ["从预设创建", "睡眠问题诊断"])

    def test_display_draft_is_bound_to_focused_target_and_verified_as_unsaved(self):
        self.ui.record = {}
        self.ui.focused_display_labels.return_value = ("Turn off display after，接通电源",
                                                       "Turn off display after，使用电池")
        self.ui.numeric_value.return_value = "600"
        self.ui.text_present.return_value = True
        self.assertEqual(desktop.DesktopUI.draft(self.ui), "660")
        self.ui.click.assert_called_once_with("关闭屏幕")
        self.ui.checkbox.assert_called_once_with("使用精确秒数", True)
        self.ui.numeric_value.assert_called_once_with("Turn off display after，接通电源", prefix=True)
        self.ui.set_text.assert_called_once_with("Turn off display after，接通电源", "660",
                                                numeric=True, prefix=True)
        self.ui.text_present.assert_called_once_with("1 项参数 · 1 个值")

    def test_focused_display_labels_choose_the_ac_field_not_nearby_dc(self):
        self.ui.name.side_effect = lambda item: item.label
        ac = Mock(label="Turn off display after，接通电源", **{
            "element_info.control_type": "ComboBox", "has_keyboard_focus.return_value": True})
        dc = Mock(label="Different parameter，使用电池", **{
            "element_info.control_type": "Spinner", "has_keyboard_focus.return_value": False})
        self.ui.window.descendants.return_value = [dc, ac]
        self.assertEqual(desktop.DesktopUI.focused_display_labels(self.ui),
                         ("Turn off display after，接通电源", "Turn off display after，使用电池"))

    def test_confirmation_requires_owned_window_title_and_expected_disposition(self):
        self.ui.hwnd = 1
        self.ui.name.side_effect = lambda item: item.label
        def dialog(handle, title, text):
            window = Mock(label=title, **{"element_info.handle": handle})
            message = Mock(label=text, **{"element_info.control_type": "Text"})
            cancel = Mock(label="Cancel", **{"element_info.control_type": "Button"})
            ok = Mock(label="OK", **{"element_info.control_type": "Button"})
            window.descendants.return_value = [message, cancel, ok]
            return window, cancel, ok

        exit_text = "退出后这些修改将丢失。"
        hide_text = "收入托盘后，这些修改会保留。"
        first, exit_cancel, _ = dialog(2, "未保存的修改", exit_text)
        other, _, _ = dialog(3, "另一种对话框", hide_text)
        main, _, _ = dialog(1, "未保存的修改", hide_text)
        last, _, hide_ok = dialog(4, "未保存的修改", hide_text)
        self.ui.owned_windows.return_value = [first, other, main, last]
        desktop.DesktopUI.answer_confirmation(self.ui, True, hide_to_tray=True)
        desktop.DesktopUI.answer_confirmation(self.ui, False)
        self.assertEqual(self.ui.invoke.call_args_list, [call(hide_ok), call(exit_cancel)])

    def test_exit_confirmation_is_not_accepted_for_hiding(self):
        self.ui.hwnd = 1
        self.ui.name.side_effect = lambda item: item.label
        modal = Mock(label="未保存的修改", **{"element_info.handle": 2})
        modal.descendants.return_value = [
            Mock(label="退出后这些修改将丢失。", **{"element_info.control_type": "Text"}),
            Mock(label="OK", **{"element_info.control_type": "Button"})]
        self.ui.owned_windows.return_value = [modal]
        with patch.object(desktop.time, "monotonic", side_effect=[0, 1, 14]), \
                patch.object(desktop.time, "sleep"), self.assertRaisesRegex(desktop.native.Blocked, "hiding to tray"):
            desktop.DesktopUI.answer_confirmation(self.ui, True, hide_to_tray=True)
        self.ui.invoke.assert_not_called()

    def test_close_keeps_original_cancellation_restore_and_exit_checks(self):
        for close in ("exit", "tray"):
            with self.subTest(close=close):
                ui = Mock()
                ui.record = {}
                ui.display_ac = "Turn off display after，接通电源"
                ui.draft.return_value = ui.numeric_value.return_value = "660"
                ui.win.user.IsWindowVisible.side_effect = [True, False, True] if close == "tray" else [True]
                ui.child.exited.return_value = False
                ui.child.wait.return_value = 0
                ui.child.clean_naturally.return_value = True
                desktop.DesktopUI.exercise_close(ui, {"close": close}, 1)
                hide = close == "tray"
                expected = [call(False, hide_to_tray=hide), call(True, hide_to_tray=hide)]
                if hide:
                    expected += [call(False), call(True)]
                self.assertEqual(ui.answer_confirmation.call_args_list, expected)
                self.assertEqual(ui.numeric_value.call_args_list, [
                    call(ui.display_ac, prefix=True)] * (2 if hide else 1))
                self.assertTrue(ui.record["cancel_close_preserved_draft"])
                if hide:
                    ui.restore_from_tray.assert_called_once_with()
                    self.assertTrue(ui.record["tray_restore_preserved_draft"])
                    self.assertTrue(ui.record["cancel_tray_exit_preserved_instance"])
                else:
                    ui.restore_from_tray.assert_not_called()
                ui.child.clean_naturally.assert_called_once()
                ui.verify_tray_icon_removed.assert_called_once()

    def test_tray_marker_and_targets_must_be_unique_in_one_owned_popup(self):
        self.ui.record = {}
        self.ui.name.side_effect = lambda item: item.label
        first, second = Mock(), Mock()
        marker, quit_item, a, b = (Mock(label=name) for name in ("设置", "彻底退出", "A", "B"))
        self.ui.owned_windows.return_value = [first, second]
        for left, right in (([marker, quit_item, a], [b]), ([marker, quit_item, a, b], [a]),
                            ([marker, a, b], []), ([quit_item, a, b], []),
                            ([marker, quit_item, a, b], [marker])):
            first.descendants.return_value, second.descendants.return_value = left, right
            self.assertIsNone(desktop.DesktopUI.menu_snapshot(self.ui, ("A", "B")))
        second.descendants.return_value = []
        first.descendants.return_value = [marker, quit_item, a, b]
        b.is_enabled.return_value = False
        self.assertIsNone(desktop.DesktopUI.menu_snapshot(self.ui, ("A", "B")))
        b.is_enabled.return_value = True
        self.assertEqual(desktop.DesktopUI.menu_snapshot(self.ui, ("A", "B")),
                         {"设置": marker, "彻底退出": quit_item, "A": a, "B": b})
