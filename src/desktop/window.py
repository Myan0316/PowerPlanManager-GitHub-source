from pathlib import Path
from time import perf_counter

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


def run(*, instance=None, started=None, timings=None):
    if started is None:
        started = perf_counter()
    api = PlanApi()
    api._startup.update(timings or {})

    def mark(name):
        api._startup.setdefault(name, round((perf_counter() - started) * 1000, 1))

    mark("imports")
    window = create_main_window(api=api, instance=instance)
    window.events.shown += lambda: mark("shown")
    window.events.loaded += lambda: mark("loaded")
    try:
        webview.start(gui="edgechromium", localization={"global.quitConfirmation": "有未保存的设置，确认关闭窗口？"})
    finally:
        api._shutdown()
