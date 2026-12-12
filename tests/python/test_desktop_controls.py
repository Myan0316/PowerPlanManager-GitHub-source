"""Simulated UIA providers, no desktop access or system writes."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "windows"), *sys.path]):
    import desktop_acceptance as desktop


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        self.ui = Mock(child=None)
        self.control = self.ui.control.return_value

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
        self.control.has_keyboard_focus.side_effect = [False, True, True, True, True]
        self.ui.input_value.side_effect = ["old", "app.exe", "app.exe"]
        with patch.object(desktop.time, "sleep"):
            desktop.DesktopUI.set_text(self.ui, "name", "app.exe")
        self.assertEqual([c.args[0] for c in self.control.type_keys.call_args_list],
                         ["^a", "app.exe", "{TAB}"])

    def test_lost_focus_stops_input(self):
        self.control.has_keyboard_focus.side_effect = [True, True, False]
        with self.assertRaises(desktop.native.Blocked):
            desktop.DesktopUI.set_text(self.ui, "value", "360", numeric=True)
        self.assertEqual(self.control.type_keys.call_count, 1)

    def test_close_uses_system_command_for_owned_window(self):
        desktop.DesktopUI.close_request(self.ui)
        self.ui.win.user.PostMessageW.assert_called_once_with(self.ui.hwnd, 0x0112, 0xF060, 0)
