"""Read-only source tray diagnosis; natural loaded callback, never GUI acceptance.
The optional temporary Win32 control uses no product icon, clicks, or power
writes. Neither source nor control observations are final EXE evidence.
"""
import argparse
import ctypes as C
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import traceback

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native
from desktop_cases.desktop_acceptance import prepare_token
from power_cases.power_acceptance import require

ROOT = Path(__file__).resolve().parents[3]


class NotifyIconIdentifier(C.Structure):
    _fields_ = [("cbSize", C.c_uint32), ("hWnd", C.c_void_p), ("uID", C.c_uint32),
                ("guidItem", C.c_ubyte * 16)]


# Current Unicode SDK layout for Windows x64. WCHAR remains 16-bit when
# the test module is imported on Linux. See Microsoft NOTIFYICONDATAW.
class ControlNotifyIcon(C.Structure):
    _fields_ = [
        ("cbSize", C.c_uint32), ("hWnd", C.c_void_p), ("uID", C.c_uint32),
        ("uFlags", C.c_uint32), ("uCallbackMessage", C.c_uint32), ("hIcon", C.c_void_p),
        ("szTip", C.c_uint16 * 128), ("dwState", C.c_uint32), ("dwStateMask", C.c_uint32),
        ("szInfo", C.c_uint16 * 256), ("uVersion", C.c_uint32),
        ("szInfoTitle", C.c_uint16 * 64), ("dwInfoFlags", C.c_uint32),
        ("guidItem", C.c_ubyte * 16), ("hBalloonIcon", C.c_void_p),
    ]


CONTROL_TOOLTIP = "PPM diagnostic control (temporary)"
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
CONTROL_CALLBACK = 0x8001  # WM_APP + 1, handled by the default window procedure


class IconRect(C.Structure):
    _fields_ = [(name, C.c_int32) for name in ("left", "top", "right", "bottom")]


def icon_identity(icon):
    # Diagnostic-only use of WinForms internals. Fail closed on an unfamiliar
    # layout; do not enumerate other applications or guess an HWND or icon ID.
    from System.Reflection import BindingFlags
    kind = icon.GetType()
    flags = BindingFlags.Instance | BindingFlags.NonPublic
    for window_name, id_name in (("window", "id"), ("_window", "_id")):
        window_field = kind.GetField(window_name, flags)
        id_field = kind.GetField(id_name, flags)
        if window_field is None or id_field is None:
            continue
        notification_window = window_field.GetValue(icon)
        if notification_window is None:
            return None
        handle = int(notification_window.Handle.ToInt64())
        identifier = int(id_field.GetValue(icon))
        if handle > 0 and 0 < identifier <= 0xffffffff:
            return handle, identifier
        return None
    return None


def read_shell_rectangle(identifier, rectangle):
    # See https://learn.microsoft.com/windows/win32/api/shellapi/nf-shellapi-shell_notifyicongetrect
    if C.sizeof(C.c_void_p) != 8 or C.sizeof(NotifyIconIdentifier) != 40 or C.sizeof(IconRect) != 16:
        raise RuntimeError("Unexpected x64 notification geometry ABI.")
    shell = C.WinDLL("shell32.dll", winmode=0x00000800)  # System32
    lookup = shell.Shell_NotifyIconGetRect
    lookup.argtypes = [C.POINTER(NotifyIconIdentifier), C.POINTER(IconRect)]
    lookup.restype = C.c_int32  # HRESULT, not BOOL or last error
    return lookup(C.byref(identifier), C.byref(rectangle))


def shell_rectangle(handle, icon_id, read):
    identifier = NotifyIconIdentifier(C.sizeof(NotifyIconIdentifier), handle, icon_id)
    rectangle = IconRect()
    hresult = read(identifier, rectangle)
    if hresult != 0:
        state = "QUERY_NOT_CONFIRMED"
    elif rectangle.right <= rectangle.left or rectangle.bottom <= rectangle.top:
        state = "EMPTY_RECTANGLE"
    else:
        state = "RECTANGLE_OBSERVED"
    return {"status": state, "hresult": f"0x{hresult & 0xffffffff:08X}"}


