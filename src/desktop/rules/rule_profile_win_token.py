"""Detached, query-only observations of the current Windows process token.

No result proves an interactive session, a profile path, consent, or
ownership. The queries are not an atomic token/desktop transaction; absence
of impersonation is observed only at the two current-thread checks.
"""

import ctypes
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class TokenReadStatus(Enum):
    OBSERVED_PROCESS_TOKEN = "observed_process_token"
    UNSUPPORTED_TOKEN = "unsupported_token"
    UNAVAILABLE = "unavailable"
    INVALID_NATIVE_EVIDENCE = "invalid_native_evidence"


@dataclass(frozen=True)
class ProcessTokenObservation:
    sid: str = field(repr=False)
    integrity_sid: str = field(repr=False)
    process_session: int = field(repr=False)
    token_session: int = field(repr=False)
    primary: bool
    elevated: bool
    thread_tokens_absent_at_checks: bool


@dataclass(frozen=True)
class TokenRead:
    status: TokenReadStatus
    _observation: ProcessTokenObservation | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Apis:
    kernel: object
    advapi: object
    last_error: Callable[[], int]


class _Rejected(Exception):
    def __init__(self, status):
        super().__init__(status.value)
        self.status = status


_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_TOKEN_QUERY = 0x0008
_ERROR_NO_TOKEN = 1008
_ERROR_INSUFFICIENT_BUFFER = 122
_TOKEN_USER = 1
_TOKEN_TYPE = 8
_TOKEN_SESSION = 12
_TOKEN_ELEVATION = 20
_TOKEN_INTEGRITY = 25
_MAX_SID_INFORMATION = 256
_PSEUDO_HANDLES = frozenset(_HANDLE(number).value for number in range(-6, 0))


class _SidAndAttributes(ctypes.Structure):
    # TOKEN_USER and TOKEN_MANDATORY_LABEL each wrap this same structure.
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", _DWORD)]


def _windows_apis():
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
    advapi = ctypes.WinDLL("advapi32.dll", winmode=0x800, use_last_error=True)
    handle_p = ctypes.POINTER(_HANDLE)
    dword_p = ctypes.POINTER(_DWORD)
    for library, name, result, arguments in (
            (kernel, "GetCurrentProcess", _HANDLE, []),
            (kernel, "GetCurrentThread", _HANDLE, []),
            (kernel, "GetCurrentProcessId", _DWORD, []),
            (kernel, "ProcessIdToSessionId", _BOOL, [_DWORD, dword_p]),
            (kernel, "CloseHandle", _BOOL, [_HANDLE]),
            (advapi, "OpenProcessToken", _BOOL, [_HANDLE, _DWORD, handle_p]),
            (advapi, "OpenThreadToken", _BOOL, [_HANDLE, _DWORD, _BOOL, handle_p]),
            (advapi, "GetTokenInformation", _BOOL, [_HANDLE, ctypes.c_int32, ctypes.c_void_p, _DWORD, dword_p])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return _Apis(kernel, advapi, ctypes.get_last_error)


def _owned(handle, borrowed):
    if not handle.value or handle.value in _PSEUDO_HANDLES or handle.value in borrowed:
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    return handle


def _close(apis, handle):
    # A single cleanup attempt on the exact handle returned by a successful
    # open. A failed CloseHandle is not a reason to try a numeric handle twice.
    if not apis.kernel.CloseHandle(handle):
        raise _Rejected(TokenReadStatus.UNAVAILABLE)


def _require_no_thread_token(apis, thread, borrowed):
    handle = _HANDLE()
    if not apis.advapi.OpenThreadToken(thread, _TOKEN_QUERY, 1, ctypes.byref(handle)):
        error = apis.last_error()
        if handle.value:
            raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
        if error != _ERROR_NO_TOKEN:
            raise _Rejected(TokenReadStatus.UNAVAILABLE)
        return
    _close(apis, _owned(handle, borrowed))
    raise _Rejected(TokenReadStatus.UNSUPPORTED_TOKEN)


def _information(apis, token, category, limit):
    buffer = ctypes.create_string_buffer(limit)
    used = _DWORD()
    if not apis.advapi.GetTokenInformation(token, category, buffer, limit, ctypes.byref(used)):
        error = apis.last_error()
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE if error == _ERROR_INSUFFICIENT_BUFFER
                        else TokenReadStatus.UNAVAILABLE)
    if not 0 < used.value <= limit:
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    return buffer, used.value


