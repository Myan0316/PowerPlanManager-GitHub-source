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


def run(*, instance=None, started=None, timings=None, require_writer_lease=False):
    if started is None:
        started = perf_counter()
    lease = None
    if require_writer_lease:
        # This lifetime claim only excludes other opt-in launches in the
        # Windows session. A default launch with another profile or an older
        # binary may coexist. It is not global power-write authority, does
        # not arm the multi-rule driver, and is not a recovery journal.
        from desktop.rule_runtime_ports import DesktopWriterLease

        try:
            lease = DesktopWriterLease.acquire()
        except OSError as error:
            raise RuntimeError("无法确认写入租约，未启动此实例或自动规则。") from error
        if lease is None:
            raise RuntimeError("当前 Windows 会话已有电源计划管理器持有写入租约。请先退出那个实例；本次未启动。")

    api = None

    def mark(name):
        api._startup.setdefault(name, round((perf_counter() - started) * 1000, 1))

    try:
        # PlanApi can configure its switcher here, but cannot start its worker
        # until a visible window completes its first authoritative plan read.
        api = PlanApi()
        api._session_writer_lease = lease
        api._startup.update(timings or {})
        mark("imports")
        window = create_main_window(api=api, instance=instance)
        window.events.shown += lambda: mark("shown")
        window.events.loaded += lambda: mark("loaded")
        webview.start(gui="edgechromium", localization={"global.quitConfirmation": "有未保存的设置，确认关闭窗口？"})
    finally:
        drained = api is None or api._shutdown() is True
        if lease is not None:
            if not drained:
                # Keep the OS handle until process exit. Never hand ownership
                # to another instance while this one still has a worker.
                raise RuntimeError("自动规则尚未完全停止，写入租约将保留到进程退出。")
            lease.close_after_shutdown()
