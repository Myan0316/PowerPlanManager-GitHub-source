from pathlib import Path

import webview

from desktop.api import PlanApi
from desktop.tray import Tray
from core.version import TITLE
from core.appearance import WINDOW_SIZES, read_appearance


def apply_window_size(window, size):
    from System import Action
    from System.Windows.Forms import FormWindowState, Screen

    width, height = WINDOW_SIZES[size]
    form = window.native

    def resize():
        form.WindowState = FormWindowState.Normal
        area = Screen.FromControl(form).WorkingArea
        scale = form.DeviceDpi / 96
        w = min(round(width * scale), area.Width)
        h = min(round(height * scale), area.Height)
        x = max(area.Left, min(form.Left + (form.Width - w) // 2, area.Right - w))
        y = max(area.Top, min(form.Top + (form.Height - h) // 2, area.Bottom - h))
        form.SetBounds(x, y, w, h)

    form.Invoke(Action(resize))


def create_main_window(*, hidden=False, api=None):
    page = Path(__file__).resolve().parents[1] / "web" / "index.html"
    api = api or PlanApi()
    size = read_appearance().get("WindowSize", "Standard")
    width, height = WINDOW_SIZES[size]
    window = webview.create_window(
        TITLE, str(page), js_api=api,
        width=width, height=height, resizable=False, min_size=(420, 460),
        background_color="#f4f6fa", hidden=hidden,
    )
    window.events.closing += api._can_close
    if not hidden:
        window.events.shown += lambda: apply_window_size(window, size)
        api._tray = Tray(window, api)
        window.events.loaded += api._tray.start
    return window


def run():
    api = PlanApi()
    create_main_window(api=api)
    try:
        webview.start(gui="edgechromium", localization={"global.quitConfirmation": "有未保存的设置，确认关闭窗口？"})
    finally:
        api._shutdown()
