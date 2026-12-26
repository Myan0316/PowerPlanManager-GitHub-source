"""Exercise two full UI journeys through WebView2, the bridge and business logic.

Uses the unit tests' in-memory Windows boundary and a deterministic clock. No
real power operations, process enumeration, file pickers or elevation prompts.
Only a disposable user profile and a JSON result outside the repository.
"""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/python"))
import support  # also places src on sys.path

import webview
from core.common import app_settings
from core.platform import elevation
from core.monitoring import hardware
from core.power import power_plans
from core.platform import privileged
from core.scheduling import processes
from core.platform import system
from desktop.app.api import PlanApi
from desktop.app.window import create_main_window


class TestBridge(PlanApi):
    def plan_file(self, *args):
        raise AssertionError("No system dialogs in this test.")

    def control_panel(self):
        raise AssertionError("No system dialogs in this test.")

    def operation(self, action, values):
        if action not in {"appearance", "snapshot", "save", "previewPreset", "presets", "createPreset"}:
            raise AssertionError("Unexpected bridge action.")
        return super().operation(action, values)


def exercise(report, stack):
    windows = support.MockPowerCfg(with_idle_sleep=True)
    windows.plans[support.PLAN_A]["name"] = "日常"
    waiting = set()
    now = [0]
    for obj, name, value in (
            (system, "powercfg", windows),
            (power_plans, "_read_plan_name", windows.native_plan_name),
            (power_plans, "read_timeouts", lambda identifier: {"display": {
                key: windows.plans[identifier][key] for key in ("ac", "dc")}}),
            (elevation, "is_process_elevated", lambda: False),
            (privileged.WriteSession, "_start_remote", Mock(side_effect=AssertionError("No elevation"))),
            (hardware, "Monitor", Mock()), (hardware, "battery_present", lambda: False),
            (processes, "desktop_apps", lambda: [{"name": "game.exe", "title": "游戏"}]),
            (processes, "process_names", lambda: set(waiting))):
        stack.enter_context(patch.object(obj, name, value))
    api = TestBridge()
    switch = api._switcher
    # Manual ticks only. A real background thread could race the fake timeline.
    switch.start = Mock()
    switch._clock = lambda: now[0]
    window = create_main_window(hidden=True, api=api)
    js = window.evaluate_js

    def wait(condition):
        end = time.monotonic() + 12
        while not js(condition):
            if time.monotonic() > end:
                raise AssertionError("Timeout: " + condition + "\n" + js(
                    "[el('message').textContent,el('panel-message').textContent].join(' ')"))
            time.sleep(.05)

    def click(selector):
        query = "document.querySelector(" + json.dumps(selector) + ")"
        wait("!!" + query + " && !" + query + ".disabled && !working && !busy")
        js(query + ".click()")
        wait("!working && !busy")

    def set_value(selector, value):
        js("""(() => { const n=document.querySelector(%s);
          n.value=%s; n.dispatchEvent(new Event('input',{bubbles:true}));
          n.dispatchEvent(new Event('change',{bubbles:true})); })()""" %
           (json.dumps(selector), json.dumps(value)))

    def tick(names):
        now[0] += 4
        waiting.clear()
        waiting.update(names)
        switch.tick()
        click("#refresh")
        wait("el('plans').dataset.status==='ready'")
        assert js("el('active-plan').textContent") == windows.plans[windows.active]["name"]
        assert js("el('rule-summary').textContent") == api.home_status()["summary"]

    def run():
        try:
            wait("el('plans').dataset.status==='ready' && !busy")
            js("window.confirm=()=>true")
            assert js("document.documentElement.dataset.mode") == "normal"
            click("[data-preset=overnight]")
            wait("!!el('preview-impact').querySelector('select')")
            click("#cancel-preview")
            assert not windows.writes()
            click("[data-preset=overnight]")
            wait("!!el('preview-impact').querySelector('select')")
            set_value("#preview-impact select", support.PLAN_A)
            click("#apply-preview")
            enabled = windows.active
            assert enabled != support.PLAN_A
            assert windows.plans[enabled]["ac"] == 300 and windows.plans[enabled]["dc"] == 30
            assert windows.plans[support.PLAN_A]["ac"] == 60
            assert js("el('active-plan').textContent") == windows.plans[enabled]["name"]
            click("#restore-plan")
            assert windows.active == support.PLAN_A
            click("[data-preset=overnight]")
            click("#apply-preview")
            assert windows.active == enabled and windows.verbs().count("/duplicatescheme") == 1
            report["checks"].append("cancel, clone and verify, restore, reuse by GUID")
            click("#mode-pro")
            wait("document.documentElement.dataset.mode==='pro' && !el('workspace-nav').hidden")
            click("#workspace-nav [data-workspace=plans]")
            click("#plans button[aria-label*='当前启用']")
            click("[data-tool=display]")
            click("#raw")
            set_value("#ac-field input", "330")
            click("#editor-normal")
            assert js("draftCount") == 1 and windows.plans[enabled]["ac"] == 300
            click("#return-drafts")
            click("#save-all")
            click("#confirm-drafts")
            assert windows.plans[enabled]["ac"] == 330 and windows.plans[enabled]["dc"] == 30
            assert "/export" in windows.verbs()
            click("#close-panel")
            click("#mode-normal")
            assert js("document.querySelector('[data-preset=overnight]').textContent.includes('自定义')")
            click("#restore-plan")
            assert windows.active == support.PLAN_A
            report["checks"].append("park and resume a draft, backup, AC-only save, custom label")
            click("#configure-rule")
            waiting.add("game.exe")
            set_value("#rule-names", "GAME.exe, game.exe, renderer.exe")
            click("#check-processes")
            assert js("document.querySelector('.rule-form [role=status]').textContent.includes('game.exe')")
            assert not app_settings.settings_file().exists() and not switch.start.called
            set_value("#rule-target-plan", enabled)
            click("#rule-enabled")
            click("#rule-save")
            click("#close-panel")
            switch.start.assert_called_once()
            assert api._settings["AutoSwitch"]["Processes"] == ["game.exe", "renderer.exe"]
            report["checks"].append("one-shot matching, deduplication, save and enable")
            tick(["game.exe", "renderer.exe"])
            assert windows.active == enabled and switch.status()["count"] == 2
            tick(["renderer.exe"])
            assert not switch.status()["cooling"]
            tick([])
            assert switch.status()["cooling"]
            tick(["game.exe"])
            assert not switch.status()["cooling"] and windows.active == enabled
            click("#restore-plan")
            assert windows.active == support.PLAN_A and switch.status()["skipped"]
            tick(["game.exe"])
            assert windows.active == support.PLAN_A
            for _ in range(3):
                tick([])
            assert not switch.status()["engaged"]
            tick(["game.exe"])
            assert windows.active == enabled
            windows.active = support.PLAN_B
            tick(["game.exe"])
            assert switch.status()["overridden"]
            for _ in range(3):
                tick([])
            assert windows.active == support.PLAN_B
            report["checks"].append("multiple matches, reentry, early restore, skip, next round and manual override")
            tick(["game.exe"])
            js("el('control-rule').click()")
            wait("el('finish-rule').open")
            js("el('finish-rule').querySelector('[value=cancel]').click()")
            wait("!working")
            assert not switch.status()["paused"] and windows.active == enabled
            js("el('control-rule').click()")
            wait("el('finish-rule').open")
            js("el('finish-rule').querySelector('[value=restore]').click()")
            wait("!working && !busy")
            assert switch.status()["paused"] and windows.active == support.PLAN_B
            click("#control-rule")
            assert not switch.status()["paused"]
            report["checks"].append("cancel, restore on pause, resume")
            report["passed"] = True
        except Exception:
            report["error"] = traceback.format_exc()
        finally:
            try:
                js("working=false; setDirty(false);")
                window.confirm_close = False
            finally:
                window.destroy()

    try:
        webview.start(run, gui="edgechromium", storage_path=os.environ["WEBVIEW2_USER_DATA_FOLDER"])
    finally:
        api._shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    directory = args.output_dir.resolve()
    if directory.is_relative_to(ROOT):
        parser.error("Use a separate output directory.")
    directory.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(dir=directory, prefix="simulated-"))
    report = {"checks": [], "passed": False, "real_power_writes": False}
    watchdog = threading.Timer(120, lambda: os._exit(124))
    watchdog.daemon = True
    watchdog.start()
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(profile),
                                       WEBVIEW2_USER_DATA_FOLDER=str(profile / "WebView2")))
        exercise(report, stack)
    watchdog.cancel()
    (directory / "native-scenario.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
