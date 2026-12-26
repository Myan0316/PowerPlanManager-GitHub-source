"""WinForms notification icon hosted by the existing WebView2 UI thread."""

import json

from core.power import power_plans
from core.common.version import TITLE


class Tray:
    def __init__(self, window, api, *, instance=None, card_window=None):
        self.window = window
        self.api = api
        self.instance = instance
        self.card_window = card_window
        self.icon = None
        self.menu = None
        self.attached = False
        self.available = False
        self.locked = False
        self.suspended = False
        self.events = None
        self._scope_events_ready = False
        self.exiting = False
        self._hide_prompt_open = False
        self.visible = None
        self._hover_timer = None
        self._anim_timer = None
        self._anim_state = None
        self._hover_origin = None
        self._hover_started_at = None
        self._leave_started_at = None
        self._last_card_interact = 0.0
        self._card_js_hover = False
        self._card_visible = False
        self._monitor_visibility_revision = 0
        self._card_pinned = False
        self._card_styled = False

    def start(self):
        # pywebview has initialised pythonnet and the form by the loaded event.
        from System import Action
        self.form = self.window.native
        self.form.Invoke(Action(self._install))

    def _install(self):
        if self.attached or self.form.IsDisposed:
            return
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon
        self.form.FormClosing += self._closing
        self.form.FormClosed += self._closed
        self.form.VisibleChanged += self._visibility
        self.form.Resize += self._visibility
        self.attached = True
        self.window.confirm_close = False
        try:
            from Microsoft.Win32 import SystemEvents
            self.events = SystemEvents
            self.events.SessionSwitch += self._session
            self.events.PowerModeChanged += self._power
            self._scope_events_ready = True
        except Exception:
            # Without session events, never offer a long-lived authorization.
            self._unsubscribe()
        try:
            self.icon = NotifyIcon()
            self.icon.Icon = self.form.Icon
            if self.card_window is not None:
                self.icon.Text = ""
                self.icon.ContextMenuStrip = None
                self.icon.MouseMove += self._on_icon_hover
                self.icon.MouseClick += self._on_icon_click
                self._init_hover_timer()
            else:
                self.menu = ContextMenuStrip()
                self.menu.Opening += self._populate
                self.icon.Text = TITLE + "\n双击打开"
                self.icon.ContextMenuStrip = self.menu
                self.icon.DoubleClick += self._show
            self.icon.Visible = True
            self.available = bool(self.icon.Visible and self.icon.Icon is not None and self._shell_ready())
        except Exception:
            self.available = False
        if not self.available:
            self._show()
            self._send({"type": "tray-error", "message": "系统托盘不可用，已保留窗口。"})
        elif (self.instance and self.instance.login and not self.api._config_issue
              and self.api._settings["StartInTray"]):
            from desktop.app import login
            if login.status()["state"] == "on":
                self.form.Hide()
        self._visibility()
        if self.instance:
            self.instance.listen(lambda: self._dispatch(self._show))

    @staticmethod
    def _shell_ready():
        import ctypes
        from ctypes import wintypes
        find = ctypes.WinDLL("user32.dll", winmode=0x800).FindWindowW
        find.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        find.restype = wintypes.HWND
        return bool(find("Shell_TrayWnd", None))

    def _dispatch(self, callback):
        from System import Action
        if self.attached and not self.form.IsDisposed:
            try:
                self.form.BeginInvoke(Action(callback))
            except Exception:
                if self.attached and not self.form.IsDisposed:
                    raise

    def _session(self, sender, args):
        reason = str(args.Reason)
        if reason in ("SessionLock", "SessionLogoff", "RemoteDisconnect", "ConsoleDisconnect"):
            self.locked = True
            self._monitor_visibility_revision += 1
            if (invalidate := getattr(self.api, "_monitor_native_invalidate", None)):
                invalidate()
            if (revoke := getattr(self.api, "_revoke_scheduling_policy", None)):
                revoke()
        elif reason in ("SessionUnlock", "RemoteConnect", "ConsoleConnect"):
            self.locked = False
        else:
            return
        self._dispatch(self._visibility)

    def _power(self, sender, args):
        mode = str(args.Mode)
        if mode == "Suspend":
            self.suspended = True
            self._monitor_visibility_revision += 1
            if (invalidate := getattr(self.api, "_monitor_native_invalidate", None)):
                invalidate()
            if (revoke := getattr(self.api, "_revoke_scheduling_policy", None)):
                revoke()
            self._dispatch(self._visibility)
        elif mode == "Resume":
            self.suspended = False
            self.post({"type": "wake"})
            self._dispatch(self._visibility)

    def scheduling_scope_observed(self):
        # Positive evidence of both subscriptions, and current native
        # visible/interactive state, without a cross-thread WinForms call.
        return (self.attached is True and self._scope_events_ready is True
                and self.events is not None and self.visible is True
                and self.locked is False and self.suspended is False)

    def _unsubscribe(self):
        # Invalidate before deregistration (which can itself block or fail).
        self._scope_events_ready = False
        if (revoke := getattr(self.api, "_revoke_scheduling_policy", None)):
            revoke()
        if self.events:
            try:
                self.events.SessionSwitch -= self._session
                self.events.PowerModeChanged -= self._power
            except Exception:
                pass
            self.events = None

    def _send(self, event):
        if not self.form.IsDisposed:
            payload = json.dumps(event, ensure_ascii=True)
            self.form.browser.webview.ExecuteScriptAsync(f"window.desktopEvent?.({payload})")

    def post(self, event):
        self._dispatch(lambda: self._send(event))

    def _visibility(self, *args):
        from System.Windows.Forms import FormWindowState
        if self.locked or self.suspended:
            self._hide_card()
        visible = (self.form.Visible and self.form.WindowState != FormWindowState.Minimized
                   and not self.locked and not self.suspended)
        if visible == self.visible:
            return
        self.visible = visible
        self.api._display_changed(visible)
        self._send({"type": "visibility", "visible": visible})

    def _show(self, *args):
        from System.Windows.Forms import FormWindowState
        if not self._card_pinned:
            self._hide_card()
        self.form.Show()
        if self.form.WindowState == FormWindowState.Minimized:
            self.form.WindowState = FormWindowState.Normal
        self.form.Activate()

    def _init_hover_timer(self):
        try:
            from System.Windows.Forms import Timer
            self._hover_timer = Timer()
            self._hover_timer.Interval = 50
            self._hover_timer.Tick += self._on_hover_tick
            self._anim_timer = Timer()
            self._anim_timer.Interval = 16
            self._anim_timer.Tick += self._on_anim_tick
        except Exception:
            self._hover_timer = None
            self._anim_timer = None

    @staticmethod
    def _cursor_pos_px():
        import ctypes
        from ctypes import wintypes
        pt = wintypes.POINT()
        if ctypes.WinDLL("user32.dll", winmode=0x800).GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
        from System.Windows.Forms import Cursor
        pos = Cursor.Position
        return int(pos.X), int(pos.Y)

    @staticmethod
    def _window_rect_px(form):
        import ctypes
        from ctypes import wintypes
        rc = wintypes.RECT()
        hwnd = int(form.Handle.ToInt64())
        if ctypes.WinDLL("user32.dll", winmode=0x800).GetWindowRect(hwnd, ctypes.byref(rc)):
            return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
        b = form.Bounds
        return int(b.Left), int(b.Top), int(b.Right), int(b.Bottom)

    def _on_icon_click(self, sender, args):
        if self.card_window is None or self.exiting or self.locked or self.suspended:
            return
        from System.Windows.Forms import MouseButtons
        if args.Button == MouseButtons.Left:
            self._show()
            return
        if args.Button == MouseButtons.Right:
            cx, cy = self._cursor_pos_px()
            self._hover_origin = (cx, cy)
            self._pin_card_at(cx, cy)

    def _pin_card_at(self, x, y):
        state = self._anim_state
        card_form = getattr(self.card_window, "native", None)
        if (state and state["kind"] == "hide" and card_form is not None
                and not card_form.IsDisposed and card_form.Visible):
            # Cancel a queued hover dismissal, keeping the card in place.
            self._anim_timer.Stop()
            self._anim_state = None
            card_form.Top = state["from_y"]
            card_form.Opacity = 1.0
            self._card_visible = True
        if self._card_visible:
            self._set_card_pinned(True)
        else:
            self._show_card(x, y, pinned=True)

    def _set_card_pinned(self, pinned):
        if not self._card_visible or self.exiting or self.locked or self.suspended:
            return
        self._card_pinned = pinned
        self._leave_started_at = None
        if self._hover_timer is not None:
            if pinned:
                self._hover_timer.Stop()
            elif not self._hover_timer.Enabled:
                self._hover_timer.Start()
        self._publish_card_state()

    def _set_card_hover(self, inside):
        if not self._card_visible:
            return
        self._card_js_hover = inside
        if inside:
            self._leave_started_at = None

    def _publish_card_state(self):
        card_form = getattr(self.card_window, "native", None)
        if card_form is None or card_form.IsDisposed:
            return
        wv = getattr(getattr(card_form, "browser", None), "webview", None)
        if wv is not None and getattr(wv, "CoreWebView2", None) is not None:
            state = json.dumps({"visible": self._card_visible, "pinned": self._card_pinned})
            try:
                wv.ExecuteScriptAsync(f"window.trayCardState?.({state})")
            except Exception:
                pass

    def _on_icon_hover(self, sender, args):
        if self.card_window is None or self.exiting or self.locked or self.suspended:
            return
        import time
        cx, cy = self._cursor_pos_px()
        self._hover_origin = (cx, cy)
        self._leave_started_at = None
        if not self._card_visible and self._hover_started_at is None:
            self._hover_started_at = time.monotonic()
        if not self._card_pinned and self._hover_timer is not None and not self._hover_timer.Enabled:
            self._hover_timer.Start()

    def _on_hover_tick(self, sender, args):
        if self.exiting or self.locked or self.suspended:
            self._hide_card()
            return
        import time
        now = time.monotonic()
        cx, cy = self._cursor_pos_px()
        near_icon = False
        if self._hover_origin is not None:
            ox, oy = self._hover_origin
            near_icon = abs(cx - ox) <= 32 and abs(cy - oy) <= 32

        if not self._card_visible:
            if not near_icon:
                self._hover_started_at = None
                if self._hover_timer is not None:
                    self._hover_timer.Stop()
                return
            if self._hover_started_at is not None and (now - self._hover_started_at) >= 0.50:
                self._hover_started_at = None
                self._show_card(cx, cy)
            return

        if self._card_pinned:
            self._leave_started_at = None
            return

        # Brief grace period after clicking controls inside the card.
        if (now - self._last_card_interact) < 0.45:
            self._leave_started_at = None
            return

        in_card = self._card_js_hover
        card_form = getattr(self.card_window, "native", None)
        if not in_card and card_form is not None and not card_form.IsDisposed:
            left, top, right, bottom = self._window_rect_px(card_form)
            in_card = (left - 16 <= cx <= right + 16 and top - 16 <= cy <= bottom + 40)
        if near_icon or in_card:
            self._leave_started_at = None
        else:
            if self._leave_started_at is None:
                self._leave_started_at = now
            elif (now - self._leave_started_at) >= 0.15:
                self._hide_card(animated=True)

    def _apply_card_window_chrome(self, card_form):
        # Set WS_EX_TOOLWINDOW (no taskbar icon) + native Win11 rounded corners,
        # without mutating ShowInTaskbar (which would recreate the handle).
        if self._card_styled:
            return
        try:
            import ctypes
            user32 = ctypes.WinDLL("user32.dll", winmode=0x800)
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_TOPMOST = 0x00000008
            WS_EX_APPWINDOW = 0x00040000
            hwnd = int(card_form.Handle.ToInt64())
            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new_ex = (ex & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
            if new_ex != ex:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_ex)
            try:
                dwmapi = ctypes.WinDLL("dwmapi.dll", winmode=0x800)
                DWMWA_WINDOW_CORNER_PREFERENCE = 33
                DWMWCP_ROUND = ctypes.c_int(2)
                dwmapi.DwmSetWindowAttribute(
                    hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                    ctypes.byref(DWMWCP_ROUND), ctypes.sizeof(DWMWCP_ROUND),
                )
            except Exception:
                pass
            self._card_styled = True
        except Exception:
            pass

    def _on_anim_tick(self, sender, args):
        import time
        state = self._anim_state
        card_form = getattr(self.card_window, "native", None)
        if state is None or card_form is None or card_form.IsDisposed:
            if self._anim_timer is not None:
                self._anim_timer.Stop()
            self._anim_state = None
            return
        now = time.monotonic()
        t = min(1.0, max(0.0, (now - state["start"]) / state["duration"]))
        if state["kind"] == "show":
            eased = 1.0 - (1.0 - t) ** 3  # cubic ease-out
            y = int(round(state["from_y"] + (state["to_y"] - state["from_y"]) * eased))
            card_form.Top = y
            card_form.Opacity = max(0.01, eased)
            if t >= 1.0:
                card_form.Top = state["to_y"]
                card_form.Opacity = 1.0
                self._anim_state = None
                self._anim_timer.Stop()
        else:
            eased = t * t  # quadratic ease-in
            y = int(round(state["from_y"] + (state["to_y"] - state["from_y"]) * eased))
            card_form.Top = y
            card_form.Opacity = max(0.0, 1.0 - eased)
            if t >= 1.0:
                self._anim_state = None
                self._anim_timer.Stop()
                self._finish_hide_card()

    def _show_card(self, anchor_x, anchor_y, *, pinned=False):
        card_form = getattr(self.card_window, "native", None)
        if card_form is None or card_form.IsDisposed:
            return
        try:
            import time
            from System.Drawing import Point
            from System.Windows.Forms import FormStartPosition, Screen
            area = Screen.FromPoint(Point(anchor_x, anchor_y)).WorkingArea
            w = int(card_form.Width)
            h = int(card_form.Height)
            x = max(int(area.Left) + 8, min(anchor_x - w // 2, int(area.Right) - w - 8))
            # Position directly ABOVE the icon (supports both bottom taskbar & Win11 overflow flyout).
            if anchor_y < int(area.Bottom):
                target_y = max(int(area.Top) + 8, anchor_y - h - 22)
            else:
                target_y = max(int(area.Top) + 8, int(area.Bottom) - h - 8)
            start_y = target_y + 18

            self._apply_card_window_chrome(card_form)
            card_form.StartPosition = FormStartPosition.Manual
            card_form.Opacity = 0.0
            card_form.Location = Point(x, start_y)
            if not card_form.Visible:
                card_form.Show()
            card_form.Location = Point(x, start_y)
            self._card_visible = True
            self._set_card_pinned(pinned)

            if self._anim_timer is not None:
                self._anim_state = {
                    "kind": "show",
                    "start": time.monotonic(),
                    "duration": 0.20,
                    "from_y": start_y,
                    "to_y": target_y,
                }
                self._anim_timer.Start()
            else:
                card_form.Location = Point(x, target_y)
                card_form.Opacity = 1.0
        except Exception:
            self._hide_card()

    def _finish_hide_card(self):
        card_form = getattr(self.card_window, "native", None)
        if card_form is not None and not card_form.IsDisposed:
            try:
                card_form.Hide()
                card_form.Opacity = 1.0
            except Exception:
                pass

    def _hide_card(self, *, animated=False):
        self._hover_started_at = None
        self._leave_started_at = None
        self._card_js_hover = False
        if self._hover_timer is not None and self._hover_timer.Enabled:
            self._hover_timer.Stop()
        was_visible = self._card_visible
        if not was_visible and not self._anim_state:
            return
        self._card_visible = self._card_pinned = False
        if was_visible:
            self._monitor_visibility_revision += 1
            self._publish_card_state()
        card_form = getattr(self.card_window, "native", None)
        if was_visible and animated and self._anim_timer is not None and card_form is not None and not card_form.IsDisposed:
            import time
            cur_y = int(card_form.Top)
            self._anim_state = {
                "kind": "hide",
                "start": time.monotonic(),
                "duration": 0.12,
                "from_y": cur_y,
                "to_y": cur_y + 12,
            }
            self._anim_timer.Start()
            return
        if self._anim_timer is not None and self._anim_timer.Enabled:
            self._anim_timer.Stop()
        self._anim_state = None
        self._finish_hide_card()

    def _open(self, tool):
        self._show()
        self._send({"type": "open", "tool": tool})

    def _exit(self):
        self.exiting = True
        try:
            self.form.Close()
        finally:
            self.exiting = False

    def _closing(self, sender, args):
        from System.Windows.Forms import CloseReason
        # Hiding keeps the in-memory drafts, a full exit discards them.
        if args.Cancel:
            return
        if self._hide_prompt_open:
            # A WinForms modal pumps messages. Ignore any reentrant close so
            # repeated gestures cannot hide or exit ahead of this decision.
            args.Cancel = True
            return
        if (not self.exiting and args.CloseReason == CloseReason.UserClosing
                and self.api._settings["CloseAction"] == "tray"):
            args.Cancel = True
            if not self._tray_can_hide():
                self._keep_visible_without_tray()
                return
            if self.api._draft_summary:
                self._hide_prompt_open = True
                try:
                    if not self._confirm_hide():
                        return
                except Exception:
                    self._show()
                    self._send({"type": "tray-error", "message": "无法确认收入托盘，窗口和草稿已保留。"})
                    return
                finally:
                    self._hide_prompt_open = False
                if not self._tray_can_hide():
                    self._keep_visible_without_tray()
                    return
            self.form.Hide()
            return
        from desktop.app.api import HelperCloseBlocked

        try:
            self.api._require_helper_close_ready()
            if not self._confirm_drafts():
                args.Cancel = True
                self._show()
                return
            closed = self.api._begin_close(self._confirm_exit)
        except HelperCloseBlocked as error:
            args.Cancel = True
            self._show()
            self._send({"type": "close-busy", "message": str(error)})
            return
        except Exception as error:
            args.Cancel = True
            self._show()
            self._send({"type": "close-busy", "message": "未退出，恢复失败。请核对当前计划。" + str(error)})
            return
        if not closed:
            args.Cancel = True
            if not self.api._can_close():
                self._send({"type": "close-busy", "message":
                            "电源操作仍在进行，窗口尚未退出。请等待操作完成后再次关闭。"})

    def _tray_can_hide(self):
        return bool(self.available and self.icon is not None and self.icon.Visible and self._shell_ready())

    def _keep_visible_without_tray(self):
        self._show()
        self._send({"type": "tray-error", "message":
                    "系统托盘不可用，窗口已保留。可在设置中改为关闭时退出。"})

    def _confirm_hide(self):
        from System.Windows.Forms import (DialogResult, MessageBox, MessageBoxButtons,
                                          MessageBoxDefaultButton, MessageBoxIcon)
        result = MessageBox.Show(
            self.form, "收入托盘后，这些修改会保留。是否隐藏窗口？",
            "未保存的修改", MessageBoxButtons.OKCancel, MessageBoxIcon.Information,
            MessageBoxDefaultButton.Button2)
        return result == DialogResult.OK

    def _confirm_drafts(self):
        from System.Windows.Forms import (DialogResult, MessageBox, MessageBoxButtons,
                                          MessageBoxDefaultButton, MessageBoxIcon)
        for summary in self.api._draft_summary:
            answer = MessageBox.Show(
                self.form, summary + "\n\n退出后这些修改将丢失。确认放弃并继续退出？",
                "未保存的修改", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2)
            if answer != DialogResult.OK:
                return False
        return True

    def _confirm_exit(self, unknown):
        from System.Windows.Forms import DialogResult, MessageBox, MessageBoxButtons, MessageBoxDefaultButton, MessageBoxIcon
        if unknown:
            answer = MessageBox.Show(
                self.form, "上次操作结果未确认，无法安全恢复。保留当前计划并退出？",
                "退出电源计划管理器", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2)
            return "keep" if answer == DialogResult.OK else None
        answer = MessageBox.Show(
            self.form, "自动切换仍在本轮中。是否按规则恢复后退出？\n\n"
            "是　按规则恢复后退出\n否　保留当前计划并退出\n取消　继续监测",
            "退出电源计划管理器", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Question,
            MessageBoxDefaultButton.Button3)
        return {DialogResult.Yes: "restore", DialogResult.No: "keep"}.get(answer)

    def _closed(self, sender, args):
        self.attached = self.available = False
        self._hide_card()
        if self._hover_timer is not None:
            try:
                self._hover_timer.Dispose()
            except Exception:
                pass
            self._hover_timer = None
        if self._anim_timer is not None:
            try:
                self._anim_timer.Dispose()
            except Exception:
                pass
            self._anim_timer = None
        card_form = getattr(self.card_window, "native", None)
        if card_form is not None and not card_form.IsDisposed:
            try:
                card_form.Close()
            except Exception:
                pass
        self._unsubscribe()
        if self.icon is not None:
            self.icon.Visible = False
            self.icon.Dispose()
        if self.menu is not None:
            self.menu.Dispose()

    def _add(self, label, callback=None):
        item = self.menu.Items.Add(label.replace("&", "&&"))
        if callback:
            item.Click += lambda sender, args: callback()
        else:
            item.Enabled = False
        return item

    def _populate(self, sender, args):
        from System.Windows.Forms import ToolStripSeparator
        self._hide_card()
        while self.menu.Items.Count:
            item = self.menu.Items[0]
            self.menu.Items.RemoveAt(0)
            item.Dispose()
        try:
            self.api._require_known_state()
            available = power_plans.list_plans()
        except Exception:
            self._add("计划状态未确认，请打开主窗口刷新")
        else:
            current = next(p["id"] for p in available if p["active"])
            for plan in available:
                def activate(identifier=plan["id"]):
                    self._send({"type": "activate", "plan": identifier, "expected": current})
                self._add(plan["name"], activate).Checked = plan["active"]
        self.menu.Items.Add(ToolStripSeparator())
        status = self.api._switcher.status()
        self._add(self.api._summary(status))
        if status["enabled"] and not self.api._unknown_state:
            if status["paused"]:
                self._add("继续监测", lambda: self._open("resume"))
            else:
                self._add("暂停自动切换", lambda: self._open("pause"))
        if status["engaged"] and not status["overridden"] and not self.api._unknown_state:
            self._add("现在恢复并跳过本轮", lambda: self._send(
                {"type": "restore-round", "round": status["round"]}))
        self.menu.Items.Add(ToolStripSeparator())
        self._add("设置", lambda: self._open("settings"))
        self._add("彻底退出", self._exit)
        args.Cancel = False
