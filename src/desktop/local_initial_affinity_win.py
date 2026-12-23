"""One-use initial hard-affinity launcher for a locally trusted EXE.

A product adapter, but not an enabled entry point. In particular it is not a
Windows service, bridge, CLI command, broker or new production route. The gate
is hard-coded off pending ordinary-token and packaged, interactive acceptance.
The gate is not an identity check. Before enabling, establish the fixed trusted
dedicated launcher image and startup mode, and enforce parent/worker ownership
and one-shot admission across process loss or replacement. The local lock
only guards one process. The mask and DLL search change affect the *calling*
process, so the GUI, CLI, and main executable's ordinary startup must never
call this adapter.
"""

import ctypes as C
from dataclasses import dataclass
from enum import Enum
import os
from subprocess import list2cmdline
import sys
import sysconfig
from threading import Lock
from time import monotonic

from desktop import local_initial_affinity_image as image
from desktop import local_initial_affinity_token as admission
from desktop import rule_profile_win_token as token

_P, _U32, _U16, _I32, _W, _MASK = C.c_void_p, C.c_uint32, C.c_uint16, C.c_int32, C.c_wchar_p, C.c_size_t
_INHERIT_PARENT_AFFINITY = 0x00010000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CALLER = _P(-1).value
_WAIT_TIMEOUT = 0x102
_MAX_MASK = 0xFFFFFFFFFFFFFFFF
_CONSENT_SECONDS = 45
_IDYES, _IDNO = 6, 7
_RELEASE_ENABLED = False   # No env/CLI/bridge override.
_LOCK, _ATTEMPTED = Lock(), False


class LaunchStatus(Enum):
    UNAVAILABLE = "unavailable"
    NOT_STARTED = "not_started"
    CANCELLED = "cancelled"
    UNCONFIRMED = "launch_unconfirmed"
    VERIFIED = "started_initial_affinity_verified"


class _FileTime(C.Structure):
    _fields_ = [("low", _U32), ("high", _U32)]


class _StartupInfo(C.Structure):
    _fields_ = [
        ("cb", _U32), ("lpReserved", _W), ("lpDesktop", _W), ("lpTitle", _W),
        ("dwX", _U32), ("dwY", _U32), ("dwXSize", _U32), ("dwYSize", _U32),
        ("dwXCountChars", _U32), ("dwYCountChars", _U32), ("dwFillAttribute", _U32),
        ("dwFlags", _U32), ("wShowWindow", _U16), ("cbReserved2", _U16),
        ("lpReserved2", _P), ("hStdInput", _P), ("hStdOutput", _P), ("hStdError", _P),
    ]


class _ProcessInformation(C.Structure):
    _fields_ = [("process", _P), ("thread", _P), ("pid", _U32), ("tid", _U32)]


class _OpenFileName(C.Structure):
    _fields_ = [
        ("lStructSize", _U32), ("hwndOwner", _P), ("hInstance", _P),
        ("lpstrFilter", _W), ("lpstrCustomFilter", _W), ("nMaxCustFilter", _U32),
        ("nFilterIndex", _U32), ("lpstrFile", _W), ("nMaxFile", _U32),
        ("lpstrFileTitle", _W), ("nMaxFileTitle", _U32), ("lpstrInitialDir", _W),
        ("lpstrTitle", _W), ("Flags", _U32), ("nFileOffset", _U16), ("nFileExtension", _U16),
        ("lpstrDefExt", _W), ("lCustData", C.c_ssize_t), ("lpfnHook", _P),
        ("lpTemplateName", _W), ("pvReserved", _P), ("dwReserved", _U32), ("FlagsEx", _U32),
    ]


def _bind(dll, name, result, *args):
    proc = getattr(dll, name)
    proc.restype, proc.argtypes = result, args
    return proc


def _bind_kernel(k):
    pu, ps, pm = C.POINTER(_U32), C.POINTER(_U16), C.POINTER(_MASK)
    for name, result, args in (
        ("GetActiveProcessorGroupCount", _U16, ()),
        ("GetProcessGroupAffinity", _I32, (_P, ps, ps)),
        ("GetProcessAffinityMask", _I32, (_P, pm, pm)),
        ("SetProcessAffinityMask", _I32, (_P, _MASK)),
        ("IsProcessInJob", _I32, (_P, _P, C.POINTER(_I32))),
        ("CreateFileW", _P, (_W, _U32, _U32, _P, _U32, _U32, _P)),
        ("GetFileType", _U32, (_P,)),
        ("GetDriveTypeW", _U32, (_W,)),
        ("GetVolumeInformationByHandleW", _I32, (_P, _W, _U32, pu, pu, pu, _W, _U32)),
        ("GetFinalPathNameByHandleW", _U32, (_P, _W, _U32, _U32)),
        ("GetFileInformationByHandleEx", _I32, (_P, _I32, _P, _U32)),
        ("SetFilePointerEx", _I32, (_P, C.c_int64, C.POINTER(C.c_int64), _U32)),
        ("ReadFile", _I32, (_P, _P, _U32, pu, _P)),
        ("GetSystemDirectoryW", _U32, (_W, _U32)),
        ("SetDllDirectoryW", _I32, (_W,)),
        ("CreateProcessW", _I32, (_W, _W, _P, _P, _I32, _U32, _P, _W,
                                 C.POINTER(_StartupInfo), C.POINTER(_ProcessInformation))),
        ("WaitForSingleObject", _U32, (_P, _U32)),
        ("GetProcessId", _U32, (_P,)),
        ("GetProcessTimes", _I32, (_P,) + (C.POINTER(_FileTime),) * 4),
        ("QueryFullProcessImageNameW", _I32, (_P, _U32, _W, pu)),
    ):
        _bind(k, name, result, *args)


