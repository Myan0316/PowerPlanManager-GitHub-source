"""Detached type, identity and name query on a borrowed local directory handle.

The caller must already know the handle is local and keep it live throughout
the query. These samples do not prove NTFS, drive type, ancestry, atomicity,
or ownership. A resolved handle cannot reveal a reparse point already followed
before it was opened; the caller must enforce its own open policy.
"""

import ctypes
from dataclasses import dataclass, field
from enum import Enum

from desktop.rules.rule_profile_binding import DirectoryIdentity, ProfileStatus, _directory, _Rejected


class DirectoryReadStatus(Enum):
    OBSERVED = "observed"
    UNSUPPORTED_OBJECT = "unsupported_object"
    UNAVAILABLE = "unavailable"
    INVALID_NATIVE_EVIDENCE = "invalid_native_evidence"
    UNSTABLE = "unstable"


@dataclass(frozen=True)
class DirectoryRead:
    status: DirectoryReadStatus
    _identity: DirectoryIdentity | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Apis:
    info: object
    final_path: object


_DWORD = ctypes.c_uint32
_UTF16 = ctypes.c_uint16
_HANDLE = ctypes.c_void_p
_INVALID_HANDLE = _HANDLE(-1).value
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_ID_INFO = 18
_DIRECTORY = 0x10
_REPARSE = 0x400
_VOLUME_GUID_NORMALIZED = 0x1  # VOLUME_NAME_GUID | FILE_NAME_NORMALIZED (0)
_PATH_CAPACITY = 32768  # UTF-16 code units, including a terminator


class _AttributeTagInfo(ctypes.Structure):
    _fields_ = [("attributes", _DWORD), ("tag", _DWORD)]


class _FileIdInfo(ctypes.Structure):
    _fields_ = [("volume_serial", ctypes.c_uint64), ("file_id", ctypes.c_uint8 * 16)]


def _windows_apis():
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800)
    info, final_path = kernel.GetFileInformationByHandleEx, kernel.GetFinalPathNameByHandleW
    info.restype, info.argtypes = ctypes.c_int32, [_HANDLE, ctypes.c_int32, ctypes.c_void_p, _DWORD]
    final_path.restype, final_path.argtypes = _DWORD, [_HANDLE, ctypes.POINTER(_UTF16), _DWORD, _DWORD]
    return _Apis(info, final_path)


def _query(apis, handle, class_id, output):
    success = apis.info(handle, class_id, ctypes.byref(output), ctypes.sizeof(output))
    return type(success) is int and success != 0


def inspect_pinned_local_directory(handle: int, *, api_factory=None) -> DirectoryRead:
    """Return private partial observations without opening or closing anything."""
    if type(handle) is not int or not 0 < handle < _INVALID_HANDLE:
        return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
    before, identity, after = _AttributeTagInfo(), _FileIdInfo(), _AttributeTagInfo()
    try:
        apis = _windows_apis() if api_factory is None else api_factory()
        if not _query(apis, handle, _FILE_ATTRIBUTE_TAG_INFO, before):
            return DirectoryRead(DirectoryReadStatus.UNAVAILABLE)
        if before.attributes & _REPARSE or not before.attributes & _DIRECTORY:
            return DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)
        if before.tag:
            return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
        if not _query(apis, handle, _FILE_ID_INFO, identity):
            return DirectoryRead(DirectoryReadStatus.UNAVAILABLE)
        if not any(identity.file_id):
            return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)

        # GetFinalPathNameByHandleW excludes the NUL on success but includes
        # it when reporting insufficient space. Never allocate from the result.
        path = (_UTF16 * _PATH_CAPACITY)()
        ctypes.memset(path, 0xFF, ctypes.sizeof(path))
        count = apis.final_path(handle, path, _PATH_CAPACITY, _VOLUME_GUID_NORMALIZED)
        if type(count) is not int or not 0 <= count < 2 ** 32:
            return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
        if count == 0:
            return DirectoryRead(DirectoryReadStatus.UNAVAILABLE)
        if count > _PATH_CAPACITY:
            return DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)
        if count == _PATH_CAPACITY or path[count] != 0:
            return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
        if any(unit in (0, 0xFFFF) for unit in path[:count]):
            return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
        name = ctypes.string_at(path, count * 2).decode("utf-16-le")
        candidate = DirectoryIdentity(name, identity.volume_serial, bytes(identity.file_id), before.attributes)
        _directory(candidate)  # Use the exact same shape contract as the profile matcher.

        if not _query(apis, handle, _FILE_ATTRIBUTE_TAG_INFO, after):
            return DirectoryRead(DirectoryReadStatus.UNAVAILABLE)
        if (before.attributes, before.tag) != (after.attributes, after.tag):
            return DirectoryRead(DirectoryReadStatus.UNSTABLE)
        return DirectoryRead(DirectoryReadStatus.OBSERVED, candidate)
    except _Rejected as error:
        status = (DirectoryReadStatus.UNSUPPORTED_OBJECT if error.status is ProfileStatus.UNSUPPORTED_STORAGE
                  else DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
        return DirectoryRead(status)
    except UnicodeError:
        return DirectoryRead(DirectoryReadStatus.INVALID_NATIVE_EVIDENCE)
    except (AttributeError, OSError):
        return DirectoryRead(DirectoryReadStatus.UNAVAILABLE)
