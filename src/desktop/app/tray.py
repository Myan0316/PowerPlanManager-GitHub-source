"""WinForms notification icon hosted by the existing WebView2 UI thread."""

import json

from core.power import power_plans
from core.common.version import TITLE


class Tray:
    def __init__(self, window, api, *, instance=None):
        self.window = window
        self.api = api
        self.instance = instance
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
            self.menu = ContextMenuStrip()
            self.menu.Opening += self._populate
            self.icon = NotifyIcon()
            self.icon.Icon = self.form.Icon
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
        visible = (self.form.Visible and self.form.WindowState != FormWindowState.Minimized
                   and not self.locked and not self.suspended)
        if visible == self.visible:
            return
        self.visible = visible
        self.api._display_changed(visible)
        self._send({"type": "visibility", "visible": visible})

    def _show(self, *args):
        from System.Windows.Forms import FormWindowState
        self.form.Show()
        if self.form.WindowState == FormWindowState.Minimized:
            self.form.WindowState = FormWindowState.Normal
        self.form.Activate()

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
