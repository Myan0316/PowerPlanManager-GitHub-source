"""Observe the packaged tray on a normal desktop without writing power plans.

This is a diagnostic, never a replacement for desktop_acceptance.py.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

from desktop_cases import desktop_acceptance as desktop
import native_ci as native


def render_window(hwnd):
    """Ask the target HWND to render its contents, including WebView2."""
    import ctypes
    from ctypes import wintypes
    import struct
    import win32gui
    from PIL import Image

    render = ctypes.WinDLL("user32").PrintWindow
    render.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    render.restype = wintypes.BOOL
    read = ctypes.WinDLL("gdi32").GetDIBits
    read.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    read.restype = ctypes.c_int
    x, y, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - x, bottom - y
    if width <= 0 or height <= 0 or width * height > 32_000_000:
        raise native.Blocked("Unexpected window size.")
    handle = win32gui.GetWindowDC(hwnd)
    surface = bitmap = None
    try:
        surface = win32gui.CreateCompatibleDC(handle)
        bitmap = win32gui.CreateCompatibleBitmap(handle, width, height)
        previous = win32gui.SelectObject(surface, bitmap)
        try:
            if not render(int(hwnd), int(surface), 2):  # PW_RENDERFULLCONTENT
                raise native.Blocked("Windows could not render the test window.")
        finally:
            win32gui.SelectObject(surface, previous)
        data = ctypes.create_string_buffer(width * height * 4)
        info = ctypes.create_string_buffer(struct.pack(
            "<IiiHHIIiiII", 40, width, -height, 1, 32, 0, len(data), 0, 0, 0, 0))
        if read(int(surface), int(bitmap), 0, height, data, info, 0) != height:
            raise native.Blocked("Could not read the rendered test window.")
        return Image.frombytes("RGB", (width, height), data.raw, "raw", "BGRX")
    finally:
        if bitmap is not None:
            win32gui.DeleteObject(bitmap)
        if surface is not None:
            win32gui.DeleteDC(surface)
        win32gui.ReleaseDC(hwnd, handle)


def capture_workspaces(ui, run):
    """Optional evidence. Capture this process' own window only, never the desktop."""

    def save(name):
        ui.control("刷新", "Button", timeout=30)
        for _ in range(3):
            time.sleep(.35)
            if not ui.hwnd or ui.hwnd not in {
                    hwnd for hwnd, _ in ui.win.windows(ui.child.sample(), ui.title)}:
                raise native.Blocked("The expected application window is unavailable.")
            image = render_window(ui.hwnd)
            # A nonblank title bar alone does not establish a rendered page.
            page = image.crop((15, 55, image.width - 15, image.height - 15))
            if max(high - low for low, high in page.getextrema()) >= 32:
                image.save(run / (name + ".png"))
                return
        raise native.Blocked("The application window image is blank.")

    save("professional")
    ui.click("普通模式")
    ui.control("安静办公", "Button", prefix=True)
    ui.click("刷新")
    ui.control("安静办公", "Button", prefix=True, timeout=30)
    save("normal")
    ui.click("专业模式")
    ui.control("高级设置", "Button")
    ui.record["workspace_images"] = ["professional.png", "normal.png"]


