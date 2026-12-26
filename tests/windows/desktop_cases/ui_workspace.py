"""Read-only desktop acceptance of real plan previews and native window resizing.

Use the packaged app's build environment. The two launches share a disposable
LOCALAPPDATA. All plan writes, file dialogs and automatic switching are blocked.
No process list, plan names, monitor identifiers or pictures of the desktop
are recorded. The controls drive the actual Python <-> WebView2 bridge.
"""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native

ROOT = Path(__file__).resolve().parents[3]


def launch(directory, second):
    if not Path(os.environ["LOCALAPPDATA"]).resolve().is_relative_to(directory):
        raise RuntimeError("A disposable profile is required.")
    sys.path.insert(0, str(ROOT / "src"))
    import webview
    from core.common import appearance
    from desktop.app.api import PlanApi
    from desktop.app.window import create_main_window

    def reject(*args, **kwargs):
        raise AssertionError("Desktop acceptance is read only.")

    class PreviewApi(PlanApi):
        activate = plan_file = save_behavior = apply_scenario = restore_previous = switch_control = reject

        def operation(self, action, values):
            if action not in {"appearance", "snapshot", "presets", "previewPreset"}:
                reject()
            return super().operation(action, values)

    api = PreviewApi()
    if api._settings["AutoSwitch"]["Enabled"]:
        raise RuntimeError("Unexpected enabled rule.")
    window = create_main_window(api=api)
    report = {"ok": False, "windows": [], "previews": {}}
    output = directory / ("restart.json" if second else "first.json")

    def js(code):
        return window.evaluate_js(code)

    def wait(code, timeout=30):
        end = time.monotonic() + timeout
        while not js(code):
            if time.monotonic() >= end:
                raise TimeoutError("WebView2 timeout: " + code)
            time.sleep(.06)

    def inspect():
        from System import Action
        from System.Windows.Forms import Screen
        result = {}

        def collect():
            f = window.native
            area = Screen.FromControl(f).WorkingArea
            result.update(dpi=int(f.DeviceDpi), maximize=bool(f.MaximizeBox),
                          style=str(f.FormBorderStyle), minimize=bool(f.MinimizeBox),
                          area=[area.Left, area.Top, area.Width, area.Height],
                          outer=[f.Left, f.Top, f.Width, f.Height])

        window.native.Invoke(Action(collect))
        return result

    def verify(name):
        time.sleep(.2)
        frame = inspect()
        frame["name"] = name
        frame["view"] = js("""(() => {
          const visible = n => n && n.getClientRects().length;
          const errors = [];
          for (const item of document.querySelectorAll(
            'header button, #current button, #automation button, [data-preset], #apply-preview, .plan-actions button, .tools button')) {
            if (!visible(item)) continue;
            const r=item.getBoundingClientRect();
            if (r.left < -1 || r.top < 0 || r.right > innerWidth+1 || r.bottom > innerHeight+1 ||
                !item.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2))) {
              errors.push(item.id || item.dataset.preset || item.dataset.tool);
            }
          }
          return {width:innerWidth, height:innerHeight, dpr:devicePixelRatio,
                  mode:document.documentElement.dataset.mode, errors,
                  fits:document.body.scrollHeight<=innerHeight+1 && document.body.scrollWidth<=innerWidth+1};
        })()""")
        report["windows"].append(frame)
        assert frame["view"]["fits"] and not frame["view"]["errors"], frame
        assert frame["style"] == "Sizable" and frame["maximize"] and frame["minimize"], frame
        return frame

    def run():
        try:
            wait("document.querySelector('#plans').dataset.status === 'ready' && !working && !busy")
            report["renderer"] = webview.guilib.renderer
            if second:
                frame = verify("relaunch")
                assert frame["view"]["mode"] == "pro"
                saved = appearance.read_appearance()
                assert saved["Workspace"] == "pro"
                report["remembered"] = True
            else:
                frame = verify("first")
                assert frame["view"]["mode"] == "normal"
                # The native focus hint must not consume the operation lock
                # needed by the refresh button or a menu command on return.
                for action in ("el('refresh').click()", "desktopEvent({type:'open',tool:'preset'})"):
                    js("window.dispatchEvent(new Event('focus')); " + action + "; void 0")
                    wait("!working && !busy")
                    assert js("planStatus==='ready' && !el('verify').getClientRects().length")
                assert js("""Array.from(el('panel-body').querySelectorAll('button')).some(
                    b=>b.textContent==='创建独立计划' && !b.disabled && b.getClientRects().length)"""), js(
                        "el('panel-message').textContent")
                js("el('close-panel').click()")
                wait("!el('panel').open")
                report["focusRefreshAndPreset"] = True
                for key in ("quiet", "performance", "overnight", "battery"):
                    js(f"document.querySelector('[data-preset={key}]').click()")
                    if key == "battery" and js("document.querySelector('[data-preset=battery]').disabled"):
                        assert js("document.querySelector('[data-preset=battery]').textContent.includes('此设备没有可用电池')")
                        report["previews"][key] = {"available": False, "options": False,
                                                   "supported": True, "missingBattery": True}
                        continue
                    wait("!el('scenario-preview').hidden && !el('preview-impact').textContent.includes('正在核对')")
                    report["previews"][key] = js("""({
                      available: !el("apply-preview").disabled, options: !!el("scenario-choice"),
                      supported: !el("preview-impact").textContent.includes("无法预览"),
                      missingBattery: el("preview-impact").textContent.includes("未检测到电池")
                    })""")
                    assert report["previews"][key]["supported"]
                    js("el('cancel-preview').click()")
                    assert js("document.activeElement.dataset.preset") == key
                for mode in ("normal", "pro"):
                    js(f"document.querySelector('#mode-{mode}').click()")
                    for width, height in ((800, 560), (940, 620)):
                        window.resize(width, height)
                        frame = verify(f"{mode}-{width}")
                        assert frame["view"]["mode"] == mode
                        assert abs(frame["outer"][2] * 96 / frame["dpi"] - width) <= 2, frame
                    window.maximize()
                    assert verify("maximize")["view"]["mode"] == mode
                    window.restore()
                    assert verify("restore")["outer"][2:] == frame["outer"][2:]
            report["ok"] = True
        except Exception:
            report["error"] = traceback.format_exc()
        finally:
            output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            window.destroy()

    watchdog = threading.Timer(210, lambda: os._exit(124))
    watchdog.daemon = True
    watchdog.start()
    try:
        webview.start(run, gui="edgechromium")
    finally:
        watchdog.cancel()
        api._shutdown()
    return 0 if report["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--launch", choices=("first", "restart"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    destination = args.output_dir.resolve()
    if destination.is_relative_to(ROOT):
        parser.error("Use an external evidence directory.")
    if args.launch:
        return launch(destination, args.launch == "restart")
    destination.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(dir=destination, prefix="placement-"))
    win = native.Win32()
    user = win.process_token()["_user_sid"]
    before = native.power_state()
    for phase in ("first", "restart"):
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--output-dir",
                   str(run_dir), "--launch", phase]
        child = native.Child(win, None, user, command, native.isolated_environment(run_dir / "profile"),
                             run_dir, inherit_token=True)
        try:
            code = child.wait(230)
            report = json.loads((run_dir / (phase + ".json")).read_text(encoding="utf-8"))
            print(phase, "ok", report["ok"], "frames", len(report["windows"]),
                  report.get("error", ""), flush=True)
            if code or not report["ok"] or not child.clean_naturally():
                raise RuntimeError("Native workspace verification failed. See " + str(run_dir))
        finally:
            child.close()
    if before != native.power_state():
        raise RuntimeError("The power state changed outside this read-only test.")
    print("Unchanged power state. Evidence:", run_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
