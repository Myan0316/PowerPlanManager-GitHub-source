from pathlib import Path
from time import perf_counter

import webview

from desktop.app.tray import Tray
from core.common.version import TITLE


def create_main_window(*, api, hidden=False, instance=None):
    web_dir = Path(__file__).resolve().parents[2] / "web"
    page = web_dir / "index.html"
    api._allow_background = not hidden  # Also supports explicit inert test-only bridges.
    window = webview.create_window(
        TITLE, str(page), js_api=api,
        width=1020, height=660, resizable=True, min_size=(420, 460), background_color="#121418", hidden=hidden,
    )
    window.events.closing += api._can_close
    if not hidden:
        card_window = None
        tray_card_page = web_dir / "tray-card.html"
        if tray_card_page.is_file():
            try:
                card_window = webview.create_window(
                    "托盘监控", str(tray_card_page), js_api=api,
                    width=348, height=440, frameless=True, on_top=True, focus=False,
                    resizable=False, background_color="#1a1d23", hidden=True,
                )
            except Exception:
                card_window = None
        api._tray = Tray(window, api, instance=instance, card_window=card_window)
        window.events.loaded += api._tray.start
    return window


def run(*, instance=None, started=None, timings=None):
    if started is None:
        started = perf_counter()
    # Claim before constructing a live PlanApi, for both manual and login
    # launches. Only cooperating builds in this Windows session share it.
    # The helper is a bound child of a writer, not a second desktop writer.
    from desktop.rules.rule_owner_enrollment import release_admitted
    from desktop.rules.rule_runtime_ports import DesktopWriterLease

    owned_v2 = release_admitted()
    try:
        lease = DesktopWriterLease.acquire(machine_wide=True) if owned_v2 else DesktopWriterLease.acquire()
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
        from desktop.app.api import PlanApi

        api = PlanApi()
        api._session_writer_lease = lease
        if owned_v2:
            api._connect_owned_rule_setup()
        api._startup.update(timings or {})
        mark("imports")
        window = create_main_window(api=api, instance=instance)
        api._start_realtime_monitor()
        window.events.shown += lambda: mark("shown")
        window.events.loaded += lambda: mark("loaded")
        webview.start(gui="edgechromium", localization={"global.quitConfirmation": "有未保存的设置，确认关闭窗口？"})
    finally:
        drained = api is None or api._shutdown() is True
        if not drained:
            # Do not transfer ownership while this process has not verified
            # its writer drain. This does not prove child exit after a crash.
            raise RuntimeError("自动规则或 Windows 授权进程尚未确认停止，写入租约将保留到本进程退出。")
        lease.close_after_shutdown()
