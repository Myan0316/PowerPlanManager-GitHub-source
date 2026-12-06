from pathlib import Path

import webview

from desktop.api import PlanApi
from core.version import TITLE


def create_main_window(*, hidden=False):
    page = Path(__file__).resolve().parents[1] / "web" / "index.html"
    api = PlanApi()
    window = webview.create_window(
        TITLE, str(page), js_api=api,
        width=940, height=620, min_size=(420, 460), background_color="#f5f6f2", hidden=hidden,
    )
    window.events.closing += api._can_close
    return window


def run():
    create_main_window()
    webview.start(gui="edgechromium", localization={"global.quitConfirmation": "放弃未保存的设置并退出？"})
