"""Point-in-time defaults from an already retained read-only process handle.

Uses GetProcessDefaultCpuSets (PROCESS_QUERY_LIMITED_INFORMATION); never opens
a process, changes its defaults, or queries effective thread placement.
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocessdefaultcpusets
"""

import ctypes
import os

from core.scheduling import cpu_set_map


_MAX_IDS = 4096


def _windows_reader():
    if os.name != "nt":
        raise OSError("unsupported platform")
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
    word = ctypes.c_uint32
    read = kernel.GetProcessDefaultCpuSets
    read.argtypes = [ctypes.c_void_p, ctypes.POINTER(word), word, ctypes.POINTER(word)]
    read.restype = ctypes.c_int

    def read_ids(handle):
        # One bounded buffer, not a null probe followed by an allocation that
        # could become stale. A failed call (including 122) is never empty.
        output = (word * _MAX_IDS)()
        count = word(_MAX_IDS + 1)
        if not read(handle, output, _MAX_IDS, ctypes.byref(count)) or count.value > _MAX_IDS:
            raise OSError("default CPU Sets unavailable")
        return tuple(output[:count.value])

    return read_ids


def _ids(values):
    if (type(values) is not tuple or len(values) > _MAX_IDS
            or any(type(item) is not int or not 0 <= item <= 0xFFFFFFFF for item in values)):
        raise ValueError("invalid CPU Set IDs")
    result = frozenset(values)
    if len(result) != len(values):
        raise ValueError("ambiguous CPU Set IDs")
    return result


def _mapping(value):
    if (type(value) is not dict or value.get("source") != cpu_set_map.SOURCE
            or value.get("scope") != "system_home_processor_snapshot"
            or type(value.get("schema_version")) is not int or value["schema_version"] != 1
            or value.get("status") != "available" or "reason" not in value or value["reason"] is not None
            or type(value.get("rows")) is not list or not 1 <= len(value["rows"]) <= _MAX_IDS):
        raise ValueError("CPU Set mapping unavailable")
    result, homes = {}, set()
    for row in value["rows"]:
        if type(row) is not dict:
            raise ValueError("invalid CPU Set mapping")
        key, group, index = (row.get("cpu_set_id"), row.get("group_id"), row.get("processor_number"))
        if (any(type(item) is not int for item in (key, group, index))
                or not (0 <= key <= 0xFFFFFFFF and 0 <= group <= 0xFFFF and 0 <= index < 64)
                or key in result or (group, index) in homes):
            raise ValueError("invalid CPU Set mapping")
        result[key] = (group, index)
        homes.add((group, index))
    return result


def observe_defaults(handle, *, read_ids=None, read_mapping=cpu_set_map.get_cpu_set_map):
    """Return only logical coordinates. Matching reads do not prove atomicity."""
    unavailable = {"status": "unavailable"}
    try:
        read = _windows_reader() if read_ids is None else read_ids
        before = _ids(read(handle))
        if not before:
            # Empty has no IDs to map. It is distinct from any failed read.
            if _ids(read(handle)):
                return unavailable
            return {"status": "available", "selection": "unselected", "coordinates": []}
        first, second = _mapping(read_mapping()), _mapping(read_mapping())
        if first != second or _ids(read(handle)) != before or not before <= first.keys():
            return unavailable
        return {"status": "available", "selection": "selected",
                "coordinates": [{"group_id": group, "processor_number": index}
                                for group, index in sorted(first[cpu_set_id] for cpu_set_id in before)]}
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return unavailable
