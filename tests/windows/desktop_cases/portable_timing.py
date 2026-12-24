"""Read-only UIA timing of an isolated portable ZIP. Run on an idle Medium desktop."""
import argparse
from pathlib import Path
import tempfile
import time

from pywinauto import Desktop

import sys

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop_cases import desktop_acceptance as desktop
import native_ci as native
from packaged_tray_probe import render_window
from desktop_cases.resource_soak import Journal, ResourceAPI, ResourceSampler


def measure(archive, output, tray):
    win = native.Win32()
    user = win.process_token()["_user_sid"]
    run = Path(tempfile.mkdtemp(prefix="timing-", dir=output))
    exe, build, digest = native.extract_archive(archive, run)
    env = native.isolated_environment(run / "profile")
    if tray:
        settings = Path(env["LOCALAPPDATA"]) / "PowerPlanManager" / "settings.json"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text('{"CloseAction":"tray"}', encoding="utf-8")
    shell = Desktop(backend="uia")
    before = native.power_state()
    record = {"sha256": digest, "version": build["version"], "observer": "UIA"}
    title = "电源计划管理器 v" + build["version"]
    start = time.perf_counter()
    child = native.Child(win, None, user, [str(exe)], env, run, inherit_token=True)
    try:
        ui = desktop.DesktopUI(win, child, exe, title, record, run)
        ui.hwnd, _ = desktop.wait_for(lambda: next(iter(win.windows([child.pid], title)), None),
                                      "visible window", 45, child)
        record["visible_ms"] = round((time.perf_counter() - start) * 1000)
        def painted():
            frame = render_window(ui.hwnd)
            page = frame.crop((20, 80, frame.width - 20, frame.height - 24))
            return max(high - low for low, high in page.getextrema()) >= 64

        desktop.wait_for(painted, "nonblank workspace", child=child)
        record["first_content_observed_ms"] = round((time.perf_counter() - start) * 1000)
        ui.window = shell.window(handle=ui.hwnd).wrapper_object()
        desktop.wait_for(lambda: ui.matches("专业模式", "Button"), "rendered shell", child=child)
        record["shell_observed_ms"] = round((time.perf_counter() - start) * 1000)
        mode = ui.control("专业模式", "Button")
        ui.control("清凉静音", "Button", prefix=True)
        record["interactive_ms"] = round((time.perf_counter() - start) * 1000)
        ui.invoke(mode)
        ui.click("电源计划")
        for index in range(2):
            edit = ui.control("关闭屏幕", "Button")
            started = time.perf_counter()
            ui.invoke(edit)
            ui.control("接通电源值", ("Spinner", "Edit", "ComboBox"))
            record[f"editor_{index + 1}_ms"] = round((time.perf_counter() - started) * 1000)
            ui.close_panel()
            ui.control("高级设置", "Button")
        ui.click("普通模式")
        ui.control("清凉静音", "Button", prefix=True)
        time.sleep(1)
        print(run.name, record, flush=True)
        ui.close_request()
        if tray:
            desktop.wait_for(lambda: not win.user.IsWindowVisible(ui.hwnd), "tray", child=child)
            api = ResourceAPI()
            journal = Journal(run / "resources.jsonl")
            sampler = ResourceSampler(api, child, journal)
            try:
                time.sleep(60)
                samples = []
                for i in range(11):
                    if i:
                        time.sleep(30)
                    if win.user.IsWindowVisible(ui.hwnd):
                        raise AssertionError("Left tray during idle sample")
                    samples.append(sampler.sample(api.clock(), i * 30, "tray", False, i)["job"])
                record["tray"] = samples
            finally:
                sampler.close()
                journal.close()
            ui.tray_action("彻底退出")
        if child.wait(10) != 0 or not child.clean_naturally():
            raise AssertionError("Test instance did not exit cleanly")
    finally:
        child.close()
        record["natural_cleanup"] = child.record["natural_cleanup"]
        record["power_unchanged"] = before == native.power_state()
        native.save(run / "timing.json", record, run)
    if not record["power_unchanged"]:
        raise AssertionError("Power state changed during measurement")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tray", action="store_true")
    args = parser.parse_args()
    measure(args.zip.resolve(), args.output.resolve(), args.tray)
