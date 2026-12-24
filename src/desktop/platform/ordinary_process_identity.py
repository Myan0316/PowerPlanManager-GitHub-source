"""Read-only ordinary process admission reused by policy and rule matching."""

import ctypes as C
import ntpath

from desktop.rules import rule_profile_win_token as token
from desktop.scheduling import local_initial_affinity_token as admission

_U32, _I32, _P = C.c_uint32, C.c_int32, C.c_void_p

def target_token(apis, process, caller):
    handle = _P()
    if apis.advapi.OpenProcessToken(process, token._TOKEN_QUERY, C.byref(handle)) != 1:
        return False
    token._owned(handle, (process,))
    try:
        sid = token._read_sid(apis, handle, token._TOKEN_USER)
        integrity = token._read_sid(apis, handle, token._TOKEN_INTEGRITY)
        session = token._read_dword(apis, handle, token._TOKEN_SESSION)
        elevation = token._read_dword(apis, handle, 18)
        if (sid != caller.sid or integrity != "S-1-16-8192" or session != caller.session
                or elevation not in (1, 3) or token._read_dword(apis, handle, token._TOKEN_TYPE) != 1
                or token._read_dword(apis, handle, token._TOKEN_ELEVATION) != 0
                or token._read_dword(apis, handle, 26) != 0  # TokenUIAccess
                or token._read_dword(apis, handle, 29) != 0):  # TokenIsAppContainer
            return False
        groups, used = token._information(apis, handle, 2, admission._MAX_INFORMATION)
        if not admission._has_safe_groups(groups, used, elevation):
            return False
        allowed = admission._allowed_privileges(apis)
        rights, used = token._information(apis, handle, 3, admission._MAX_INFORMATION)
        return allowed is not None and admission._ordinary_privileges(rights, used, allowed) is not None
    finally:
        token._close(apis, handle)


def eligible_path(apis, process, caller, pid, *, read_critical, information, read_system, drive, process_image, token_check=target_token):
    k = apis.kernel
    session = _U32(0xFFFFFFFF)
    if (pid <= 4 or pid == k.GetCurrentProcessId()
            or k.ProcessIdToSessionId(pid, C.byref(session)) != 1 or session.value != caller.session):
        return None
    critical, protection = _I32(-1), _U32(0xFFFFFFFF)
    if (read_critical(process, C.byref(critical)) != 1 or critical.value != 0
            or information(process, 7, C.byref(protection), C.sizeof(protection)) != 1
            or protection.value != 0xFFFFFFFE):  # PROTECTION_LEVEL_NONE
        return None
    if not token_check(apis, process, caller):
        return None
    path, windows = C.create_unicode_buffer(1024), C.create_unicode_buffer(1024)
    size = _U32(len(path))
    length = read_system(windows, len(windows))
    if (process_image(process, 0, path, C.byref(size)) != 1 or not 0 < size.value < len(path)
            or path[size.value] != "\0" or not 3 < length < len(windows) or windows[length] != "\0"):
        return None
    target, root = path[:size.value], windows[:length]
    if not all(ntpath.isabs(item) and item[1:3] == ":\\" and ntpath.normpath(item) == item
               and all(char.isprintable() for char in item) for item in (target, root)):
        return None
    normalized, system = ntpath.normcase(target), ntpath.normcase(root)
    if (drive(target[:3]) != 3 or normalized.startswith(system + "\\")
            or ntpath.basename(normalized).startswith("powerplanmanager")
            or not normalized.endswith(".exe")):
        return None
    return target