def observe_shell_registration(icon):
    if icon is None:
        return {"status": "ICON_UNAVAILABLE"}
    try:
        identity = icon_identity(icon)
        if identity is None:
            return {"status": "IDENTITY_UNAVAILABLE"}
        return shell_rectangle(*identity, read_shell_rectangle)
    except Exception as error:
        # Optional evidence, not a GUI acceptance gate. A negative or
        # unavailable lookup does not prove the icon was never registered.
        return {"status": "QUERY_UNAVAILABLE", "exception_type": type(error).__name__}



def control_round(data, notify, read, wait):
    """Observe one exact control and always attempt deletion after ADD."""
    observations = []
    result = {"add_returned_true": None, "delete_returned_true": None,
              "observations": observations}
    try:
        result["add_returned_true"] = bool(notify(NIM_ADD, data))
        if result["add_returned_true"]:
            for delay in (0, 0.25, 1.0):
                wait(delay)
                observations.append(shell_rectangle(data.hWnd, data.uID, read))
    except Exception as error:
        result["observation_error_type"] = type(error).__name__
    finally:
        # Use the SAME HWND and ID; send only identity fields for DELETE.
        cleanup = ControlNotifyIcon(data.cbSize, data.hWnd, data.uID)
        try:
            result["delete_returned_true"] = bool(notify(NIM_DELETE, cleanup))
        except Exception as error:
            result["delete_error_type"] = type(error).__name__
    return result


def observe_control():
    # Same restricted process, window station and desktop as source. Use
    # a dedicated hidden, same-thread window and standard shared OS icon,
    # no WinForms implementation, product resources, or balloon.
    import win32con
    import win32gui
    if C.sizeof(C.c_void_p) != 8 or C.sizeof(ControlNotifyIcon) != 976:
        raise RuntimeError("Unexpected x64 control notification ABI.")
    shell = C.WinDLL("shell32.dll", winmode=0x00000800)
    api = shell.Shell_NotifyIconW
    api.argtypes = [C.c_uint32, C.POINTER(ControlNotifyIcon)]
    api.restype = C.c_int32  # BOOL; do not interpret it as HRESULT or errno.
    icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)  # shared; do not destroy
    handle = win32gui.CreateWindowEx(0, "Static", "", 0, 0, 0, 0, 0, 0, 0, 0, None)
    result = {}
    try:
        data = ControlNotifyIcon(C.sizeof(ControlNotifyIcon), handle, 1,
                                 NIF_MESSAGE | NIF_ICON | NIF_TIP, CONTROL_CALLBACK, icon)
        for index, character in enumerate(CONTROL_TOOLTIP):
            data.szTip[index] = ord(character)

        def pump_wait(seconds):
            deadline = time.monotonic() + seconds
            while True:
                win32gui.PumpWaitingMessages()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                time.sleep(min(remaining, .025))

        result = control_round(data, lambda op, d: api(op, C.byref(d)),
                               read_shell_rectangle, pump_wait)
    finally:
        try:
            win32gui.DestroyWindow(handle)
            result["window_destroyed"] = True
        except Exception as error:
            result["window_destroyed"] = False
            result["destroy_error_type"] = type(error).__name__
    return result


def error_record(error):
    frames = [{"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
              for f in traceback.extract_tb(error.__traceback__)[-12:]]
    result = {"exception_type": type(error).__name__, "frames": frames,
              "message_sha256": hashlib.sha256(str(error).encode("utf-8", "replace")).hexdigest()}
    for name in ("winerror", "errno", "HResult"):
        value = getattr(error, name, None)
        if isinstance(value, int): result[name] = value
    if isinstance(error, (AttributeError, ImportError)):
        name = getattr(error, "name", None)
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,120}", name): result["name"] = name
    if isinstance(error, AttributeError): result["object_type"] = type(getattr(error, "obj", None)).__name__
    inner = getattr(error, "InnerException", None)
    if inner is not None: result["inner_exception_type"] = type(inner).__name__
    if any(f["file"] in {"tray.py", "tray_diagnostic.py"} for f in frames):
        from core.common.version import TITLE
        message = (str(error).splitlines() or [""])[0].replace(TITLE, "<application-title>")
        message = re.sub(r"(?:https?|file)://\S+", "<url>", message, flags=re.I)
        message = re.sub(r"(?:[A-Za-z]:[\\/]|\\\\|/)[^\r\n\"'<>]*", "<path>", message)
        result["detail"] = re.sub(r"\b0x[0-9a-fA-F]+\b", "<address>", message)[:400]
    return result


