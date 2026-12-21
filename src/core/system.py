"""Absolute-path powercfg execution without a shell."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
import subprocess
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ERROR_ACCESS_DENIED = 5
ERROR_ACCESS_DISABLED_BY_POLICY = 1260
ERROR_PRIVILEGE_NOT_HELD = 1314
ERROR_PRIVILEGE_NOT_HELD_ALT = 0x522

PRIVILEGE_HINT = re.compile(
    r"(?i)0x522|所需的权限|所需的特权|access is denied|拒绝访问|"
    r"privilege.*not held|client does not hold|此命令需要管理员权限|"
    r"this command requires administrator privileges"
)
POLICY_HINT = re.compile(
    r"(?i)(?:0x4ec|\b1260\b|access.*disabled.*policy|"
    r"组策略|策略.*禁止|disabled by policy)"
)


class PowerCfgError(RuntimeError):
    """Structured powercfg failure; callers must not guess from loose text."""

    def __init__(self, message, *, returncode=0, access_denied=False,
                 policy_denied=False, unconfirmed=False):
        super().__init__(message)
        self.unconfirmed = bool(unconfirmed)
        self.returncode = int(returncode)
        self.access_denied = bool(access_denied)
        self.policy_denied = bool(policy_denied)


def system_root():
    root = os.environ.get("SystemRoot")
    if not root:
        raise RuntimeError("无法确定 Windows 系统目录，未执行电源操作。")
    return Path(root)


def powercfg_path():
    return system_root() / "System32" / "powercfg.exe"


def classify_failure(returncode, text):
    """Return (access_denied, policy_denied) for a non-zero powercfg result.

    Numeric Win32 codes are authoritative.  The text patterns are narrow,
    documented fallbacks for powercfg releases that only print a localized
    "access denied" message; calling code additionally re-checks the system
    state before asking for elevation.
    """
    text = text or ""
    policy = (
        returncode == ERROR_ACCESS_DISABLED_BY_POLICY
        or bool(POLICY_HINT.search(text))
    )
    access = (
        returncode in (
            ERROR_ACCESS_DENIED, ERROR_PRIVILEGE_NOT_HELD,
            ERROR_PRIVILEGE_NOT_HELD_ALT,
        )
        or bool(PRIVILEGE_HINT.search(text))
    )
    if policy:
        access = False
    return access, policy


_counts = ContextVar("powercfg_counts", default=None)


@contextmanager
def count_commands():
    """Only opt-in work on this thread contributes to the operation totals."""
    counts = {"commands": 0, "fullSnapshots": 0, "groupReads": 0}
    token = _counts.set(counts)
    try:
        yield counts
    finally:
        _counts.reset(token)


def powercfg(*arguments, timeout_ms=15000, allow_failure=False):
    """Run powercfg.exe with a validated absolute path and an argument list.

    No shell is involved, so names containing spaces, quotes or Unicode are
    passed through unchanged. Non-zero exits and timeouts raise
    :class:`PowerCfgError` with structured privilege/policy flags.
    """
    executable = powercfg_path()
    if not executable.is_file():
        raise PowerCfgError(f"找不到系统工具：{executable}")
    values = []
    for argument in arguments:
        text = str(argument)
        if "\x00" in text:
            raise ValueError("命令参数不能包含空字符。")
        values.append(text)
    counts = _counts.get()
    if counts is not None:
        counts["commands"] += 1
        if values and values[0].lower() in ("/query", "/qh"):
            counts["groupReads" if len(values) > 2 else "fullSnapshots"] += 1
    try:
        result = subprocess.run(
            [str(executable), *values],
            capture_output=True,
            encoding="mbcs",
            errors="replace",
            timeout=timeout_ms / 1000,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as error:
        raise PowerCfgError(
            f"powercfg 操作超时（{timeout_ms} 毫秒）。写操作的结果可能未确认；"
            "请刷新核对，勿反复点击。", unconfirmed=True,
        ) from error
    except OSError as error:
        raise PowerCfgError(f"系统未能启动 powercfg：{error}") from error
    if result.returncode and not allow_failure:
        details = [text.strip() for text in (result.stderr, result.stdout)
                   if text and text.strip()]
        message = "\n".join(details) or "系统没有返回详细说明。"
        access, policy = classify_failure(result.returncode, message)
        if access:
            message += (
                "\n该操作需要管理员权限（Windows 授权）；程序会在已确认的"
                "写操作中按需请求，不会自动重启整个界面。"
            )
        elif policy:
            message += "\n系统策略禁止此操作，程序不会尝试提权绕过。"
        raise PowerCfgError(
            f"电源操作失败（{result.returncode}）：{message}",
            returncode=result.returncode,
            access_denied=access,
            policy_denied=policy,
        )
    return result.stdout or ""


__all__ = [
    "CREATE_NO_WINDOW", "PowerCfgError", "powercfg", "powercfg_path",
    "system_root", "classify_failure",
]
