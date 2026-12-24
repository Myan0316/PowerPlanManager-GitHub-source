"""Additional fail-closed token evidence for the isolated native launcher."""

import ctypes as C
from dataclasses import dataclass, field
import re

from desktop.rules import rule_profile_win_token as token

_U32, _I32, _P = C.c_uint32, C.c_int32, C.c_void_p
_PROFILE_SID = re.compile(r"S-1-(?:5-21(?:-[0-9]+){4}|12-1(?:-[0-9]+){4})")
_ADMIN = "S-1-5-32-544"
_ORDINARY_PRIVILEGES = (
    "SeChangeNotifyPrivilege", "SeShutdownPrivilege", "SeUndockPrivilege",
    "SeIncreaseWorkingSetPrivilege", "SeTimeZonePrivilege",
)
_GROUP_DENY_ONLY, _GROUP_ENABLED = 0x10, 0x04
_MAX_INFORMATION = 65536


class _Luid(C.Structure):
    _fields_ = [("low", _U32), ("high", _I32)]

    def key(self):
        return self.low, self.high


class _Privilege(C.Structure):
    _fields_ = [("luid", _Luid), ("attributes", _U32)]


class _Groups(C.Structure):
    _fields_ = [("count", _U32), ("values", token._SidAndAttributes * 1)]


class _Privileges(C.Structure):
    _fields_ = [("count", _U32), ("values", _Privilege * 1)]


@dataclass(frozen=True)
class _Ordinary:
    # No identity, privilege inventory or token identifier leaves the launcher.
    sid: str = field(repr=False)
    session: int = field(repr=False)
    elevation_type: int = field(repr=False)
    privileges: frozenset = field(repr=False)


def _sid(buffer, used, pointer, floor):
    offset = pointer - C.addressof(buffer) if pointer is not None else -1
    if not floor <= offset <= used - 8 or offset % 4:
        return None
    raw = buffer.raw
    revision, count = raw[offset:offset + 2]
    bound = offset + 8 + 4 * count
    if revision != 1 or not 1 <= count <= 15 or bound > used:
        return None
    authority = int.from_bytes(raw[offset + 2:offset + 8], "big")
    subs = [int.from_bytes(raw[index:index + 4], "little") for index in range(offset + 8, bound, 4)]
    return "-".join(map(str, ("S", revision, authority, *subs)))


def _has_safe_groups(buffer, used, elevation_type):
    if not _Groups.values.offset <= used <= C.sizeof(buffer):
        return False
    count = _U32.from_buffer_copy(buffer).value
    start, size = _Groups.values.offset, C.sizeof(token._SidAndAttributes)
    end = start + count * size
    if not count or end > used:
        return False
    groups = {}
    for i in range(count):
        item = token._SidAndAttributes.from_buffer_copy(buffer, start + i * size)
        sid = _sid(buffer, used, item.sid, end)
        if sid is None or sid in groups:
            return False
        groups[sid] = item.attributes
    admin = groups.get(_ADMIN)
    # A default token is not evidence of a standard account if an
    # Administrators group can be enabled later. Accept only absent or
    # explicitly deny-only (the latter only on a limited token).
    return ((admin is None and elevation_type == 1)
            or (admin is not None and elevation_type == 3
                and bool(admin & _GROUP_DENY_ONLY) and not bool(admin & _GROUP_ENABLED)))


def _ordinary_privileges(buffer, used, allowed):
    if not _Privileges.values.offset <= used <= C.sizeof(buffer):
        return None
    count = _U32.from_buffer_copy(buffer).value
    start, size = _Privileges.values.offset, C.sizeof(_Privilege)
    if start + count * size != used:
        return None
    privileges = {}
    for i in range(count):
        item = _Privilege.from_buffer_copy(buffer, start + i * size)
        key = item.luid.key()
        # Possessing a dangerous privilege in disabled form is not safe.
        if key not in allowed or key in privileges or item.attributes & ~0x80000003:
            return None
        privileges[key] = item.attributes
    return frozenset(privileges.items())


def _allowed_privileges(apis):
    lookup = apis.advapi.LookupPrivilegeValueW
    lookup.argtypes = [C.c_wchar_p, C.c_wchar_p, C.POINTER(_Luid)]
    lookup.restype = _I32
    keys = set()
    for name in _ORDINARY_PRIVILEGES:
        luid = _Luid()
        if lookup(None, name, C.byref(luid)) != 1 or luid.key() in keys or luid.key() == (0, 0):
            return None
        keys.add(luid.key())
    return keys


def _observe_ordinary(apis):
    k = apis.kernel
    process, thread = k.GetCurrentProcess(), k.GetCurrentThread()
    if (process, thread) != (_P(-1).value, _P(-2).value):
        return None
    borrowed = (process, thread)
    token._require_no_thread_token(apis, thread, borrowed)
    handle = _P()
    if apis.advapi.OpenProcessToken(process, token._TOKEN_QUERY, C.byref(handle)) != 1:
        return None
    token._owned(handle, borrowed)
    try:
        sid = token._read_sid(apis, handle, token._TOKEN_USER)
        integrity = token._read_sid(apis, handle, token._TOKEN_INTEGRITY)
        session = token._read_dword(apis, handle, token._TOKEN_SESSION)
        elevation_type = token._read_dword(apis, handle, 18)  # TokenElevationType
        value = _U32(0xFFFFFFFF)
        pid = k.GetCurrentProcessId()
        if (not pid or k.ProcessIdToSessionId(pid, C.byref(value)) != 1
                or not 0 < session < 0xFFFFFFFF or session != value.value
                or not _PROFILE_SID.fullmatch(sid) or integrity != "S-1-16-8192"
                or elevation_type not in (1, 3)
                or token._read_dword(apis, handle, token._TOKEN_TYPE) != 1
                or token._read_dword(apis, handle, token._TOKEN_ELEVATION) != 0
                or token._read_dword(apis, handle, 26) != 0  # TokenUIAccess
                or token._read_dword(apis, handle, 29) != 0):  # TokenIsAppContainer
            return None
        groups, used = token._information(apis, handle, 2, _MAX_INFORMATION)  # TokenGroups
        allowed = _allowed_privileges(apis)
        if not _has_safe_groups(groups, used, elevation_type) or allowed is None:
            return None
        data, used = token._information(apis, handle, 3, _MAX_INFORMATION)  # TokenPrivileges
        privileges = _ordinary_privileges(data, used, allowed)
        if privileges is None:
            return None
    finally:
        token._close(apis, handle)
    token._require_no_thread_token(apis, thread, borrowed)
    return _Ordinary(sid, session, elevation_type, privileges)
