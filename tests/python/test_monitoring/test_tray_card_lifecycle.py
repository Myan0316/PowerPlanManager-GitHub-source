"""Tray state and WinForms boundary with inert local stand-ins."""

import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.power import power_plans
from desktop.app.api import PlanApi
from desktop.app.tray import Tray


class TrayCardLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.winforms = SimpleNamespace(FormWindowState=SimpleNamespace(Minimized=1, Normal=0),
                                        MouseButtons=SimpleNamespace(Left=1, Right=2))
        self.enterContext(patch.dict(sys.modules, {"System.Windows.Forms": self.winforms}))
        card_form = SimpleNamespace(IsDisposed=False, Visible=True, Opacity=1, Top=100, Hide=Mock())
        self.tray = Tray(None, Mock(), card_window=SimpleNamespace(native=card_form))
        self.tray.form = SimpleNamespace(Visible=True, WindowState=0, Show=Mock(), Activate=Mock())
        self.tray._cursor_pos_px = Mock(return_value=(170, 400))
        self.tray._hover_timer = Mock(Enabled=True)
        self.tray._anim_timer = Mock(Enabled=False)
        self.tray._publish_card_state = Mock()

    def test_right_click_pins_visible_card_left_only_shows_main_and_close_only_hides_card(self):
        tray = self.tray
        tray._card_visible = True
        tray._on_icon_click(None, SimpleNamespace(Button=2))
        self.assertTrue(tray._card_pinned)
        tray._publish_card_state.assert_called_once()
        tray._on_icon_click(None, SimpleNamespace(Button=1))
        tray.form.Show.assert_called_once()
        tray.card_window.native.Hide.assert_not_called()
        tray._hide_card()
        tray.card_window.native.Hide.assert_called_once()
        self.assertFalse(tray._card_visible or tray._card_pinned)

    def test_right_click_pins_new_card_and_cancels_pending_hover_hide_in_place(self):
        tray = self.tray
        tray._show_card = Mock()
        tray._on_icon_click(None, SimpleNamespace(Button=2))
        tray._show_card.assert_called_once_with(170, 400, pinned=True)
        tray._anim_state = {"kind": "hide", "from_y": 100}
        tray.card_window.native.Top = 106
        tray.card_window.native.Opacity = 0.5
        tray._on_icon_click(None, SimpleNamespace(Button=2))
        tray._show_card.assert_called_once()
        self.assertIsNone(tray._anim_state)
        self.assertTrue(tray._card_visible and tray._card_pinned)
        self.assertEqual(tray.card_window.native.Top, 100)
        self.assertEqual(tray.card_window.native.Opacity, 1)
        tray._set_card_pinned(False)
        self.assertFalse(tray._card_pinned)

    def test_lock_hides_card_even_if_main_was_already_hidden(self):
        tray = self.tray
        tray.visible = tray.form.Visible = False
        tray._card_visible = tray._card_pinned = tray.locked = True
        tray._visibility()
        tray.card_window.native.Hide.assert_called_once()
        self.assertFalse(tray._card_visible or tray._card_pinned)


class TrayActivationGuardTests(unittest.TestCase):
    TARGET = "11111111-1111-4111-8111-111111111111"
    EXPECTED = "22222222-2222-4222-8222-222222222222"

    def setUp(self):
        self.api = PlanApi.__new__(PlanApi)
        self.api._tray = Mock()
        self.api._unknown_state = False
        self.api.activate = Mock(return_value=[
            {"id": self.TARGET, "name": "目标计划", "active": True}])
        self.direct = self.enterContext(patch.object(power_plans, "activate"))
        self.payload = {"plan": self.TARGET, "expected": self.EXPECTED}

    def test_missing_expected_rejected_before_any_backend_write(self):
        self.assertEqual(self.api.tray_card_action("activate", {"plan": self.TARGET}), {"ok": False})
        self.api.activate.assert_not_called()
        self.direct.assert_not_called()

    def test_stale_unconfirmed_and_refused_requests_never_fall_back(self):
        for message in ("当前计划已改变", "结果未确认", "已拒绝权限"):
            with self.subTest(message=message):
                self.api.activate.reset_mock(side_effect=True)
                self.api.activate.side_effect = RuntimeError(message)
                self.assertFalse(self.api.tray_card_action("activate", self.payload)["ok"])
                self.api.activate.assert_called_once_with(self.TARGET, expected_active=self.EXPECTED)
                self.direct.assert_not_called()
                self.api._tray._dispatch.assert_not_called()

    def test_success_only_relays_the_guarded_readback(self):
        result = self.api.tray_card_action("activate", self.payload)
        self.api.activate.assert_called_once_with(self.TARGET, expected_active=self.EXPECTED)
        self.direct.assert_not_called()
        self.api._tray._dispatch.assert_called_once()
        self.assertEqual(result, {"ok": True, "plans": self.api.activate.return_value})


if __name__ == "__main__":
    unittest.main()
