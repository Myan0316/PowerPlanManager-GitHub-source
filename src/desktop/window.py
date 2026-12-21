from pathlib import Path

import webview

from desktop.api import PlanApi
from desktop.tray import Tray
from core.version import TITLE


def create_main_window(*, hidden=False, api=None, instance=None):
    page = Path(__file__).resolve().parents[1] / "web" / "index.html"
    api = api or PlanApi()
    api._allow_background = not hidden  # The hidden, read-only smoke window never scans.
    window = webview.create_window(
        TITLE, str(page), js_api=api,
        width=940, height=620, resizable=True, min_size=(420, 460), background_color="#f4f6fa", hidden=hidden,
    )
    window.events.closing += api._can_close
    if not hidden:
        api._tray = Tray(window, api, instance=instance)
        window.events.loaded += api._tray.start
    return window


def run(*, instance=None):
    api = PlanApi()
    create_main_window(api=api, instance=instance)
    try:
        webview.start(gui="edgechromium", localization={"global.quitConfirmation": "有未保存的设置，确认关闭窗口？"})
    finally:
        api._shutdown()
