"""Read-only process name enumeration for the auto-switch feature.

Only the Toolhelp snapshot (CreateToolhelp32Snapshot + Process32FirstW/NextW)
and top-level window enumeration are used.  This module never calls
OpenProcess, never reads another process's memory and never injects anything,
so it is safe alongside anti-cheat software.
"""

import ctypes
import os
import sys
from ctypes import wintypes

from core.common.app_settings import validate_process_name

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
GWL_EXSTYLE = -20
GW_OWNER = 4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
DWMWA_CLOAKED = 14
MAX_TITLE = 256

SHELL_PROCESSES = frozenset({
    "explorer.exe", "applicationframehost.exe", "textinputhost.exe",
    "systemsettings.exe", "shellexperiencehost.exe", "searchhost.exe",
    "searchapp.exe", "startmenuexperiencehost.exe", "msedgewebview2.exe",
    "lockapp.exe", "dwm.exe", "csrss.exe", "winlogon.exe",
})


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_api = None


def _load():
    global _api
    if _api is not None:
        return _api
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    if hasattr(user32, "GetWindowLongPtrW"):
        get_long = user32.GetWindowLongPtrW
        get_long.restype = ctypes.c_ssize_t
    else:  # 32-bit Python
        get_long = user32.GetWindowLongW
        get_long.restype = wintypes.LONG
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    except OSError:
        dwmapi = None
    _api = {
        "kernel32": kernel32, "user32": user32, "dwmapi": dwmapi,
        "enum_proc": enum_proc, "get_long": get_long,
    }
    return _api


def _snapshot():
    """Return {pid: lowercase exe name} from one Toolhelp snapshot."""
    kernel32 = _load()["kernel32"]
    handle = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not handle or handle == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "无法枚举系统进程列表。")
    result = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(handle, ctypes.byref(entry))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        while ok:
            name = entry.szExeFile
            if name:
                result[int(entry.th32ProcessID)] = name.lower()
            ok = kernel32.Process32NextW(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)
    return result


def process_names():
    """Return the set of lowercase executable names currently running."""
    return set(_snapshot().values())


def _is_cloaked(dwmapi, hwnd):
    if dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    result = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    return result == 0 and value.value != 0


def _desktop_windows(*, limit=None, strict=False):
    api = _load()
    user32, dwmapi, get_long = api["user32"], api["dwmapi"], api["get_long"]
    pids = _snapshot()
    own = pids.get(os.getpid()) or os.path.basename(sys.executable).lower()
    excluded = SHELL_PROCESSES | {own}
    found = []
    limit_stop = False
    callback_failed = False

    def visit(hwnd, _lparam):
        nonlocal limit_stop, callback_failed
        try:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
                return True
            style = get_long(hwnd, GWL_EXSTYLE)
            if style & WS_EX_TOOLWINDOW or (style & WS_EX_NOACTIVATE):
                return True
            if _is_cloaked(dwmapi, hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(min(length, MAX_TITLE) + 1)
            user32.GetWindowTextW(hwnd, buffer, len(buffer))
            title = buffer.value.strip()
            if not title:
                return True
            pid = wintypes.DWORD(0)
            thread = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            name = pids.get(int(pid.value))
            if not thread or not name or name in excluded:
                return True
            try:
                validate_process_name(name)
            except ValueError:
                return True
            found.append((hwnd, thread, pid.value, name, title))
            if limit is not None and len(found) >= limit:
                limit_stop = True
                return False
        except Exception:  # never let a callback exception escape into Win32
            if strict:
                callback_failed = True
                return False
        return True

    callback = api["enum_proc"](visit)
    completed = user32.EnumWindows(callback, 0)
    if strict and (callback_failed or (not completed and not limit_stop)):
        raise OSError("visible window enumeration did not complete")
    return found


def desktop_apps():
    """Return the legacy name-deduplicated window list for rule matching only."""
    found = {}
    for _, _, _, name, title in _desktop_windows():
        found.setdefault(name, title)
    return [{"name": name, "title": found[name]} for name in sorted(found)]


__all__ = ["process_names", "desktop_apps", "validate_process_name"]
