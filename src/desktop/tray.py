"""WinForms notification icon hosted by the existing WebView2 UI thread."""

import json

from core import power_plans
from core.version import TITLE


class Tray:
    def __init__(self, window, api):
        self.window = window
        self.api = api
        self.icon = None
        self.exiting = False
        self.visible = None

    def start(self):
        # pywebview has initialised pythonnet and the form by the loaded event.
        from System import Action
        self.form = self.window.native
        self.form.Invoke(Action(self._install))

    def _install(self):
        if self.icon is not None or self.form.IsDisposed:
            return
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon
        self.menu = ContextMenuStrip()
        self.menu.Opening += self._populate
        self.icon = NotifyIcon()
        self.icon.Icon = self.form.Icon
        self.icon.Text = TITLE
        self.icon.ContextMenuStrip = self.menu
        self.icon.DoubleClick += self._show
        self.form.FormClosing += self._closing
        self.form.FormClosed += self._closed
        self.form.VisibleChanged += self._visibility
        self.form.Resize += self._visibility
        self.icon.Visible = True
        self.api._configure()

    def _send(self, event):
        if not self.form.IsDisposed:
            payload = json.dumps(event, ensure_ascii=True)
            self.form.browser.webview.ExecuteScriptAsync(f"window.desktopEvent?.({payload})")

    def post(self, event):
        from System import Action
        if self.icon and not self.form.IsDisposed:
            self.form.BeginInvoke(Action(lambda: self._send(event)))

    def _visibility(self, sender, args):
        from System.Windows.Forms import FormWindowState
        visible = self.form.Visible and self.form.WindowState != FormWindowState.Minimized
        if visible == self.visible:
            return
        self.visible = visible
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
        # pywebview asks about drafts after its first closing callback. A
        # background operation may have started while that dialog was open.
        if args.Cancel:
            return
        if (not self.exiting and args.CloseReason == CloseReason.UserClosing
                and self.api._settings["CloseAction"] == "tray"):
            args.Cancel = True
            self.form.Hide()
            return
        if not self.api._begin_close():
            args.Cancel = True
            self._send({"type": "close-busy", "message":
                        "电源操作仍在进行，窗口尚未退出。请等待操作完成后再次关闭。"})

    def _closed(self, sender, args):
        self.icon.Visible = False
        self.icon.Dispose()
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
        self._add("显示主窗口", self._show)
        self.menu.Items.Add(ToolStripSeparator())
        try:
            self.api._require_known_state()
            available = power_plans.list_plans()
        except Exception:
            self._add("计划状态未确认，请打开主窗口刷新")
        else:
            for plan in available:
                def activate(identifier=plan["id"]):
                    self._send({"type": "activate", "plan": identifier})
                self._add(plan["name"], activate).Checked = plan["active"]
        self.menu.Items.Add(ToolStripSeparator())
        self._add("从预设创建", lambda: self._open("preset"))
        self._add("待机体检", lambda: self._open("diagnostics"))
        label = "自动切换已暂停" if self.api._switcher.status()["paused"] else "自动切换与托盘"
        self._add(label, lambda: self._open("behavior"))
        self._add("彻底退出", self._exit)
        args.Cancel = False
