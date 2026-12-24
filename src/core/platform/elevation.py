"""On-demand Windows elevation transport.

The normal desktop process keeps ownership of user files, backups, validation
and read-back.  When one already validated write primitive is refused with a
structured access-denied result and the target state is still unchanged, this
module starts a short-lived helper through ShellExecuteExW(verb="runas").

The helper and the desktop process talk over a single-instance local named
pipe.  The server DACL only grants the current user, remote clients are
rejected, the peer PID/creation time and user SID/session are verified on both
ends, messages are length-bounded JSON with a one-time request id and a
monotonic sequence number, and the session expires.  No pickle, eval, shell,
HTTP or guessable-token file is used.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.common.validation import GUID_PATTERN, validate_plan_name

PROTOCOL_VERSION = 1
MAX_MESSAGE = 64 * 1024
MAX_RESULT_MESSAGE = 1024
SESSION_TTL_SECONDS = 300
# Release gate. A preference, CLI argument or JS request cannot opt the
# helper into cross-batch reuse before its independent review is complete.
ENTRY_AUTHORIZATION_AVAILABLE = False
CONNECT_TIMEOUT_SECONDS = 25
REQUEST_TIMEOUT_SECONDS = 60
STAGING_ID = r"^[0-9a-f]{32}$"
PIPE_PREFIX = "PowerPlanManager-Elevation-"

ERROR_SUCCESS = 0
ERROR_ACCESS_DENIED = 5
ERROR_FILE_NOT_FOUND = 2
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_BUSY = 231
ERROR_PIPE_CONNECTED = 535
ERROR_PIPE_NOT_CONNECTED = 233
ERROR_CANCELLED = 1223
ERROR_ACCESS_DISABLED_BY_POLICY = 1260
ERROR_PRIVILEGE_NOT_HELD = 1314

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_USER_INFO = 1
TOKEN_SESSION_ID_INFO = 12
TOKEN_ELEVATION_INFO = 20

PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
NMPWAIT_USE_DEFAULT_WAIT = 0x00000000

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

SEE_MASK_NOCLOSEPROCESS = 0x00000040
SEE_MASK_NOASYNC = 0x00000100
SEE_MASK_FLAG_NO_UI = 0x00000400
SW_HIDE = 0

STILL_ACTIVE = 259
INFINITE = 0xFFFFFFFF

SESSION_FIELDS = (
    "operation", "plan_id", "new_id", "name", "group_id", "setting_id",
    "staging_id", "batch_digest",
)
REQUIRED_FIELDS = {
    "activate": {"plan_id"},
    "copy": {"plan_id", "new_id", "name"},
    "rename": {"plan_id", "name"},
    "delete": {"plan_id"},
    "import": {"new_id", "staging_id"},
    "export": {"plan_id"},
    "save": {"plan_id", "group_id", "setting_id"},
    "saveBatch": {"plan_id", "batch_digest"},
    "visibility": {"group_id", "setting_id"},
    # v0.5.0 F01: one session duplicates the bound base plan into the bound
    # new GUID, names it, batch-writes settings of that new plan only and may
    # activate it.  Every setting write is still re-validated by the helper.
    "preset": {"plan_id", "new_id", "name"},
    "draftCopy": {"plan_id", "new_id", "name", "batch_digest"},
    # Read-only wake timers and sleep requests.
    "diagnostics": set(),
}
if ENTRY_AUTHORIZATION_AVAILABLE:
    REQUIRED_FIELDS["professional"] = set()
ALLOWED_OPERATIONS = frozenset(REQUIRED_FIELDS)


class ElevationError(RuntimeError):
    """Base error with a structured code for the desktop bridge."""

    code = "elevation_error"
    unconfirmed = False

    def __init__(self, message: str, *, code: str | None = None,
                 unconfirmed: bool | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code
        if unconfirmed is not None:
            self.unconfirmed = unconfirmed

    def with_context(self, text: str) -> "ElevationError":
        return ElevationError(
            f"{text}\n{self}", code=self.code, unconfirmed=self.unconfirmed
        )


class ElevationCancelled(ElevationError):
    code = "cancelled"


class ElevationStartFailed(ElevationError):
    code = "start_failed"


class ElevationConnectTimeout(ElevationError):
    code = "connect_timeout"


class ElevationExecutionTimeout(ElevationError):
    code = "execution_timeout"
    unconfirmed = True


class ElevationCrashed(ElevationError):
    code = "crashed"
    unconfirmed = True


class ElevationProtocolError(ElevationError):
    code = "protocol_error"


class ElevationDenied(ElevationError):
    code = "access_denied"


class ElevationPolicyDenied(ElevationError):
    code = "policy_denied"


class ElevationValidationError(ElevationError):
    code = "validation"


class OperationStateChanged(ElevationError):
    code = "state_changed"


class ElevationUnconfirmed(ElevationError):
    code = "unconfirmed"
    unconfirmed = True


class PrimitiveDenied(ElevationError):
    """A single primitive failed; no whole-business retry is implied."""


class PipeClosed(Exception):
    """The local pipe closed or a partial frame was received."""


CODE_ERRORS = {
    "cancelled": ElevationCancelled,
    "start_failed": ElevationStartFailed,
    "connect_timeout": ElevationConnectTimeout,
    "execution_timeout": ElevationExecutionTimeout,
    "crashed": ElevationCrashed,
    "protocol_error": ElevationProtocolError,
    "access_denied": ElevationDenied,
    "policy_denied": ElevationPolicyDenied,
    "validation": ElevationValidationError,
    "state_changed": OperationStateChanged,
    "unconfirmed": ElevationUnconfirmed,
}


def error_from_code(code: str, message: str, unconfirmed: bool = False
                    ) -> ElevationError:
    error_type = CODE_ERRORS.get(code, ElevationDenied)
    if code in ("execution_timeout", "crashed", "unconfirmed"):
        unconfirmed = True
    return error_type(message, code=code, unconfirmed=unconfirmed)


def _is_guid(value: Any) -> bool:
    return isinstance(value, str) and bool(GUID_PATTERN.fullmatch(value))


@dataclass(frozen=True)
class SessionConfig:
    """The single operation this helper session is bound to."""

    operation: str
    plan_id: str | None = None
    new_id: str | None = None
    name: str | None = None
    group_id: str | None = None
    setting_id: str | None = None
    staging_id: str | None = None
    batch_digest: str | None = None

    def validate(self) -> "SessionConfig":
        if self.operation not in ALLOWED_OPERATIONS:
            raise ElevationValidationError("授权操作类型无效。")
        required = REQUIRED_FIELDS[self.operation]
        values = {field: getattr(self, field) for field in SESSION_FIELDS}
        for field in SESSION_FIELDS:
            if field == "operation":
                continue
            if field not in required and values[field] is not None:
                raise ElevationValidationError(f"授权会话包含不允许的字段：{field}。")
        for field in required:
            if values[field] is None:
                raise ElevationValidationError(f"授权会话缺少字段：{field}。")
        for field in ("plan_id", "new_id", "group_id", "setting_id"):
            value = values[field]
            if (field == "setting_id" and value == ""
                    and self.operation == "visibility"):
                continue
            if value is not None and not _is_guid(value):
                raise ElevationValidationError("授权会话中的 GUID 无效。")
        if self.setting_id is not None and self.setting_id == "":
            # Only group-level visibility entries have an empty setting id.
            if self.operation != "visibility":
                raise ElevationValidationError("授权会话中的设置 GUID 无效。")
        if self.name is not None:
            validate_plan_name(self.name)
        if self.operation in ("preset", "draftCopy") and self.plan_id.lower() == self.new_id.lower():
            raise ElevationValidationError("预设必须创建独立计划。")
        if self.batch_digest is not None and (
                not isinstance(self.batch_digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.batch_digest)):
            raise ElevationValidationError("授权清单摘要无效。")
        if self.staging_id is not None and not re.fullmatch(
                STAGING_ID, self.staging_id):
            raise ElevationValidationError("授权暂存标识无效。")
        return self

    def to_mapping(self) -> dict[str, Any]:
        return {field: getattr(self, field) for field in SESSION_FIELDS}

    @classmethod
    def from_mapping(cls, mapping: dict[str, Any]) -> "SessionConfig":
        if not isinstance(mapping, dict) or set(mapping) != set(SESSION_FIELDS):
            raise ElevationValidationError("授权会话字段不完整或包含未知字段。")
        return cls(**mapping).validate()


def is_process_elevated() -> bool:
    """Return whether this process token is elevated. Read-only token query."""
    identity = _token_information(TOKEN_ELEVATION_INFO, TOKEN_ELEVATION)
    return bool(identity.TokenIsElevated)


# ---------------------------------------------------------------------------
# Small Win32 layer (kept explicit so tests can exercise the real objects)
# ---------------------------------------------------------------------------

class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", wintypes.LPVOID),
        ("Attributes", wintypes.DWORD),
    ]


class TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", SID_AND_ATTRIBUTES)]


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", wintypes.LPVOID),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _load_system_dll(name: str):
    """Load a DLL from the absolute System32 path when available."""
    root = os.environ.get("SystemRoot")
    if root:
        candidate = Path(root) / "System32" / name
        if candidate.is_file():
            return ctypes.WinDLL(str(candidate), use_last_error=True)
    return ctypes.WinDLL(name, use_last_error=True)


_kernel32 = _load_system_dll("kernel32.dll")
_advapi32 = _load_system_dll("advapi32.dll")
_shell32 = _load_system_dll("shell32.dll")

_kernel32.CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    ctypes.POINTER(SECURITY_ATTRIBUTES),
]
_kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
_kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
_kernel32.ConnectNamedPipe.restype = wintypes.BOOL
_kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
_kernel32.DisconnectNamedPipe.restype = wintypes.BOOL
_kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_kernel32.WaitNamedPipeW.restype = wintypes.BOOL
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.ReadFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
_kernel32.ReadFile.restype = wintypes.BOOL
_kernel32.WriteFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
_kernel32.WriteFile.restype = wintypes.BOOL
_kernel32.GetNamedPipeClientProcessId.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
]
_kernel32.GetNamedPipeClientProcessId.restype = wintypes.BOOL
_kernel32.GetNamedPipeServerProcessId.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
]
_kernel32.GetNamedPipeServerProcessId.restype = wintypes.BOOL
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_advapi32.OpenProcessToken.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
_advapi32.GetTokenInformation.restype = wintypes.BOOL
_kernel32.ProcessIdToSessionId.argtypes = [
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]
_kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
_kernel32.GetProcessTimes.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
    ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
]
_kernel32.GetProcessTimes.restype = wintypes.BOOL
_kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
_kernel32.GetProcessId.restype = wintypes.DWORD
_kernel32.GetExitCodeProcess.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
]
_kernel32.GetExitCodeProcess.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateProcess.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.LocalFree.argtypes = [wintypes.LPVOID]
_kernel32.LocalFree.restype = wintypes.LPVOID
_advapi32.ConvertSidToStringSidW.argtypes = [
    wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)
]
_advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.DWORD),
]
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
_shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
_shell32.ShellExecuteExW.restype = wintypes.BOOL


def _token_handle(pid: int = 0) -> wintypes.HANDLE:
    if pid:
        process = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not process:
            raise ElevationError(f"无法打开进程 {pid} 以校验身份。")
        owns_process = True
    else:
        process = _kernel32.GetCurrentProcess()
        owns_process = False
    token = wintypes.HANDLE()
    try:
        if not _advapi32.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
            raise ElevationError("无法读取进程令牌以校验身份。")
        return token
    finally:
        if owns_process:
            _kernel32.CloseHandle(process)


def _token_information(info_class: int, structure):
    token = _token_handle()
    try:
        size = wintypes.DWORD(0)
        _advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
        if not size.value:
            raise ElevationError("无法读取进程令牌信息。")
        buffer = ctypes.create_string_buffer(size.value)
        if not _advapi32.GetTokenInformation(
                token, info_class, buffer, size.value, ctypes.byref(size)):
            raise ElevationError("无法读取进程令牌信息。")
        return ctypes.cast(buffer, ctypes.POINTER(structure)).contents
    finally:
        _kernel32.CloseHandle(token)


def _sid_string(pid: int = 0) -> str:
    token = _token_handle(pid)
    try:
        size = wintypes.DWORD(0)
        _advapi32.GetTokenInformation(token, TOKEN_USER_INFO, None, 0, ctypes.byref(size))
        if not size.value:
            raise ElevationError("无法读取用户标识。")
        buffer = ctypes.create_string_buffer(size.value)
        if not _advapi32.GetTokenInformation(
                token, TOKEN_USER_INFO, buffer, size.value, ctypes.byref(size)):
            raise ElevationError("无法读取用户标识。")
        user = ctypes.cast(buffer, ctypes.POINTER(TOKEN_USER)).contents
        text = wintypes.LPWSTR()
        if not _advapi32.ConvertSidToStringSidW(user.User.Sid, ctypes.byref(text)):
            raise ElevationError("无法转换用户标识。")
        try:
            return text.value
        finally:
            _kernel32.LocalFree(text)
    finally:
        _kernel32.CloseHandle(token)


def _process_creation_time(handle: wintypes.HANDLE) -> int:
    creation = FILETIME()
    exit_time = FILETIME()
    kernel = FILETIME()
    user = FILETIME()
    if not _kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_time),
            ctypes.byref(kernel), ctypes.byref(user)):
        raise ElevationError("无法读取进程创建时间。")
    return (creation.dwHighDateTime << 32) | creation.dwLowDateTime


def process_identity(pid: int) -> dict[str, Any]:
    """Read-only identity of a process: user SID, session and creation time."""
    process = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        raise ElevationError(f"无法打开进程 {pid} 以校验身份。")
    try:
        session = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)):
            raise ElevationError("无法读取进程会话。")
        return {
            "pid": pid,
            "sid": _sid_string(pid),
            "session": int(session.value),
            "created": _process_creation_time(process),
        }
    finally:
        _kernel32.CloseHandle(process)


def current_identity() -> dict[str, Any]:
    return process_identity(os.getpid())


def _close(handle) -> None:
    if handle:
        _kernel32.CloseHandle(handle)


def close_handle(handle) -> None:
    _close(handle)


def disconnect_pipe(handle) -> None:
    if handle:
        _kernel32.DisconnectNamedPipe(handle)


def terminate_current_process(exit_code: int) -> None:
    _kernel32.TerminateProcess(_kernel32.GetCurrentProcess(), int(exit_code))


def _pipe_path(name: str) -> str:
    return "\\\\.\\pipe\\" + name


def new_pipe_name() -> str:
    return PIPE_PREFIX + uuid.uuid4().hex


def _security_attributes(sid: str):
    # The GUI runs at medium integrity; an elevated helper must explicitly
    # label its own pipe medium while retaining the same-user DACL and PID
    # verification. Low-integrity callers still cannot write to it.
    sddl = f"D:P(A;;GA;;;{sid})S:(ML;;NW;;;ME)"
    descriptor = wintypes.LPVOID()
    size = wintypes.DWORD(0)
    if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), ctypes.byref(size)):
        raise ElevationStartFailed("无法创建授权通道的安全描述符。")
    attributes = SECURITY_ATTRIBUTES(
        ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False
    )
    return attributes, descriptor


def create_server_pipe(name: str, *, buffer_size: int = MAX_MESSAGE):
    """Create the single local pipe instance with a current-user-only DACL."""
    identity = current_identity()
    attributes, descriptor = _security_attributes(identity["sid"])
    try:
        handle = _kernel32.CreateNamedPipeW(
            _pipe_path(name),
            PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT
            | PIPE_REJECT_REMOTE_CLIENTS,
            1, buffer_size, buffer_size, 0, ctypes.byref(attributes),
        )
    finally:
        _kernel32.LocalFree(descriptor)
    if not handle or handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        raise ElevationStartFailed(
            f"无法创建本地授权通道（系统错误 {error}）。"
        )
    return handle


def connect_server_pipe(handle) -> None:
    if _kernel32.ConnectNamedPipe(handle, None):
        return
    error = ctypes.get_last_error()
    if error == ERROR_PIPE_CONNECTED:
        return
    raise ElevationCrashed(
        f"授权通道未能接受连接（系统错误 {error}）。", code="crashed",
        unconfirmed=True,
    )


def _read_exact(handle, size: int) -> bytes:
    chunks = []
    remaining = size
    while remaining:
        buffer = ctypes.create_string_buffer(remaining)
        read = wintypes.DWORD(0)
        if not _kernel32.ReadFile(
                handle, buffer, remaining, ctypes.byref(read), None):
            error = ctypes.get_last_error()
            if error in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED):
                raise PipeClosed()
            raise ElevationProtocolError(
                f"读取本地授权通道失败（系统错误 {error}）。"
            )
        if read.value == 0:
            raise PipeClosed()
        chunks.append(buffer.raw[:read.value])
        remaining -= read.value
    return b"".join(chunks)


def _write_all(handle, data: bytes) -> None:
    offset = 0
    while offset < len(data):
        chunk = data[offset:]
        buffer = ctypes.create_string_buffer(chunk, len(chunk))
        written = wintypes.DWORD(0)
        if not _kernel32.WriteFile(
                handle, buffer, len(chunk), ctypes.byref(written), None):
            error = ctypes.get_last_error()
            if error in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED):
                raise PipeClosed()
            raise ElevationProtocolError(
                f"写入本地授权通道失败（系统错误 {error}）。"
            )
        if written.value == 0:
            raise PipeClosed()
        offset += written.value


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key}")
        result[key] = value
    return result


def decode_json(payload: bytes) -> Any:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ElevationProtocolError("授权消息不是有效 UTF-8。") from error
    try:
        return json.loads(
            text, object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (ValueError, TypeError) as error:
        raise ElevationProtocolError("授权消息不是有效 JSON。") from error


def encode_frame(message: dict[str, Any], limit: int = MAX_MESSAGE) -> bytes:
    if not isinstance(message, dict):
        raise ElevationProtocolError("授权消息必须是对象。")
    try:
        payload = json.dumps(
            message, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ElevationProtocolError("授权消息无法序列化。") from error
    if not payload or len(payload) > limit:
        raise ElevationProtocolError("授权消息长度超出限制。")
    return struct.pack("<I", len(payload)) + payload


def write_frame(handle, message: dict[str, Any],
                limit: int = MAX_MESSAGE) -> None:
    _write_all(handle, encode_frame(message, limit))


def read_frame(handle, limit: int = MAX_MESSAGE) -> dict[str, Any]:
    header = _read_exact(handle, 4)
    (length,) = struct.unpack("<I", header)
    if length < 2 or length > limit:
        raise ElevationProtocolError("授权消息长度无效。")
    message = decode_json(_read_exact(handle, length))
    if not isinstance(message, dict):
        raise ElevationProtocolError("授权消息必须是对象。")
    return message


def connect_pipe(name: str, *, expected_server_pid: int,
                 timeout: float = CONNECT_TIMEOUT_SECONDS,
                 access: int | None = None) -> wintypes.HANDLE:
    """Connect to the local helper pipe and verify who owns the server end."""
    deadline = time.monotonic() + timeout
    path = _pipe_path(name)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ElevationConnectTimeout(
                "Windows 授权进程未在限定时间内建立本地通道。"
            )
        ctypes.set_last_error(0)
        if _kernel32.WaitNamedPipeW(path, int(remaining * 1000)):
            break
        error = ctypes.get_last_error()
        if error not in (ERROR_FILE_NOT_FOUND, ERROR_PIPE_BUSY):
            raise ElevationStartFailed(
                f"无法连接 Windows 授权通道（系统错误 {error}）。"
            )
        time.sleep(0.05)
    ctypes.set_last_error(0)
    parent = current_identity()
    try:
        server = process_identity(expected_server_pid)
    except ElevationError:
        server = None
    if server is not None and (
            server["sid"] != parent["sid"]
            or server["session"] != parent["session"]):
        raise ElevationProtocolError(
            "Windows 授权进程与当前用户或会话不一致，已拒绝跨账户授权。"
        )
    handle = _kernel32.CreateFileW(
        path,
        GENERIC_READ | GENERIC_WRITE if access is None else access,
        0, None, OPEN_EXISTING, 0, None
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        raise ElevationStartFailed(
            f"无法打开 Windows 授权通道（系统错误 {error}）。"
        )
    try:
        server_pid = wintypes.DWORD(0)
        if not _kernel32.GetNamedPipeServerProcessId(
                handle, ctypes.byref(server_pid)):
            raise ElevationProtocolError("无法确认授权通道的服务端进程。")
        if server_pid.value != expected_server_pid:
            raise ElevationProtocolError("授权通道服务端进程与启动的 helper 不一致。")
        server = process_identity(server_pid.value)
        if (server["sid"] != parent["sid"]
                or server["session"] != parent["session"]):
            raise ElevationProtocolError(
                "授权进程与当前用户或会话不一致，已拒绝连接。"
            )
        return handle
    except Exception:
        _close(handle)
        raise


def verify_client(handle, config, session_id: str, parent_pid: int,
                  parent_created: int) -> dict[str, Any]:
    """Read-only server-side peer verification; rejects cross-account clients."""
    pid = wintypes.DWORD(0)
    if not _kernel32.GetNamedPipeClientProcessId(handle, ctypes.byref(pid)):
        raise ElevationProtocolError("无法确认授权通道的客户端进程。")
    if pid.value != parent_pid:
        raise ElevationProtocolError("授权通道客户端 PID 与预期父进程不一致。")
    own = current_identity()
    client = process_identity(pid.value)
    if client["sid"] != own["sid"] or client["session"] != own["session"]:
        raise ElevationProtocolError(
            "授权通道客户端与本进程不是同一用户或会话，已拒绝执行。"
        )
    if client["created"] != parent_created:
        raise ElevationProtocolError("授权通道客户端创建时间不一致，疑似 PID 重用。")
    return client


class HelperProcess:
    """Owned elevated helper process handle with bounded cleanup."""

    def __init__(self, handle, pid: int):
        self.handle = handle
        self.pid = pid
        self._closed = False

    def wait(self, milliseconds: int) -> bool:
        if not self.handle:
            return False  # A discarded handle is not proof of child exit.
        return _kernel32.WaitForSingleObject(
            self.handle, milliseconds
        ) == 0

    def exit_code(self) -> int | None:
        if not self.handle:
            return None
        code = wintypes.DWORD(0)
        if not _kernel32.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            return None
        return int(code.value)

    def is_alive(self) -> bool:
        code = self.exit_code()
        return code == STILL_ACTIVE

    def terminate(self) -> None:
        if self.handle and self.is_alive():
            _kernel32.TerminateProcess(self.handle, 1)

    def close(self) -> None:
        if self._closed:
            return
        if self.handle and not _kernel32.CloseHandle(self.handle):
            raise OSError("Unable to close the verified helper handle.")
        self.handle = None
        self._closed = True


# Retain exact owned handles on uncertain teardown. They are never reopened
# by PID, discarded merely on TerminateProcess, or waited on indefinitely.
# This is process-local evidence: the operating system closes our handles
# when this desktop exits. It is not a fence against an orphan after exit.
@dataclass
class _HelperDrainRecord:
    process: HelperProcess
    closing: bool = True
    confirmed: bool = False


_DEFERRED_HELPERS: dict[int, _HelperDrainRecord] = {}
_HELPER_DRAIN_LOCK = threading.Lock()
_helper_handle_unavailable = False


def _wait_proved_exit(process: HelperProcess, milliseconds: int) -> bool:
    try:
        return process.wait(milliseconds) is True
    except Exception:
        return False


def _close_proved(process: HelperProcess) -> bool:
    try:
        process.close()
        return True
    except Exception:
        return False


def _register_helper_close(process: HelperProcess) -> tuple[_HelperDrainRecord, bool]:
    with _HELPER_DRAIN_LOCK:
        current = _DEFERRED_HELPERS.get(id(process))
        if current is not None:
            return current, False
        record = _HelperDrainRecord(process)
        _DEFERRED_HELPERS[id(process)] = record
        return record, True


def _finish_helper(process: HelperProcess, first_wait: int, *,
                   registered: _HelperDrainRecord | None = None) -> tuple[bool, bool]:
    if registered is None:
        record, owns_close = _register_helper_close(process)
        if not owns_close:
            return False, False
    else:
        record = registered
    drained = False
    try:
        exited_before_termination = _wait_proved_exit(process, first_wait)
        exited = exited_before_termination
        if not exited:
            try:
                process.terminate()
            except Exception:
                pass  # A failed termination attempt is not exit proof.
            exited = _wait_proved_exit(process, 1000)
        drained = exited and _close_proved(process)
        return drained, exited_before_termination
    finally:
        with _HELPER_DRAIN_LOCK:
            record.closing = False
            record.confirmed = drained
            if drained:
                del _DEFERRED_HELPERS[id(process)]


def helper_drain_status() -> str:
    """Nonblocking reap; a currently closing handle belongs only to its owner."""
    with _HELPER_DRAIN_LOCK:
        for identity, record in tuple(_DEFERRED_HELPERS.items()):
            if not record.closing and _wait_proved_exit(record.process, 0) and _close_proved(record.process):
                record.confirmed = True
                del _DEFERRED_HELPERS[identity]
        if _DEFERRED_HELPERS:
            return "pending"
        return "unverifiable" if _helper_handle_unavailable else "drained"


def helper_drain_confirmed() -> bool:
    return helper_drain_status() == "drained"


def _note_missing_helper_handle():
    global _helper_handle_unavailable
    with _HELPER_DRAIN_LOCK:
        _helper_handle_unavailable = True


def _helper_command(config: SessionConfig, pipe_name: str, session_id: str,
                    expires: int, parent_pid: int,
                    parent_created: int) -> tuple[str, str, str | None]:
    arguments = [
        "--elevation-helper",
        "--pipe", pipe_name,
        "--session", session_id,
        "--expires", str(expires),
        "--parent-pid", str(parent_pid),
        "--parent-created", str(parent_created),
        "--operation", config.operation,
    ]
    for field in SESSION_FIELDS:
        value = getattr(config, field)
        if field == "operation" or value is None:
            continue
        # The equals form preserves names beginning with a dash as data.
        arguments.append("--" + field.replace("_", "-") + "=" + value)
    source_root = str(Path(__file__).resolve().parents[2])
    frozen = bool(getattr(sys, "frozen", False))
    executable = sys.executable
    if frozen:
        parameters = subprocess.list2cmdline(arguments)
        return executable, parameters, None
    parameters = subprocess.list2cmdline(
        ["-m", "desktop.helper", *arguments]
    )
    return executable, parameters, source_root


def launch_helper(config: SessionConfig, pipe_name: str, session_id: str,
                  expires: int) -> HelperProcess:
    """Start one hidden, elevated helper via ShellExecuteExW(verb=runas)."""
    parent = current_identity()
    executable, parameters, directory = _helper_command(
        config, pipe_name, session_id, expires, os.getpid(), parent["created"]
    )
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    info.fMask = (SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
                  | SEE_MASK_NOASYNC)
    info.lpVerb = "runas"
    info.lpFile = executable
    info.lpParameters = parameters
    info.lpDirectory = directory
    info.nShow = SW_HIDE
    ctypes.set_last_error(0)
    if not _shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == ERROR_CANCELLED:
            raise ElevationCancelled(
                "已取消 Windows 授权，未执行写入；草稿已保留。"
            )
        raise ElevationStartFailed(
            f"无法启动 Windows 授权进程（系统错误 {error}），未执行写入。"
        )
    if not info.hProcess:
        # LastError is meaningful only when ShellExecuteEx returned failure.
        # Success without an owned process handle is not UAC cancellation.
        _note_missing_helper_handle()
        raise ElevationStartFailed("Windows 授权进程未返回有效句柄。")
    process = HelperProcess(info.hProcess, 0)
    try:
        process.pid = int(_kernel32.GetProcessId(info.hProcess))
    except BaseException:
        _finish_helper(process, 0)
        raise
    if not process.pid:
        _finish_helper(process, 0)
        raise ElevationStartFailed("无法获取 Windows 授权进程标识。")
    return process


def request_message(session_id: str, seq: int, expires: int, command: str,
                    payload: dict[str, Any]) -> dict[str, Any]:
    if not _is_guid(session_id):
        raise ElevationProtocolError("授权会话标识无效。")
    if not isinstance(seq, int) or seq < 1:
        raise ElevationProtocolError("授权请求序号无效。")
    if not isinstance(command, str) or not command:
        raise ElevationProtocolError("授权命令无效。")
    if not isinstance(payload, dict):
        raise ElevationProtocolError("授权请求内容无效。")
    return {
        "Version": PROTOCOL_VERSION,
        "SessionId": session_id,
        "Seq": seq,
        "RequestId": str(uuid.uuid4()),
        "Expires": int(expires),
        "Command": command,
        "Payload": payload,
    }


RESPONSE_FIELDS = {
    "Version", "RequestId", "Ok", "Result", "Code", "Message", "Unconfirmed",
}


def response_message(request_id: str, *, ok: bool,
                     result: dict[str, Any] | None = None, code: str = "",
                     message: str = "", unconfirmed: bool = False
                     ) -> dict[str, Any]:
    return {
        "Version": PROTOCOL_VERSION,
        "RequestId": request_id,
        "Ok": bool(ok),
        "Result": result or {},
        "Code": code,
        "Message": message[:MAX_RESULT_MESSAGE],
        "Unconfirmed": bool(unconfirmed),
    }


def validate_response(message: dict[str, Any], request_id: str) -> dict[str, Any]:
    if not isinstance(message, dict) or set(message) != RESPONSE_FIELDS:
        raise ElevationProtocolError("授权响应字段不完整或包含未知字段。")
    if message.get("Version") != PROTOCOL_VERSION:
        raise ElevationProtocolError("授权响应协议版本不匹配。")
    if message.get("RequestId") != request_id:
        raise ElevationProtocolError("授权响应与请求不匹配。")
    if not isinstance(message.get("Ok"), bool):
        raise ElevationProtocolError("授权响应状态无效。")
    if not isinstance(message.get("Result"), dict):
        raise ElevationProtocolError("授权响应结果无效。")
    if not isinstance(message.get("Code"), str):
        raise ElevationProtocolError("授权响应错误码无效。")
    if not isinstance(message.get("Message"), str):
        raise ElevationProtocolError("授权响应错误说明无效。")
    if not isinstance(message.get("Unconfirmed"), bool):
        raise ElevationProtocolError("授权响应确认标记无效。")
    if message["Ok"]:
        return message["Result"]
    code = message["Code"] or "command_failed"
    text = message["Message"] or "Windows 授权操作失败。"
    raise error_from_code(code, text, message["Unconfirmed"])


class ElevationClient:
    """Parent side of one operation-scoped helper session."""

    def __init__(self, config: SessionConfig, *, ttl: int = SESSION_TTL_SECONDS,
                 connect_timeout: float = CONNECT_TIMEOUT_SECONDS,
                 request_timeout: float = REQUEST_TIMEOUT_SECONDS):
        self.config = config.validate()
        self.session_id = str(uuid.uuid4())
        self.expires = int(time.time()) + ttl
        self.connect_timeout = connect_timeout
        self.request_timeout = request_timeout
        self.pipe_name = new_pipe_name()
        self._pipe = None
        self._process: HelperProcess | None = None
        self._process_lock = threading.Lock()
        self._drain_record: _HelperDrainRecord | None = None
        self._seq = 0
        self._timed_out = False
        self._timer: threading.Timer | None = None
        self._started = False

    def start(self) -> "ElevationClient":
        if is_process_elevated():
            raise ElevationProtocolError(
                "当前进程已具有管理员权限，不会递归请求授权。"
            )
        if not helper_drain_confirmed():
            raise ElevationStartFailed("上一次 Windows 授权进程尚未确认退出，没有启动新的授权进程。")
        self._process = launch_helper(
            self.config, self.pipe_name, self.session_id, self.expires
        )
        try:
            self._pipe = connect_pipe(
                self.pipe_name, expected_server_pid=self._process.pid,
                timeout=self.connect_timeout,
            )
        except ElevationConnectTimeout:
            _, exited = self._drain_process(1000)
            if exited:
                raise ElevationStartFailed(
                    "Windows 授权进程启动后异常退出，未执行写入。"
                )
            raise
        except BaseException:
            self._drain_process(0)
            raise
        self._started = True
        return self

    def request(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._started or not self._pipe or not self._process:
            raise ElevationStartFailed("Windows 授权会话尚未建立。")
        if time.time() > self.expires:
            raise ElevationExecutionTimeout(
                "Windows 授权会话已过期，结果未确认。", code="execution_timeout",
                unconfirmed=True,
            )
        self._seq += 1
        message = request_message(
            self.session_id, self._seq, self.expires, command, payload
        )
        self._timed_out = False
        self._timer = threading.Timer(self.request_timeout, self._on_timeout)
        self._timer.daemon = True
        self._timer.start()
        try:
            # The deadline covers BOTH sending and waiting for the reply.
            write_frame(self._pipe, message)
            response = read_frame(self._pipe)
        except PipeClosed as error:
            if self._timed_out:
                raise ElevationExecutionTimeout(
                    "Windows 授权进程超时，写入结果未确认。请刷新核对；"
                    "不要重复操作。"
                ) from error
            raise ElevationCrashed(
                "Windows 授权进程异常退出，写入结果未确认。请刷新核对。"
            ) from error
        except ElevationProtocolError as error:
            raise ElevationUnconfirmed(
                "Windows 授权进程返回的响应无效，写入结果未确认。"
                "请刷新核对；不要重复操作。"
            ) from error
        finally:
            if self._timer:
                self._timer.cancel()
                self._timer = None
        try:
            return validate_response(response, message["RequestId"])
        except ElevationProtocolError as error:
            raise ElevationUnconfirmed(
                "Windows 授权进程返回的响应校验失败，写入结果未确认。"
                "请刷新核对；不要重复操作。"
            ) from error

    def _on_timeout(self) -> None:
        self._timed_out = True
        with self._process_lock:
            if self._process:
                # Termination bounds cleanup; it does not confirm write or exit.
                self._process.terminate()

    def _drain_process(self, first_wait: int, *, close_pipe=False) -> tuple[bool, bool]:
        with self._process_lock:
            process = self._process
            record, owns_close = (None, False) if process is None else _register_helper_close(process)
            try:
                if close_pipe and self._pipe:
                    _close(self._pipe)
            finally:
                if close_pipe:
                    self._pipe = None
                if process is not None:
                    self._process = None
                    self._drain_record = record
                    if owns_close:
                        result = _finish_helper(process, first_wait, registered=record)
            if owns_close:
                return result
            with _HELPER_DRAIN_LOCK:
                return self._drain_record is None or self._drain_record.confirmed, False

    def close(self) -> bool:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._started = False
        drained, _ = self._drain_process(2000, close_pipe=True)
        return drained

    def __enter__(self) -> "ElevationClient":
        return self.start()

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


__all__ = [
    "ElevationError", "ElevationCancelled", "ElevationStartFailed",
    "ElevationConnectTimeout", "ElevationExecutionTimeout",
    "ElevationCrashed", "ElevationProtocolError", "ElevationDenied",
    "ElevationPolicyDenied", "ElevationValidationError",
    "OperationStateChanged", "ElevationUnconfirmed", "PrimitiveDenied",
    "SessionConfig", "ElevationClient", "is_process_elevated", "helper_drain_confirmed", "helper_drain_status",
    "current_identity", "process_identity", "create_server_pipe",
    "connect_server_pipe", "verify_client", "connect_pipe", "read_frame",
    "write_frame", "request_message", "response_message",
    "validate_response", "error_from_code", "new_pipe_name",
    "PROTOCOL_VERSION", "MAX_MESSAGE", "SESSION_TTL_SECONDS",
    "ERROR_ACCESS_DENIED", "ERROR_ACCESS_DISABLED_BY_POLICY",
    "ERROR_PRIVILEGE_NOT_HELD", "ERROR_CANCELLED",
]
