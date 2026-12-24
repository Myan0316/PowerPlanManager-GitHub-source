"""Opt-in read-only native startup check for the packaged executable."""
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from desktop.app.startup import diagnose, save_report


_START_REFRESH = """
    (() => {
        const button = document.querySelector('#refresh');
        const list = document.querySelector('#plans');
        if (!button || button.disabled || list?.dataset.status !== 'ready' || busy) return false;
        button.click();
        return busy === true && list.dataset.status === 'loading';
    })()
"""


class _ReadOnlySmokeApi:
    """Only the bridge calls exercised by boot/refresh, no PlanApi delegate."""
    def operation(self, action, values):
        if type(action) is not str or action != "appearance" or type(values) is not dict or values:
            raise ValueError("只读启动检查只支持读取外观。")
        from core.common import appearance

        return {"value": appearance.read_appearance(), "backup": None}

    def system_accent(self):
        from core.common import appearance

        return appearance.system_accent()

    def plan_overview(self, reconcile=True):
        if type(reconcile) is not bool:
            raise ValueError("启动检查的刷新标记无效。")
        from core.power import power_plans

        # The renderer's refresh flag is accepted for compatibility, but
        # check mode has no write or pending recovery to reconcile.
        try:
            plans = power_plans.list_plans()
        except power_plans.PlanListError as error:
            return {"status": "partial" if error.plans else "failed", "plans": error.plans,
                    "message": str(error)}
        except (OSError, ValueError, RuntimeError) as error:
            return {"status": "failed", "plans": [], "message": str(error)}
        return {"status": "ready", "plans": plans, "message": ""}

    def _can_close(self):
        return True


def _identity(rows):
    """Compare rendered names and IDs without exporting a user's plan list."""
    data = json.dumps(sorted(rows), ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def run(output):
    import webview
    from core.power import power_plans
    from desktop.app.window import create_main_window
    from core.common.version import TITLE
    result=diagnose()
    if not result['passed']:
        save_report(output,result); return 1
    window=create_main_window(hidden=True, api=_ReadOnlySmokeApi())
    def expired():
        result.update(passed=False,error='native startup timed out')
        save_report(output,result); os._exit(124)
    watchdog=threading.Timer(45,expired);watchdog.daemon=True;watchdog.start()
    def wait_for_plans():
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            view = window.evaluate_js("""
                (() => {
                    const list = document.querySelector('#plans');
                    if (list?.dataset.status !== 'ready' || document.querySelector('#source').textContent !== '本机'
                            || busy || !list.children.length) return null;
                    return {
                        active: document.querySelector('#active-plan').textContent,
                        rows: Array.from(list.children, (button, i) =>
                            [plans[i].id, button.firstChild.textContent, !!button.querySelector('small')])
                    };
                })()
            """)
            if view:
                expected = power_plans.list_plans()
                rows = [[p["id"], p["name"], p["active"]] for p in expected]
                if (_identity(view["rows"]) != _identity(rows)
                        or view["active"] != next(p["name"] for p in expected if p["active"])):
                    raise RuntimeError("The rendered list or active plan differs from Windows.")
                return len(rows), _identity(rows)
            time.sleep(.1)
        message = window.evaluate_js("document.querySelector('#message').textContent")
        raise RuntimeError(message or "Python bridge did not return a verified plan list")

    def verify():
        try:
            count, first = wait_for_plans()
            if window.evaluate_js(_START_REFRESH) is not True:
                raise RuntimeError("Refresh did not start a new plan-list read.")
            refreshed_count, refreshed = wait_for_plans()
            result['native']={'renderer':webview.guilib.renderer,'dpi':int(window.native.DeviceDpi),
                              'title':window.evaluate_js("document.querySelector('#name').textContent"),
                              'window_title':str(window.native.Text),
                              'startup_ms':window.evaluate_js("""
                                  Object.fromEntries(performance.getEntriesByType('mark')
                                    .filter(e => ['bridge-ready','theme-ready','plans-ready','plans-failed'].includes(e.name))
                                    .map(e => [e.name, Math.round(e.startTime)]))
                              """),
                              'refresh_started':True,
                              'plan_count':count,'refreshed_plan_count':refreshed_count,
                              'verified_plan_list_sha256':first,'refreshed_plan_list_sha256':refreshed}
            if result['native']['window_title'] != TITLE:
                raise RuntimeError('Native window title/version mismatch')
        except Exception as error: result.update(passed=False,error=str(error))
        finally: window.destroy()
    try: webview.start(verify,gui='edgechromium')
    except Exception as error: result.update(passed=False,error=str(error))
    finally:
        watchdog.cancel(); save_report(output,result)
    return 0 if result['passed'] else 1