def _group_masks(k, handle):
    image._require(k.GetActiveProcessorGroupCount() == 1)
    count, group = _U16(1), _U16(0xFFFF)
    image._require(k.GetProcessGroupAffinity(handle, C.byref(count), C.byref(group)) == 1
                   and (count.value, group.value) == (1, 0))
    current, system = _MASK(), _MASK()
    image._require(k.GetProcessAffinityMask(handle, C.byref(current), C.byref(system)) == 1
                   and k.GetActiveProcessorGroupCount() == 1 and 0 < current.value <= system.value <= _MAX_MASK
                   and not current.value & ~system.value)
    return current.value, system.value


def _process_identity(k, process):
    stamps = [_FileTime() for _ in range(4)]
    pid = k.GetProcessId(process)
    image._require(0 < pid <= 0xFFFFFFFF
                   and k.GetProcessTimes(process, *(C.byref(t) for t in stamps)) == 1)
    created = (stamps[0].high << 32) | stamps[0].low
    image._require(created > 0)
    return pid, created


def _verified(k, child, expected_path, requested, system):
    process, thread = child.process, child.thread
    image._require(image._owned(process) and image._owned(thread) and process != thread
                   and child.pid and child.tid and child.pid != k.GetCurrentProcessId()
                   and k.WaitForSingleObject(process, 0) == _WAIT_TIMEOUT)
    identity = _process_identity(k, process)
    image._require(identity[0] == child.pid and _group_masks(k, process) == (requested, system))
    buffer = C.create_unicode_buffer(512)
    size = _U32(len(buffer))
    image._require(k.QueryFullProcessImageNameW(process, 1, buffer, C.byref(size)) == 1
                   and 0 < size.value < len(buffer) and buffer[size.value] == "\0"
                   and buffer[:size.value] == expected_path)
    image._require(_process_identity(k, process) == identity
                   and k.WaitForSingleObject(process, 0) == _WAIT_TIMEOUT)
    return True


def _environment(environment):
    values = {}
    for key, value in environment.items():
        name = key.upper()
        image._require(name != "__COMPAT_LAYER" or not value)
        if not name or name.startswith(("_PYI_", "PYINSTALLER_")):
            continue
        image._require("=" not in key and "\0" not in key and "\0" not in value and name not in values)
        values[name] = key + "=" + value
    block = "\0".join(values[name] for name in sorted(values)) + "\0"
    return C.create_unicode_buffer(block if values else "\0")


@dataclass(frozen=True, repr=False)
class _Dispatch:
    app: str
    command: object
    cwd: str
    environment: object


@dataclass(frozen=True, repr=False)
class _Context:
    token: object
    current: int
    system: int


