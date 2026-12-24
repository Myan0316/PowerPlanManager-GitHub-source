"""Detached current-user known-folder spelling, not profile evidence.

A drive-letter path may still point to a mapped drive, mount, or junction.
This module does not resolve or open the candidate, read process environment
variables, or decide whether the candidate is safe for any operation.
"""

import ctypes
from dataclasses import dataclass, field
from enum import Enum
import re


class LocalAppDataStatus(Enum):
    CANDIDATE = "candidate"
    UNSUPPORTED_PATH = "unsupported_path"
    UNAVAILABLE = "unavailable"
    INVALID_NATIVE_EVIDENCE = "invalid_native_evidence"


@dataclass(frozen=True)
class LocalAppDataRead:
    status: LocalAppDataStatus
    _candidate: str | None = field(default=None, repr=False)


class _Guid(ctypes.Structure):
    _fields_ = [("data1", ctypes.c_uint32), ("data2", ctypes.c_uint16),
                ("data3", ctypes.c_uint16), ("data4", ctypes.c_uint8 * 8)]


@dataclass(frozen=True)
class _Apis:
    find: object
    free: object


_FOLDER_ID_PARTS = (0xF1B32785, 0x6FBA, 0x4FCF, (0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91))
_DONT_VERIFY = 0x4000
_MAX_UTF16_WITH_NUL = 32767
_UTF16 = ctypes.c_uint16
_DOS_ROOT = re.compile(r"^[A-Za-z]:\\")
_DOS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.IGNORECASE | re.ASCII)


def _windows_apis():
    shell = ctypes.WinDLL("shell32.dll", winmode=0x800)
    ole = ctypes.WinDLL("ole32.dll", winmode=0x800)
    find, free = shell.SHGetKnownFolderPath, ole.CoTaskMemFree
    find.restype, find.argtypes = ctypes.c_int32, [ctypes.POINTER(_Guid), ctypes.c_uint32,
                                                 ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    free.restype, free.argtypes = None, [ctypes.c_void_p]
    return _Apis(find, free)


def _copy_native_path(address: int | None) -> str | None:
    # SHGetKnownFolderPath supplies a valid NUL-terminated allocation on
    # S_OK, not its size. Read through the first terminator only, subject to
    # our own ceiling. This is not safe for a caller-supplied arbitrary pointer.
    if not address or address % ctypes.alignment(_UTF16):
        return None
    units = ctypes.cast(address, ctypes.POINTER(_UTF16))
    copied = bytearray()
    for index in range(_MAX_UTF16_WITH_NUL):
        unit = units[index]
        if unit == 0:
            try:
                return copied.decode("utf-16-le") or None
            except UnicodeError:
                return None
        copied.extend(unit.to_bytes(2, "little"))
    return None


def _supported_spelling(path: str) -> bool:
    if _DOS_ROOT.match(path) is None:
        return False
    parts = path[3:].split("\\")
    return len(parts) <= 127 and all(
        part and not part.endswith((" ", ".")) and len(part.encode("utf-16-le")) <= 510
        and not any(ord(c) < 32 or c in '<>:"/|?*' for c in part)
        and _DOS_DEVICE.fullmatch(part.partition(".")[0].rstrip(" ")) is None
        for part in parts)


def locate_local_app_data(*, api_factory=None) -> LocalAppDataRead:
    """Ask Shell for the current path, without checking whether it exists."""
    try:
        apis = _windows_apis() if api_factory is None else api_factory()
        d1, d2, d3, d4 = _FOLDER_ID_PARTS
        folder = _Guid(d1, d2, d3, (ctypes.c_uint8 * 8)(*d4))
        data = ctypes.c_void_p()
        try:
            result = apis.find(ctypes.byref(folder), _DONT_VERIFY, None, ctypes.byref(data))
            if type(result) is not int or not -(2 ** 31) <= result < 2 ** 31 or result > 0:
                return LocalAppDataRead(LocalAppDataStatus.INVALID_NATIVE_EVIDENCE)
            if result < 0:
                return LocalAppDataRead(LocalAppDataStatus.UNAVAILABLE)
            path = _copy_native_path(data.value)
        finally:
            # The Shell contract transfers any non-null output allocation
            # even on failure. Do not inspect its contents unless S_OK.
            if data.value is not None:
                apis.free(data)
    except (AttributeError, OSError):
        # Raw native failures are withheld so paths/addresses cannot escape.
        return LocalAppDataRead(LocalAppDataStatus.UNAVAILABLE)
    if path is None:
        return LocalAppDataRead(LocalAppDataStatus.INVALID_NATIVE_EVIDENCE)
    if not _supported_spelling(path):
        return LocalAppDataRead(LocalAppDataStatus.UNSUPPORTED_PATH)
    return LocalAppDataRead(LocalAppDataStatus.CANDIDATE, path)
