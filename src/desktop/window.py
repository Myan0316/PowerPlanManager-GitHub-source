from pathlib import Path

import webview

from desktop.api import PlanApi
from desktop.placement import Placement
from desktop.tray import Tray
from core.version import TITLE
from core.appearance import WINDOW_SIZES, read_appearance


def create_main_window(*, hidden=False, api=None):
    page = Path(__file__).resolve().parents[1] / "web" / "index.html"
    api = api or PlanApi()
    prefs = read_appearance()
    size = prefs.get("WindowSize", "Standard")
    width, height = WINDOW_SIZES[size]
    window = webview.create_window(
        TITLE, str(page), js_api=api,
        width=width, height=height, resizable=False, min_size=(360, 320),
        background_color="#f4f6fa", hidden=hidden,
    )
    window.events.closing += api._can_close
    if not hidden:
        api._placement = Placement(window, prefs, api._appearance_lock)
        window.events.shown += api._placement.install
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