class _Windows:
    def __init__(self):
        self._token = token._windows_apis()
        self._k = self._token.kernel
        _bind_kernel(self._k)

    def context(self):
        current = self._k.GetCurrentProcess()
        job = _I32(-1)
        image._require(current == _CALLER
                       and self._k.IsProcessInJob(current, None, C.byref(job)) == 1 and job.value == 0)
        ordinary = admission._observe_ordinary(self._token)
        image._require(ordinary is not None)
        mask, system = _group_masks(self._k, current)
        return _Context(ordinary, mask, system)

    def choose(self):
        obj = C.WinDLL("comdlg32.dll", winmode=0x800)
        choose = _bind(obj, "GetOpenFileNameW", _I32, C.POINTER(_OpenFileName))
        error = _bind(obj, "CommDlgExtendedError", _U32)
        buffer = C.create_unicode_buffer(260)
        request = _OpenFileName()
        request.lStructSize = C.sizeof(request)
        request.lpstrFilter = "Windows 程序 (*.exe)\0*.exe\0\0"
        request.nFilterIndex = 1
        request.lpstrFile, request.nMaxFile = C.cast(buffer, _W), len(buffer)
        request.lpstrTitle = "选择你信任的本地 Windows 程序"
        request.Flags = (0x4 | 0x800 | 0x1000 | 0x80000 | 0x100000 | 0x2000000)
        # HIDEREADONLY, PATHMUSTEXIST, FILEMUSTEXIST, EXPLORER,
        # NODEREFERENCELINKS, DONTADDTORECENT. OFN_NOCHANGEDIR is ineffective
        # for GetOpenFileName: the dedicated process is disposable, all
        # subsequent paths are absolute, and the child's CWD is explicit.
        # No multi-select, shell launch, arguments, IPC, or supplied target.
        outcome = choose(C.byref(request))
        if outcome != 1:
            image._require(outcome == 0 and error() == 0)
            return None
        return image._open_image(self._k, buffer.value)

    def consent(self, picked, processor):
        user = C.WinDLL("user32.dll", winmode=0x800)
        prompt = _bind(user, "MessageBoxW", _I32, _P, _W, _W, _U32)
        body = (f"以当前普通权限启动你选中的程序？\n\n{picked.proof.dos}\n\n"
                f"仅为这次新建进程设置初始逻辑处理器 {processor}。"
                "程序可以在启动后自行改变亲和性，不会持续锁核。"
                "\n\n只启动你本人信任、了解来源的程序。")
        answer = prompt(None, body, "本机启动确认", 0x4 | 0x30 | 0x100 | 0x10000)
        # Zero is a dialog failure, not a choice. An unexpected button
        # result is likewise not evidence of either confirmation or refusal.
        image._require(answer in (_IDYES, _IDNO))
        return answer == _IDYES

    def recheck(self, picked):
        image._unchanged(self._k, picked)

    def prepare(self, picked):
        cwd = C.create_unicode_buffer(260)
        n = self._k.GetSystemDirectoryW(cwd, len(cwd))
        image._require(3 < n < len(cwd) and cwd[n] == "\0" and cwd.value[1:3] == ":\\"
                       and self._k.SetDllDirectoryW(None) == 1)
        return _Dispatch(picked.proof.volume_path, C.create_unicode_buffer(list2cmdline([picked.proof.dos])),
                         cwd.value, _environment(os.environ))

    def select(self, mask):
        image._require(self._k.SetProcessAffinityMask(_CALLER, mask) == 1)

    def dispatch(self, dispatch, child):
        startup = _StartupInfo()
        startup.cb = C.sizeof(startup)
        return self._k.CreateProcessW(dispatch.app, dispatch.command, None, None, False,
                                      _INHERIT_PARENT_AFFINITY | _CREATE_UNICODE_ENVIRONMENT,
                                      dispatch.environment, dispatch.cwd, C.byref(startup), C.byref(child)) == 1

    def verified(self, child, picked, bit, system):
        return _verified(self._k, child, picked.proof.native_path, bit, system)

    def close(self, handles):
        return image._close(self._k, handles)


def _attempt(native, processor, *, clock=monotonic):
    if type(processor) is not int or not 0 <= processor < 64:
        return LaunchStatus.NOT_STARTED
    bit = 1 << processor
    picked, started, created = None, False, False
    status = LaunchStatus.NOT_STARTED
    child = _ProcessInformation()
    try:
        initial = native.context()
        image._require(initial.current & bit == bit)
        picked = native.choose()
        if picked is None:
            return LaunchStatus.CANCELLED
        deadline = clock() + _CONSENT_SECONDS
        consent = native.consent(picked, processor)
        image._require(type(consent) is bool)
        if not consent:
            # Continue to cleanup outside the try rather than return the
            # result before knowing whether owned image handles closed.
            status = LaunchStatus.CANCELLED
        else:
            image._require(clock() < deadline and native.context() == initial)
            dispatch = native.prepare(picked)
            native.select(bit)
            native.recheck(picked)
            image._require(native.context() == _Context(initial.token, bit, initial.system)
                           and clock() < deadline)
            # Linearize once, before calling CreateProcessW. No retry,
            # elevation, child termination, post-launch set, or PID reopen.
            started = True
            status = LaunchStatus.UNCONFIRMED
            created = native.dispatch(dispatch, child) is True
            if created and native.verified(child, picked, bit, initial.system) is True:
                status = LaunchStatus.VERIFIED
    except (image._Rejected, token._Rejected, OSError, AttributeError, ValueError, C.ArgumentError):
        status = LaunchStatus.UNCONFIRMED if started else LaunchStatus.NOT_STARTED
    finally:
        handles = (picked.handles if picked is not None else [])
        if created:
            # Only a successful CreateProcessW output establishes ownership.
            # Avoid closing a handle twice even if a receipt is malformed.
            for handle in (child.process, child.thread):
                if image._owned(handle) and handle not in handles:
                    handles.append(handle)
        try:
            closed = native.close(handles) is True
        except (OSError, AttributeError, C.ArgumentError):
            closed = False
        if not closed:
            status = LaunchStatus.UNCONFIRMED if started else LaunchStatus.NOT_STARTED
    return status


def run_local_initial_affinity_once(processor):
    """Disabled until a trusted fixed launcher and native acceptance exist."""
    if (not _RELEASE_ENABLED or sys.platform != "win32" or C.sizeof(_P) != 8
            or sysconfig.get_platform() != "win-amd64"):
        return LaunchStatus.UNAVAILABLE
    global _ATTEMPTED
    with _LOCK:
        if _ATTEMPTED:
            return LaunchStatus.UNAVAILABLE
        _ATTEMPTED = True
    try:
        native = _Windows()
    except (OSError, AttributeError, C.ArgumentError):
        return LaunchStatus.UNAVAILABLE
    return _attempt(native, processor)
