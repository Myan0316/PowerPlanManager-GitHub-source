"""Standalone, zero-argument initial-affinity wizard. Not a released entry.

The native picker, confirmation and result belong to one dedicated process.
No GUI or parent can send it a target, CPU choice, command, PID, or replayable
request. This also means there is no parent-visible result to get out of sync.
Fresh attempts require new visible native choices and confirmation.

Image/path checks here are defense in depth, not authenticity or an elevation
boundary. A separately built, fixed launcher with verified package provenance
and ordinary interactive acceptance is required before changing either gate.
"""

import ctypes as C
from math import isfinite
import ntpath
import sys
import sysconfig
from threading import Lock
from time import monotonic

from desktop.scheduling import local_initial_affinity_image as image
from desktop.scheduling import local_initial_affinity_selector as selector
from desktop.scheduling import local_initial_affinity_token as token
from desktop.scheduling import local_initial_affinity_win as launch
from desktop.rules import rule_profile_win_interactive as interactive
from desktop.rules.rule_profile_win_token import _Rejected as _TokenRejected

_HOST_ENABLED = False
_DISABLED_EXIT = 78  # Distinguishes the reached hard gate from a bootloader failure.
_EXE = "PowerPlanManager-InitialAffinity.exe"
_LOCK, _ENTERED = Lock(), False
_SESSION_SECONDS = 180
_P, _W, _U32, _I32 = C.c_void_p, C.c_wchar_p, C.c_uint32, C.c_int32
_FAILURES = (image._Rejected, _TokenRejected, AttributeError, OSError, ValueError, C.ArgumentError)
_STATUS = launch.LaunchStatus
_RECEIPT = {
    _STATUS.NOT_STARTED: "没有启动程序。请检查程序是否符合本机启动条件。",
    _STATUS.UNAVAILABLE: "已有启动窗口，或当前权限及运行环境不支持此操作。",
    _STATUS.UNCONFIRMED: "程序可能已启动，但未能确认初始逻辑处理器。请先检查程序是否已打开，不要重复启动。",
    _STATUS.VERIFIED: "已启动程序，并核对所选的初始逻辑处理器。程序运行后可以自行更改。",
}


def _fixed_path(path):
    return (type(path) is str and image._split(path) is not None
            and ntpath.normpath(path) == path and ntpath.basename(path) == _EXE)


def _mutex_name(ordinary):
    image._require(type(ordinary) is token._Ordinary and token._PROFILE_SID.fullmatch(ordinary.sid)
                   and type(ordinary.session) is int and 0 < ordinary.session < 0xFFFFFFFF)
    value = f"Local\\PowerPlanManager.InitialAffinity.v1.{ordinary.session}.{ordinary.sid}"
    image._require(len(value) < 260)
    return value


class _InteractiveLaunch(launch._Windows):
    def context(self):
        context = super().context()
        read = interactive.read_interactive_session()
        observed = read._observation
        image._require(read.status is interactive.InteractiveReadStatus.OBSERVED and observed is not None
                       and observed.process_session == context.token.session
                       and observed.active_session and observed.visible_station and observed.input_desktop)
        return context


class _NativeHost:
    def __init__(self):
        self._launch = _InteractiveLaunch()
        self._k = self._launch._k

    def fixed_image(self, executable):
        # Use the actual OS process image, not just argv[0] or an environment
        # variable. Caller still cannot use matching names as package trust.
        image._require(_fixed_path(executable) and self._k.GetCurrentProcess() == launch._CALLER)
        size = _U32(512)
        path = C.create_unicode_buffer(size.value)
        rc = self._k.QueryFullProcessImageNameW(launch._CALLER, 0, path, C.byref(size))
        return (rc == 1 and 0 < size.value < len(path) and path[size.value] == "\0"
                and path[:size.value] == executable)

    def context(self):
        return self._launch.context()

    def reserve(self, ordinary):
        # Existence, not thread ownership/waiting, is the single-instance fence.
        # NULL SECURITY_ATTRIBUTES means a non-inheritable handle and default
        # token DACL. A collision/denial cannot grant a request or cause retries.
        create = launch._bind(self._k, "CreateMutexW", _P, _P, _I32, _W)
        name = _mutex_name(ordinary)
        C.set_last_error(0)
        handle = create(None, False, name)
        code = C.get_last_error()
        if not image._owned(handle):
            return None
        if code != 0:
            image._require(self.release(handle))
            return None
        return handle

    def release(self, owned):
        return image._owned(owned) and self._k.CloseHandle(owned) == 1

    def select(self, choices):
        return selector.choose_processor(choices)

    def start(self, processor, context, deadline, clock):
        # The release gate is also enforced by main on the host side.
        if not launch._RELEASE_ENABLED:
            return _STATUS.UNAVAILABLE
        return launch._attempt(self._launch, processor, clock=clock,
                               expected_initial=context, session_deadline=deadline)

    def report(self, status):
        if status is _STATUS.CANCELLED:
            return True
        user = C.WinDLL("user32.dll", winmode=0x800)
        dialog = launch._bind(user, "MessageBoxW", _I32, _P, _W, _W, _U32)
        flags = 0x10000 | (0x40 if status is _STATUS.VERIFIED else 0x30)
        return dialog(None, _RECEIPT[status], "PowerPlanManager · 本机核心分配", flags) == 1


def _session(host, *, clock=monotonic):
    owned = None
    status = _STATUS.UNAVAILABLE
    shown = closed = False
    try:
        try:
            context = host.context()
            owned = host.reserve(context.token)
            if owned is not None:
                now = clock()
                image._require(isfinite(now))
                # Bounds admission, not Windows modal-window lifetime. An
                # open dialog keeps its reservation and cannot dispatch late.
                deadline = now + _SESSION_SECONDS
                choices = tuple(number for number in range(64) if context.current & (1 << number))
                image._require(choices and isfinite(deadline))
                processor = host.select(choices)
                if processor is None:
                    status = _STATUS.CANCELLED
                else:
                    image._require(type(processor) is int and processor in choices and clock() < deadline)
                    # From here an unexpected exception may occur after the
                    # native child started. Never announce a safe retry.
                    status = _STATUS.UNCONFIRMED
                    observed = host.start(processor, context, deadline, clock)
                    if type(observed) is _STATUS:
                        status = observed
        except _FAILURES:
            if status is not _STATUS.UNCONFIRMED:
                status = _STATUS.NOT_STARTED
        try:
            shown = host.report(status) is True
        except _FAILURES:
            pass
    finally:
        try:
            closed = owned is None or host.release(owned) is True
        except _FAILURES:
            pass
    if status is _STATUS.VERIFIED and not (shown and closed):
        return _STATUS.UNCONFIRMED
    return status


def main():
    """Future packager entry only. No external callers or argument parsing."""
    if not _HOST_ENABLED or not launch._RELEASE_ENABLED:
        return _DISABLED_EXIT
    if (sys.platform != "win32" or C.sizeof(_P) != 8
            or sysconfig.get_platform() != "win-amd64"
            or getattr(sys, "frozen", None) is not True
            or not _fixed_path(sys.executable)
            or sys.argv != [sys.executable]):
        return 1
    global _ENTERED
    with _LOCK:
        if _ENTERED:
            return 1
        _ENTERED = True
    try:
        host = _NativeHost()
        if host.fixed_image(sys.executable) is not True:
            return 1
    except _FAILURES:
        return 1
    outcome = _session(host)
    return 0 if outcome in {_STATUS.VERIFIED, _STATUS.CANCELLED} else (2 if outcome is _STATUS.UNCONFIRMED else 1)