def probe_snap(ui):
    """Observe Win+Z on the isolated fixed-size window, without selecting any zone."""
    import win32api
    import win32con
    import win32gui
    from pywinauto.keyboard import send_keys

    def visible_windows():
        handles = set()

        def add_visible(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                handles.add(hwnd)
            return True

        win32gui.EnumWindows(add_visible, None)
        return handles

    if sys.getwindowsversion().build < 22000:
        raise native.Blocked("Win+Z observation requires Windows 11.")
    ui.window.set_focus()
    ui.control("刷新", "Button")
    hwnd = ui.hwnd
    if not hwnd or hwnd not in {h for h, _ in ui.win.windows(ui.child.sample(), ui.title)}:
        raise native.Blocked("Main window ownership changed.")
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    initial = win32gui.GetWindowRect(hwnd)
    before = visible_windows()
    modifiers = (win32con.VK_SHIFT, win32con.VK_CONTROL, win32con.VK_MENU,
                 win32con.VK_LWIN, win32con.VK_RWIN, win32con.VK_LBUTTON, win32con.VK_RBUTTON)
    if win32gui.GetForegroundWindow() != hwnd or any(win32api.GetAsyncKeyState(v) & 0x8000 for v in modifiers):
        raise native.Blocked("Foreground or keyboard is in use. Win+Z skipped.")
    send_keys("{VK_LWIN down}z{VK_LWIN up}", vk_packet=False)
    time.sleep(1)
    # Record only aggregate observations. A separate shell surface alone does
    # not establish that layout selection/resize/restore is supported.
    ui.record["snap"] = {
        "windows_build": sys.getwindowsversion().build,
        "maximize_box": bool(style & win32con.WS_MAXIMIZEBOX),
        "size_box": bool(style & win32con.WS_THICKFRAME),
        "win_z_sent": True,
        "app_kept_foreground": win32gui.GetForegroundWindow() == hwnd,
        "new_visible_window_count": len(visible_windows() - before),
        "geometry_unchanged": win32gui.GetWindowRect(hwnd) == initial,
        "native_zone_selected": False,
    }
    ui.window.set_focus()


def open_settings_for_probe(ui, environment, draft_close):
    """Use only the isolated profile's general settings; do not touch plans or rules."""
    ui.click("常规")
    control = ui.control("关闭窗口时", "ComboBox")
    if draft_close:
        choice = "收入托盘" if draft_close == "tray" else "退出程序"
        if control.selected_text() != choice:
            ui.select("关闭窗口时", choice)
            desktop.wait_for(lambda: ui.text_present("已保存。"), "saved close action", child=ui.child)
    path = Path(environment["LOCALAPPDATA"]) / "PowerPlanManager" / "settings.json"
    if path.is_file():
        config = json.loads(path.read_text(encoding="utf-8"))
        if (config["AutoSwitch"]["Enabled"] is not False or
                (draft_close and config["CloseAction"] != draft_close)):
            raise native.Blocked("The disposable profile did not retain the verified close-only configuration.")
    elif draft_close == "tray":
        raise native.Blocked("Tray close action was not saved to the disposable profile.")
    ui.control("完成", "Button")
    ui.record["settings_opened_from_tray"] = True
    ui.click("完成")
    ui.control("高级设置", "Button")


def observe(archive, expected, output, draft_close, capture_home=False, check_snap=False):
    report = {"diagnostic_only": True, "acceptance_pass": False, "status": "BLOCKED",
              "draft_close": draft_close}
    run = Path(tempfile.mkdtemp(prefix="tray-probe-", dir=output))
    child = ui = before = None
    try:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != expected.lower():
            raise ValueError("Expected ZIP SHA-256 does not match.")
        win = native.Win32()
        token = win.process_token()
        user = token["_user_sid"]
        if not native.medium_gate(token, user) or not win.desktop_state()["interactive_window_station"]:
            raise native.Blocked("Requires an ordinary interactive Medium desktop.")
        report["token"] = native.public_token(token, user)
        exe, build, actual = native.extract_archive(archive, run)
        if actual != digest:
            raise ValueError("ZIP changed during extraction.")
        report.update(zip_sha256=actual, version=build["version"])
        sys.path.insert(0, str(desktop.ROOT / "src"))
        from core.common.version import TITLE, VERSION
        if build["version"] != VERSION:
            raise native.Blocked("Use the probe for the same product version.")
        before = native.power_state()
        environment = native.isolated_environment(run / "profile")
        child = native.Child(win, None, user, [str(exe)], environment, run, inherit_token=True)
        report["instance"] = child.record
        ui = desktop.DesktopUI(win, child, exe, TITLE, report, run)
        ui.ready()
        if capture_home:
            capture_workspaces(ui, run)
        if check_snap:
            probe_snap(ui)
        ui.notification_area_diagnostic("before_lookup")
        menu = ui.open_tray_menu()
        report["tray_icon_observed"] = True
        report["owned_menu_observed"] = True
        ui.invoke(menu["设置"])
        # UIA Invoke can return before the native popup releases input.
        # Do not type or post SC_CLOSE while it still owns the interaction.
        desktop.wait_for(lambda: win.user.IsWindowVisible(ui.hwnd)
                         and all(w.element_info.handle == ui.hwnd for w in ui.owned_windows()),
                         "main window restored without a tray popup", child=child)
        open_settings_for_probe(ui, environment, draft_close)
        if draft_close:
            ui.exercise_workspace_tools()
            ui.exercise_close({"close": draft_close}, 1)
            start = ui.exit_started
        else:
            start = time.monotonic()
            ui.close_request()
            if child.wait(10) != 0 or not child.clean_naturally(start):
                raise AssertionError("Application did not exit naturally.")
            ui.verify_tray_icon_removed(start)
        if desktop.packaged_processes(win, exe) or time.monotonic() - start > 10:
            raise AssertionError("Packaged process or icon cleanup exceeded ten seconds.")
        report["status"] = "OBSERVED"
    except Exception as error:
        report.update(status="BLOCKED" if isinstance(error, native.Blocked) else "FAILED",
                      error_type=type(error).__name__, error=str(error))
        if ui and child and not child.exited() and ui.window is not None:
            try:
                report["visible_markers"] = [label for label in (
                    "已有操作正在进行", "正在处理", "创建独立计划", "请先完成当前操作",
                    "无法确认", "请刷新", "手动填写", "未保存的设置", "使用精确秒数")
                    if ui.text_present(label)]
                report["controls"] = ui.diagnostic_tree()
            except Exception as diagnostic:
                report["diagnostic_error_type"] = type(diagnostic).__name__
    finally:
        try:
            if child:
                try:
                    if ui and ui.hwnd and not child.exited() and ui.hwnd in {
                            hwnd for hwnd, _ in win.windows(child.sample(), TITLE)}:
                        ui.close_request()
                        child.wait(10)
                        child.clean_naturally()
                finally:
                    child.close()
        except Exception as error:
            report.update(status="FAILED", cleanup_error_type=type(error).__name__)
        try:
            if before is not None:
                report["power_state_unchanged"] = native.power_state() == before
                if not report["power_state_unchanged"] or (child and child.record.get("forced_cleanup")):
                    report["status"] = "FAILED"
        except Exception as error:
            report.update(status="FAILED", power_check_error_type=type(error).__name__)
        finally:
            native.save(run / "packaged-tray.json", report, run)
    print(run.name, report["status"])
    return {"OBSERVED": 0, "BLOCKED": 2, "FAILED": 1}[report["status"]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--draft-close", choices=("exit", "tray"))
    parser.add_argument("--capture-home", action="store_true",
                        help="Save both app views locally. Images can contain local plan names.")
    parser.add_argument("--check-snap", action="store_true",
                        help="Observe Win+Z on the foreground test instance without applying a layout.")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(desktop.ROOT) or desktop.ROOT.is_relative_to(output):
        parser.error("Use a separate evidence directory outside the repository.")
    output.mkdir(parents=True, exist_ok=True)
    sys.exit(observe(args.zip.resolve(strict=True), args.expected_sha256, output, args.draft_close,
                     args.capture_home, args.check_snap))