def source_child(output):
    result = {"status": "FAILED", "diagnostic_only": True, "acceptance_pass": False,
              "logs": [], "snapshots": [], "notification_area_registration": "NOT_VERIFIED",
              "icon_source": "source interpreter, not the packaged EXE"}
    class Capture(logging.Handler):
        def emit(self, record):
            try:
                if record.exc_info and record.exc_info[1] is not None and len(result["logs"]) < 30:
                    result["logs"].append({"logger": record.name, **error_record(record.exc_info[1])})
            except Exception as error:
                result["capture_error_type"] = type(error).__name__
    capture = Capture()
    logger = logging.getLogger("pywebview")
    logger.addHandler(capture)
    window = api = watchdog = None
    try:
        win = native.Win32()
        caller = win.process_token()
        require(native.medium_gate(caller, caller["_user_sid"]), "Source child must already be Medium.")
        require(output.name == "source-tray.private.json" and not output.exists(), "Unexpected diagnostic output.")
        for key in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
            require(Path(os.environ[key]).resolve().is_relative_to(output.parent.resolve()), "Profile is not isolated.")
        require(not (Path(os.environ["LOCALAPPDATA"]) / "PowerPlanManager").exists(), "Profile is not fresh.")
        result["dependencies"] = {name: importlib.metadata.version(name) for name in ("pywebview", "pythonnet")}
        require(result["dependencies"] == {"pywebview": "6.2.1", "pythonnet": "3.2.1"}, "Dependency versions differ.")
        from desktop.app.api import PlanApi
        from desktop.app.window import create_main_window
        from core.common.version import TITLE
        import webview
        logger.addHandler(capture)  # Keep capture even if an import configured the logger.
        api = PlanApi()
        require(not api._settings["AutoSwitch"]["Enabled"] and api._settings["CloseAction"] == "exit", "Unsafe preferences.")
        result["fresh_default_auto_off"] = True
        window = create_main_window(api=api)
        def expired():
            result.update(status="FAILED", timeout=True)
            native.save(output, result, output.parent)
            os._exit(124)
        watchdog = threading.Timer(35, expired)
        watchdog.daemon = True
        watchdog.start()
        def observe():
            try:
                window.events.loaded.wait(15)
                require(window.events.loaded.is_set(), "The real loaded event did not occur.")
                from System import Action  # CLR is initialized by the real GUI before loaded.
                for delay in (0.25, 1.0, 2.0):
                    time.sleep(delay)
                    def snapshot():
                        form, tray = window.native, api._tray
                        icon = tray.icon if tray else None
                        result["snapshots"].append({"loaded": window.events.loaded.is_set(),
                            "form_disposed": bool(form.IsDisposed), "form_icon_present": form.Icon is not None,
                            "form_icon_handle_nonzero": bool(form.Icon and form.Icon.Handle.ToInt64()),
                            "tray_object_present": tray is not None, "notify_icon_present": icon is not None,
                            "notify_icon_image_present": bool(icon is not None and icon.Icon is not None),
                            "notify_icon_visible": bool(icon is not None and icon.Visible),
                            "notify_icon_text_matches_title": bool(icon is not None and str(icon.Text) == TITLE + "\n双击打开"),
                            "notify_icon_menu_present": bool(icon is not None and icon.ContextMenuStrip is not None),
                            "source_shell_geometry": observe_shell_registration(icon)})
                    window.native.Invoke(Action(snapshot))
                if any(s["source_shell_geometry"]["status"] == "RECTANGLE_OBSERVED"
                       for s in result["snapshots"]):
                    result["notification_area_registration"] = "SOURCE_RECTANGLE_OBSERVED"
                else:
                    # Run the positive control only after measuring the source,
                    # so it cannot change those results or delay a positive path.
                    try:
                        control = result["win32_shell_control"] = observe_control()
                    except Exception as error:
                        result["win32_shell_control"] = {
                            "status": "UNAVAILABLE", "exception_type": type(error).__name__}
                    else:
                        require(control["window_destroyed"] and
                                not control.get("delete_error_type") and
                                (not control["add_returned_true"] or control["delete_returned_true"]),
                                "Temporary Shell control cleanup was not confirmed.")
                result["status"] = "OBSERVED"
            except Exception as error:
                result["observation_error"] = error_record(error)
            finally:
                window.destroy()
        webview.start(observe, gui="edgechromium")
    except Exception as error:
        result.update(status="BLOCKED" if isinstance(error, native.Blocked) else "FAILED", error=error_record(error))
    finally:
        if watchdog: watchdog.cancel()
        if api:
            try: api._shutdown()
            except Exception as error: result.update(status="FAILED", shutdown_error=error_record(error))
        logger.removeHandler(capture)
        native.save(output, result, output.parent)
    return 0 if result["status"] == "OBSERVED" else 2 if result["status"] == "BLOCKED" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--source-child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.source_child:
        if args.zip or args.output_dir: parser.error("Child mode cannot be combined with controller arguments.")
        target = args.source_child.resolve()
        if target.name != "source-tray.private.json" or target.exists() or target.is_relative_to(ROOT):
            parser.error("Child report must be a fresh fixed-name file outside source.")
        return source_child(target)
    if not args.zip or not args.output_dir: parser.error("--zip and --output-dir are required.")
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output): parser.error("Evidence must be outside source.")
    output.mkdir(parents=True, exist_ok=True)
    result = {"status": "BLOCKED", "diagnostic_only": True, "acceptance_pass": False,
              "evidence_kind": "production-source startup; real loaded event; not final EXE GUI acceptance"}
    win = token = child = base = before = None
    try:
        win = native.Win32()
        base = Path(tempfile.mkdtemp(prefix="ppm-tray-private-", dir=output))
        _, build, digest = native.extract_archive(args.zip.resolve(strict=True), base / "package")
        from release_tools.release_metadata import source_snapshot
        require(build["inputs"] == source_snapshot(), "Final ZIP source snapshot differs.")
        result.update(zip_sha256=digest, source_hashes_match=True)
        token, user, _, inherit = prepare_token(win)
        before = native.power_state()
        child_output = base / "source-tray.private.json"
        child = native.Child(win, token, user, [sys.executable, "-B", str(Path(__file__).resolve()),
            "--source-child", str(child_output)], native.isolated_environment(base / "profile"), ROOT, inherit_token=inherit)
        result["child_exit_code"] = child.wait(45)
        require(child.clean_naturally(), "Source diagnostic did not cleanly exit.")
        result["source"] = json.loads(child_output.read_text(encoding="utf-8"))
        result["status"] = result["source"]["status"]
        child.record["status"] = result["status"]
        require(result["status"] != "OBSERVED" or result["child_exit_code"] == 0, "Observation exit was not successful.")
    except Exception as error:
        result.update(status="BLOCKED" if isinstance(error, native.Blocked) else "FAILED", error=error_record(error))
    finally:
        try:
            if child: child.close(); result["instance"] = child.record
            if before is not None:
                result["power_state_unchanged"] = native.power_state() == before
                require(result["power_state_unchanged"], "Read-only source diagnosis changed observed power state.")
            require(not child or not child.record["forced_cleanup"], "Source diagnostic needed forced cleanup.")
        except Exception as error:
            result.update(status="FAILED", cleanup_error=error_record(error))
        if win: win.close(token)
        native.save(output / "tray-diagnostic.json", result, base)
    return 0 if result["status"] == "OBSERVED" else 2 if result["status"] == "BLOCKED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
