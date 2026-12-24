"""Keep an elevation helper's system-command children inside its lifetime."""

import ctypes
from ctypes import wintypes

from core.platform import system

JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _BasicLimitInformation(ctypes.Structure):
    # Win32 DWORD remains 32 bits even when a test imports this on Unix.
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


# Do not close this handle on a normal return from the server: the helper is a
# job member too, so closing it would terminate the helper before its response
# or exit status is delivered. The OS closes it when this process exits.
_helper_job = None


def _kernel32():
    library = ctypes.WinDLL(
        str(system.system_root() / "System32" / "kernel32.dll"),
        use_last_error=True,
    )
    library.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    library.CreateJobObjectW.restype = wintypes.HANDLE
    library.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, ctypes.c_uint32,
    ]
    library.SetInformationJobObject.restype = wintypes.BOOL
    library.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    library.AssignProcessToJobObject.restype = wintypes.BOOL
    library.GetCurrentProcess.argtypes = []
    library.GetCurrentProcess.restype = wintypes.HANDLE
    library.CloseHandle.argtypes = [wintypes.HANDLE]
    library.CloseHandle.restype = wintypes.BOOL
    return library


def contain_current_process():
    """Join a private kill-on-close job before the helper can spawn children.

    A NULL security-attributes pointer creates a non-inheritable job handle.
    Children inherit membership, not the handle; terminating the helper closes
    the last job handle and also terminates any still-running system commands.
    No breakaway flags are enabled. Failure prevents the helper from serving.
    """
    global _helper_job
    if _helper_job is not None:
        return
    kernel32 = _kernel32()
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        raise RuntimeError(f"无法创建系统命令作业（错误 {ctypes.get_last_error()}）。")
    try:
        limits = _ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits), ctypes.sizeof(limits)):
            raise RuntimeError(f"无法设置系统命令作业（错误 {ctypes.get_last_error()}）。")
        if not kernel32.AssignProcessToJobObject(handle, kernel32.GetCurrentProcess()):
            raise RuntimeError(f"无法约束授权子进程（错误 {ctypes.get_last_error()}）。")
    except Exception:
        # Assignment did not succeed, so this cannot terminate the helper.
        kernel32.CloseHandle(handle)
        raise
    _helper_job = handle


__all__ = ["contain_current_process"]
