"""Detached read-only observations of this Windows process/calling thread.

Visible station surfaces and the current input desktop are not a signal of
recent input, a foreground application, physical-console use or consent.
Two matching reads do not make the sampled Windows state atomic. This module
does not claim token identity, profile ownership, or authorization.
"""

import ctypes
from dataclasses import dataclass, field
from enum import Enum, IntEnum


class InteractiveReadStatus(Enum):
    OBSERVED = "observed"
    UNSUPPORTED_SESSION = "unsupported_session"
    UNAVAILABLE = "unavailable"
    INVALID_NATIVE_EVIDENCE = "invalid_native_evidence"
    UNSTABLE = "unstable"


class ConnectionState(IntEnum):
    ACTIVE = 0
    CONNECTED = 1
    CONNECT_QUERY = 2
    SHADOW = 3
    DISCONNECTED = 4
    IDLE = 5
    LISTEN = 6
    RESET = 7
    DOWN = 8
    INIT = 9


@dataclass(frozen=True)
class InteractiveObservation:
    process_session: int = field(repr=False)
    connection_state: ConnectionState
    visible_station: bool
    input_desktop: bool

    @property
    def active_session(self):
        return self.connection_state is ConnectionState.ACTIVE


@dataclass(frozen=True)
class InteractiveRead:
    status: InteractiveReadStatus
    _observation: InteractiveObservation | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Apis:
    kernel: object
    user: object
    wts: object


class _Rejected(Exception):
    def __init__(self, status):
        super().__init__(status.value)
        self.status = status


_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_INT = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_INVALID_HANDLE = _HANDLE(-1).value
_UOI_FLAGS = 1
_UOI_IO = 6
_WSF_VISIBLE = 1
_WTS_CONNECT_STATE = 8
_WTS_CURRENT_SERVER_HANDLE = None  # Local server only.


class _UserObjectFlags(ctypes.Structure):
    _fields_ = [("inherit", _BOOL), ("reserved", _BOOL), ("flags", _DWORD)]


def _windows_apis():
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800)
    user = ctypes.WinDLL("user32.dll", winmode=0x800)
    wts = ctypes.WinDLL("wtsapi32.dll", winmode=0x800)
    dword_p = ctypes.POINTER(_DWORD)
    for library, name, result, arguments in (
            (kernel, "GetCurrentProcessId", _DWORD, []),
            (kernel, "GetCurrentThreadId", _DWORD, []),
            (kernel, "ProcessIdToSessionId", _BOOL, [_DWORD, dword_p]),
            (user, "GetProcessWindowStation", _HANDLE, []),
            (user, "GetThreadDesktop", _HANDLE, [_DWORD]),
            (user, "GetUserObjectInformationW", _BOOL, [_HANDLE, _INT, ctypes.c_void_p, _DWORD, dword_p]),
            (wts, "WTSQuerySessionInformationW", _BOOL,
             [_HANDLE, _DWORD, _INT, ctypes.POINTER(ctypes.c_void_p), dword_p]),
            (wts, "WTSFreeMemory", None, [ctypes.c_void_p])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return _Apis(kernel, user, wts)


def _connection_state(apis, session):
    data, size = ctypes.c_void_p(), _DWORD()
    if not apis.wts.WTSQuerySessionInformationW(
            _WTS_CURRENT_SERVER_HANDLE, session, _WTS_CONNECT_STATE, ctypes.byref(data), ctypes.byref(size)):
        # A failed call does not attest ownership of a returned allocation.
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE if data.value
                        else InteractiveReadStatus.UNAVAILABLE)
    if not data.value or data.value == _INVALID_HANDLE:
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
    try:
        # A successful call supplies its own allocation. Only inspect a
        # correctly sized, aligned WTS_CONNECTSTATE_CLASS value.
        if size.value != ctypes.sizeof(_INT) or data.value % ctypes.alignment(_INT):
            raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
        observed = ctypes.cast(data, ctypes.POINTER(_INT)).contents.value
        try:
            return ConnectionState(observed)
        except ValueError:
            raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE) from None
    finally:
        apis.wts.WTSFreeMemory(data)


def _user_object(apis, handle, index, output):
    size, expected = _DWORD(), ctypes.sizeof(output)
    if not apis.user.GetUserObjectInformationW(
            handle, index, ctypes.byref(output), expected, ctypes.byref(size)):
        raise _Rejected(InteractiveReadStatus.UNAVAILABLE)
    if size.value != expected:
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
    return output


def _sample(apis):
    pid, tid = apis.kernel.GetCurrentProcessId(), apis.kernel.GetCurrentThreadId()
    if not all(type(value) is int and 0 < value < 2 ** 32 for value in (pid, tid)):
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
    session = _DWORD(0xFFFFFFFF)
    if not apis.kernel.ProcessIdToSessionId(pid, ctypes.byref(session)):
        raise _Rejected(InteractiveReadStatus.UNAVAILABLE)
    if session.value == 0xFFFFFFFF:
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
    if session.value == 0:
        raise _Rejected(InteractiveReadStatus.UNSUPPORTED_SESSION)

    # These identifiers are borrowed from this process and the calling
    # thread. Retain them only for this read; do not close, switch or export.
    station = apis.user.GetProcessWindowStation()
    if not station or station == _INVALID_HANDLE:
        raise _Rejected(InteractiveReadStatus.UNAVAILABLE)
    desktop = apis.user.GetThreadDesktop(tid)
    if not desktop or desktop == _INVALID_HANDLE:
        raise _Rejected(InteractiveReadStatus.UNAVAILABLE)

    state = _connection_state(apis, session.value)
    flags = _user_object(apis, station, _UOI_FLAGS, _UserObjectFlags())
    if flags.reserved:
        raise _Rejected(InteractiveReadStatus.INVALID_NATIVE_EVIDENCE)
    receiving = _user_object(apis, desktop, _UOI_IO, _BOOL()).value
    return pid, tid, station, desktop, InteractiveObservation(
        session.value, state, bool(flags.flags & _WSF_VISIBLE), bool(receiving),
    )


def read_interactive_session(*, apis=None):
    """Sample only the current process/calling thread; injection is for tests."""
    try:
        native = _windows_apis() if apis is None else apis
        before, after = _sample(native), _sample(native)
        if before != after:
            return InteractiveRead(InteractiveReadStatus.UNSTABLE)
        return InteractiveRead(InteractiveReadStatus.OBSERVED, after[-1])
    except _Rejected as error:
        return InteractiveRead(error.status)
    except (OSError, AttributeError, ctypes.ArgumentError):
        return InteractiveRead(InteractiveReadStatus.UNAVAILABLE)
