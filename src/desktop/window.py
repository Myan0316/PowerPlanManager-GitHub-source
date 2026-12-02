from pathlib import Path

import webview

from desktop.api import PlanApi


def run():
    page = Path(__file__).resolve().parents[1] / "web" / "index.html"
    api = PlanApi()
    window = webview.create_window(
        "电源计划管理器 · Python 预览版", str(page), js_api=api,
        width=940, height=620, min_size=(420, 460), background_color="#f5f6f2",
    )
    window.events.closing += api._can_close
    webview.start(gui="edgechromium", localization={"global.quitConfirmation": "放弃未保存的设置并退出？"})