def _read_dword(apis, token, category):
    buffer, used = _information(apis, token, category, ctypes.sizeof(_DWORD))
    if used != ctypes.sizeof(_DWORD):
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    return _DWORD.from_buffer_copy(buffer).value


def _read_sid(apis, token, category):
    buffer, used = _information(apis, token, category, _MAX_SID_INFORMATION)
    structure_size = ctypes.sizeof(_SidAndAttributes)
    if used < structure_size:
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    pointer = _SidAndAttributes.from_buffer_copy(buffer).sid
    offset = pointer - ctypes.addressof(buffer) if pointer is not None else -1
    if not structure_size <= offset <= used - 8:
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    # Read the documented SID structure from the bounded buffer slice.
    # Never dereference the pointer or pass it to another native function.
    raw = buffer.raw
    revision, count = raw[offset:offset + 2]
    end = offset + 8 + 4 * count
    if revision != 1 or not 1 <= count <= 15 or end > used:
        raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
    authority = int.from_bytes(raw[offset + 2:offset + 8], "big")
    values = [int.from_bytes(raw[index:index + 4], "little") for index in range(offset + 8, end, 4)]
    return "-".join(map(str, ("S", revision, authority, *values)))


def read_process_token(*, apis=None):
    """Read only current-process token fields. Never create a full profile proof."""
    try:
        native = _windows_apis() if apis is None else apis
        thread = native.kernel.GetCurrentThread()
        process = native.kernel.GetCurrentProcess()
        pid = native.kernel.GetCurrentProcessId()
        if not thread or not process or type(pid) is not int or not 0 < pid < 2 ** 32:
            raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
        borrowed = (process, thread)
        _require_no_thread_token(native, thread, borrowed)
        token = _HANDLE()
        if not native.advapi.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            if token.value:
                raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
            raise _Rejected(TokenReadStatus.UNAVAILABLE)
        _owned(token, borrowed)
        try:
            user_sid = _read_sid(native, token, _TOKEN_USER)
            integrity_sid = _read_sid(native, token, _TOKEN_INTEGRITY)
            token_type = _read_dword(native, token, _TOKEN_TYPE)
            elevated = _read_dword(native, token, _TOKEN_ELEVATION)
            token_session = _read_dword(native, token, _TOKEN_SESSION)
            process_session = _DWORD(0xFFFFFFFF)
            if not native.kernel.ProcessIdToSessionId(pid, ctypes.byref(process_session)):
                raise _Rejected(TokenReadStatus.UNAVAILABLE)
            if (token_type not in (1, 2) or elevated not in (0, 1)
                    or token_session == 0xFFFFFFFF or process_session.value == 0xFFFFFFFF):
                raise _Rejected(TokenReadStatus.INVALID_NATIVE_EVIDENCE)
            if (user_sid in {"S-1-5-18", "S-1-5-19", "S-1-5-20"} or token_type != 1 or elevated
                    or integrity_sid != "S-1-16-8192" or token_session != process_session.value
                    or token_session == 0):
                raise _Rejected(TokenReadStatus.UNSUPPORTED_TOKEN)
        finally:
            _close(native, token)
        _require_no_thread_token(native, thread, borrowed)
        return TokenRead(TokenReadStatus.OBSERVED_PROCESS_TOKEN, ProcessTokenObservation(
            user_sid, integrity_sid, process_session.value, token_session,
            primary=token_type == 1, elevated=bool(elevated), thread_tokens_absent_at_checks=True,
        ))
    except _Rejected as rejected:
        return TokenRead(rejected.status)
    except (OSError, AttributeError, ctypes.ArgumentError):
        return TokenRead(TokenReadStatus.UNAVAILABLE)
