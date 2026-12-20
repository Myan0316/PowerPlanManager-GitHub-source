"""Opt-in read-only native startup check for the packaged executable."""
import os
from pathlib import Path
import threading
import time
from desktop.startup import diagnose, save_report

def run(output):
    import webview
    from desktop.window import create_main_window
    from core.version import TITLE
    result=diagnose()
    if not result['passed']:
        save_report(output,result); return 1
    window=create_main_window(hidden=True)
    def expired():
        result.update(passed=False,error='native startup timed out')
        save_report(output,result); os._exit(124)
    watchdog=threading.Timer(45,expired);watchdog.daemon=True;watchdog.start()
    def wait_for_plans():
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            count = window.evaluate_js("""
                document.querySelector('#plans').dataset.status === 'ready' &&
                document.querySelector('#source').textContent === '本机' &&
                document.querySelector('#plans').children.length
            """)
            if count:
                return count
            time.sleep(.1)
        message = window.evaluate_js("document.querySelector('#message').textContent")
        raise RuntimeError(message or "Python bridge did not return a verified plan list")

    def verify():
        try:
            count = wait_for_plans()
            window.evaluate_js("document.querySelector('#refresh').click()")
            refreshed_count = wait_for_plans()
            result['native']={'renderer':webview.guilib.renderer,'dpi':int(window.native.DeviceDpi),
                              'title':window.evaluate_js("document.querySelector('#name').textContent"),
                              'window_title':str(window.native.Text),
                              'plan_count':count,'refreshed_plan_count':refreshed_count}
            if result['native']['window_title'] != TITLE:
                raise RuntimeError('Native window title/version mismatch')
        except Exception as error: result.update(passed=False,error=str(error))
        finally: window.destroy()
    try: webview.start(verify,gui='edgechromium')
    except Exception as error: result.update(passed=False,error=str(error))
    finally:
        watchdog.cancel(); save_report(output,result)
    return 0 if result['passed'] else 1
