"""Current user's optional, ordinary login entry. No executable supplied by JS."""
from ctypes import ArgumentError
from hashlib import sha256
import os
from pathlib import Path
import re
import sys
import winreg

from core.common.version import PRODUCT_NAME

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = PRODUCT_NAME + ".Login"
EXE = PRODUCT_NAME + ".exe"
_STARTUP_APPS_PAGE = "ms-settings:startupapps"
COMMAND = re.compile(r'"([A-Za-z]:\\(?:[^"<>|?*:\\\x00-\x1f]+\\)*' + re.escape(EXE) + r')" --login', re.I)


def _command():
    if not getattr(sys, "frozen", False):
        raise ValueError("请从完整解压的便携版开启登录启动。")
    path = Path(sys.executable).resolve(strict=True)
    line = f'"{path}" --login'
    if not path.is_absolute() or not COMMAND.fullmatch(line):
        raise ValueError(f"请使用本机磁盘中的 {EXE}。")
    if len(line.encode("utf-16-le")) // 2 > 260:
        raise ValueError("登录命令超过 260 个字符，请将程序移到较短的路径。")
    return line


def _read():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            return winreg.QueryValueEx(key, NAME)
    except FileNotFoundError:
        return None


def _token(value):
    return sha256(repr(value).encode("utf-8", "backslashreplace")).hexdigest()


def status():
    """Only report registration as verified when the system value matches."""
    try:
        value = _read()
    except PermissionError:
        return {"state": "blocked", "message": "系统拒绝读取当前用户的登录启动项。"}
    except OSError:
        return {"state": "unknown", "message": "无法核对 Windows 登录启动项。"}
    if value and (value[1] != winreg.REG_SZ or not isinstance(value[0], str)
                  or not COMMAND.fullmatch(value[0])):
        return {"state": "foreign", "message": "同名启动项内容不属于本程序，已保留原值。"}
    try:
        expected = _command()
    except (ValueError, OSError) as error:
        return {"state": "unavailable", "message": str(error)}
    if not value:
        return {"state": "off", "token": _token(None), "message": "仅对当前 Windows 用户生效。"}
    if expected.casefold() != value[0].casefold():
        return {"state": "moved", "token": _token(value),
                "message": "登录启动项指向其他目录，请确认是否改用当前副本。",
                "oldPath": COMMAND.fullmatch(value[0])[1], "newPath": str(sys.executable)}
    return {"state": "on", "token": _token(value),
            "message": "已注册当前路径。Windows 启动应用设置或组策略仍可能限制运行。"}


def _interactive_ordinary():
    from desktop.scheduling import local_initial_affinity_token as admission
    from desktop.rules import rule_profile_win_interactive as interactive
    from desktop.rules import rule_profile_win_token as token

    try:
        caller = admission._observe_ordinary(token._windows_apis())
        if caller is None:
            return False
        read = interactive.read_interactive_session()
        session = read._observation
        return (read.status is interactive.InteractiveReadStatus.OBSERVED and session is not None
                and session.process_session == caller.session and session.active_session
                and session.visible_station and session.input_desktop)
    except (ArgumentError, AttributeError, OSError, token._Rejected):
        return False


def open_windows_startup_apps(*, allowed):
    """Ask Windows to open its fixed settings page; no change or status claim."""
    try:
        if sys.platform != "win32" or allowed() is not True:
            return {"status": "unavailable"}
        # Never dispatch a protocol handler from a high/unknown or background
        # process. Do not substitute a different path or an elevation verb.
        if not _interactive_ordinary() or allowed() is not True:
            return {"status": "unavailable"}
        os.startfile(_STARTUP_APPS_PAGE, "open")
    except (AttributeError, OSError, ValueError):
        return {"status": "unavailable"}
    return {"status": "requested"}


def change(action, token):
    before = status()
    choices = {"enable": ("off",), "repair": ("moved",), "disable": ("on", "moved")}
    if (before["state"] not in choices.get(action, ()) or not token
            or token != before.get("token")):
        raise ValueError("登录启动项已变化或无法核对，请刷新后重新确认。")
    command = _command()
    try:
        access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, access) as key:
            if token != _token(_read()):
                raise ValueError("登录启动项已变化，未覆盖。")
            if action == "disable":
                winreg.DeleteValue(key, NAME)
            else:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command)
    except PermissionError as error:
        raise ValueError("系统限制更改登录启动项，请检查账户权限或组策略。") from error
    after = status()
    if after["state"] != ("off" if action == "disable" else "on"):
        raise ValueError("登录启动项写后核对失败，请刷新并检查系统设置。")
    return after

