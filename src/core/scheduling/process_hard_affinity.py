"""Read the Windows process affinity mask on a borrowed, query-only handle.

Only one active processor group is supported. On current Windows, the legacy
API can return only a primary group's mask even when the process spans groups:
https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-getprocessaffinitymask
https://learn.microsoft.com/windows/win32/api/processtopologyapi/nf-processtopologyapi-getprocessgroupaffinity
The caller must check the live instance before and after this non-atomic read.
"""

import ctypes as C
import os

from core.scheduling import cpu_topology


_HANDLE, _BOOL, _DWORD, _WORD, _MASK = C.c_void_p, C.c_int, C.c_uint32, C.c_uint16, C.c_size_t
_MAX_MASK = (1 << 64) - 1
_PROTECTION_LEVEL_INFO = 7  # PROCESS_INFORMATION_CLASS.ProcessProtectionLevelInfo
_PROTECTION_LEVEL_NONE = 0xFFFFFFFE


class _Unavailable(OSError):
    """A stable local reason, not a native error or a process identifier."""


class _Windows:
    def __init__(self):
        if os.name != "nt" or C.sizeof(_HANDLE) != 8:
            raise _Unavailable("unsupported_platform")
        kernel = C.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)

        def bind(name, result, *args):
            proc = getattr(kernel, name)
            proc.restype, proc.argtypes = result, args
            return proc

        self.group_count = bind("GetActiveProcessorGroupCount", _WORD)
        self.process_groups = bind("GetProcessGroupAffinity", _BOOL, _HANDLE, C.POINTER(_WORD), C.POINTER(_WORD))
        self.critical = bind("IsProcessCritical", _BOOL, _HANDLE, C.POINTER(_BOOL))
        self.information = bind("GetProcessInformation", _BOOL, _HANDLE, C.c_int, C.c_void_p, _DWORD)
        self.mask = bind("GetProcessAffinityMask", _BOOL, _HANDLE, C.POINTER(_MASK), C.POINTER(_MASK))

    def require_one_group(self):
        count = self.group_count()
        if count > 1:
            raise _Unavailable("multiple_groups")
        if count != 1:
            raise _Unavailable("unverified")

    def read_masks(self, handle):
        self.require_one_group()
        count, group = _WORD(1), _WORD(0xFFFF)
        if not self.process_groups(handle, C.byref(count), C.byref(group)) or (count.value, group.value) != (1, 0):
            raise _Unavailable("process_unavailable")
        critical, protection = _BOOL(-1), _DWORD(0xFFFFFFFF)
        if (not self.critical(handle, C.byref(critical)) or critical.value != 0
                or not self.information(handle, _PROTECTION_LEVEL_INFO, C.byref(protection), C.sizeof(protection))
                or protection.value != _PROTECTION_LEVEL_NONE):
            raise _Unavailable("process_unavailable")
        allowed, system = _MASK(), _MASK()
        if not self.mask(handle, C.byref(allowed), C.byref(system)):
            raise _Unavailable("process_unavailable")
        self.require_one_group()
        return allowed.value, system.value


def _active_mask(topology):
    # The trusted native parser already verifies matching physical-core and
    # active-group coverage; only group-relative logical numbers are exported.
    if (topology.get("status") != "available" or topology.get("source") != cpu_topology.SOURCE
            or type(topology.get("schema_version")) is not int
            or topology["schema_version"] != cpu_topology.SCHEMA_VERSION or topology.get("reason") is not None):
        raise _Unavailable("unverified")
    groups = topology["groups"]
    if len(groups) > 1:
        raise _Unavailable("multiple_groups")
    if len(groups) != 1 or type(groups[0]["group_id"]) is not int or groups[0]["group_id"] != 0:
        raise _Unavailable("unverified")
    processors = groups[0]["processor_numbers"]
    count = groups[0]["logical_processor_count"]
    if (type(count) is not int or type(topology["logical_processor_count"]) is not int
            or not 1 <= count <= 64 or count != len(processors) or count != topology["logical_processor_count"]
            or any(type(item) is not int or not 0 <= item < 64 for item in processors)
            or count != len(set(processors))):
        raise _Unavailable("unverified")
    return sum(1 << item for item in processors)


def _checked_snapshot(handle, reader, read_topology):
    """Keep the exact native topology with both read-back masks for local writes."""
    allowed, system = reader.read_masks(handle)
    if (type(allowed) is not int or type(system) is not int
            or not 0 < allowed <= system <= _MAX_MASK or allowed & ~system):
        raise _Unavailable("unverified")
    first = read_topology()
    if _active_mask(first) != system:
        raise _Unavailable("unverified")
    second = reader.read_masks(handle)
    fresh = read_topology()
    if _active_mask(fresh) != system or second != (allowed, system) or first != fresh:
        raise _Unavailable("unverified")
    return allowed, system, fresh


def observe_hard_affinity(handle, *, native=_Windows, read_topology=cpu_topology.get_cpu_topology):
    """Return a checked snapshot, not per-thread placement or CPU ownership."""
    try:
        allowed, system, _ = _checked_snapshot(handle, native(), read_topology)
    except _Unavailable as exc:
        return {"status": "unavailable", "reason": str(exc)}
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return {"status": "unavailable", "reason": "unverified"}
    return {"status": "available", "scope": "single_group_process_mask", "group_id": 0,
            "active_logical_processor_count": system.bit_count(),
            "allowed_logical_processors": [i for i in range(64) if allowed & (1 << i)]}
