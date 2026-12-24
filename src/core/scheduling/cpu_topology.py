"""Read and validate active Windows processor topology; no scheduling writes."""

import os
import struct

SOURCE = "windows.get_logical_processor_information_ex"
SCHEMA_VERSION = 1
_RELATION_CORE = 0
_RELATION_GROUP = 4
_RELATION_ALL = 0xFFFF
_ERROR_INSUFFICIENT_BUFFER = 122
_MAX_BUFFER = 1024 * 1024
_MAX_ATTEMPTS = 4


class _Unavailable(RuntimeError):
    """Carries a stable reason, never a native exception or path."""


def _response(reason=None, *, groups=None, cores=None):
    valid = reason is None
    groups = groups or []
    cores = cores or []
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "available" if valid else "unavailable",
        "reason": reason,
        "source": SOURCE,
        "physical_core_count": len(cores) if valid else None,
        "logical_processor_count": sum(g["logical_processor_count"] for g in groups) if valid else None,
        "smt_active": any(core["smt"] for core in cores) if valid else None,
        "groups": groups,
        "cores": cores,
        "core_type": {"status": "unknown", "reason": "not_proven"},
        "ccd": {"status": "unknown", "reason": "not_proven"},
    }


def _processor_numbers(mask):
    while mask:
        lowest = mask & -mask
        yield lowest.bit_length() - 1
        mask ^= lowest


def _parse_records(data):
    """Decode the documented 64-bit Win32 layouts, rejecting partial evidence.

    SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX begins with two DWORDs. A core
    or group payload puts its variable array at payload byte 24. On 64-bit
    Windows GROUP_AFFINITY is 16 bytes and PROCESSOR_GROUP_INFO is 48.
    """
    if type(data) is not bytes or not 8 <= len(data) <= _MAX_BUFFER:
        raise ValueError("Missing or oversized topology records.")
    offset = 0
    group_masks = None
    core_info = []
    members = {}
    while offset < len(data):
        if len(data) - offset < 8:
            raise ValueError("Truncated relationship header.")
        relationship, size = struct.unpack_from("<II", data, offset)
        if not 8 <= size <= len(data) - offset:
            raise ValueError("Invalid relationship record size.")
        if relationship == _RELATION_CORE:
            if size != 48:
                raise ValueError("Unexpected core affinity record layout.")
            flags, efficiency = struct.unpack_from("<BB", data, offset + 8)
            group_count = struct.unpack_from("<H", data, offset + 30)[0]
            mask, group_id = struct.unpack_from("<QH", data, offset + 32)
            if (group_count != 1 or not mask or flags not in (0, 1)
                    or bool(flags) != (mask.bit_count() > 1)):
                raise ValueError("Ambiguous core membership or SMT state.")
            previous = members.get(group_id, 0)
            if previous & mask:
                raise ValueError("A logical processor refers to multiple cores.")
            members[group_id] = previous | mask
            core_info.append((group_id, tuple(_processor_numbers(mask)), bool(flags), efficiency))
        elif relationship == _RELATION_GROUP:
            if group_masks is not None or size < 32:
                raise ValueError("Duplicate or incomplete processor group inventory.")
            maximum, active = struct.unpack_from("<HH", data, offset + 8)
            if not 1 <= active <= maximum or size != 32 + 48 * active:
                raise ValueError("Unexpected group inventory layout.")
            group_masks = {}
            for group_id in range(active):
                entry = offset + 32 + 48 * group_id
                capacity, count = struct.unpack_from("<BB", data, entry)
                mask = struct.unpack_from("<Q", data, entry + 40)[0]
                if not 1 <= count <= capacity <= 64 or count != mask.bit_count():
                    raise ValueError("Group count and active logical mask disagree.")
                group_masks[group_id] = mask
        # Packages, die, cache, NUMA and future records do not establish
        # CPU vendor classifications; skip only after checking boundaries.
        offset += size

    if not core_info or not group_masks or group_masks != members:
        raise ValueError("Per-core and active-group coverage disagree.")
    groups = [
        {"group_id": group_id, "logical_processor_count": mask.bit_count(),
         "processor_numbers": list(_processor_numbers(mask))}
        for group_id, mask in sorted(group_masks.items())
    ]
    cores = [
        {"core_index": index, "smt": smt, "efficiency_class": efficiency,
         "logical_processors": [{"group_id": group_id, "processor_number": number} for number in numbers]}
        for index, (group_id, numbers, smt, efficiency) in enumerate(sorted(core_info))
    ]
    return _response(groups=groups, cores=cores)


def _collect_records(query):
    """Return one successful snapshot, allowing bounded buffer growth."""
    buffer = None
    for _ in range(_MAX_ATTEMPTS):
        ok, error, size = query(buffer)
        capacity = 0 if buffer is None else len(buffer)
        if ok:
            if buffer is None or not 8 <= size <= capacity:
                raise _Unavailable("invalid_topology")
            return bytes(buffer[:size])
        if error != _ERROR_INSUFFICIENT_BUFFER:
            raise _Unavailable("native_query_failed")
        if not 8 <= size <= _MAX_BUFFER or size <= capacity:
            raise _Unavailable("invalid_topology")
        buffer = bytearray(size)
    raise _Unavailable("native_query_failed")


def _read_windows_records():
    if os.name != "nt":
        raise _Unavailable("unsupported_platform")
    import ctypes

    # Microsoft documents incorrect masks for 32-bit WOW64 callers. Do not
    # guess whether this host has processor groups a 32-bit build cannot see.
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise _Unavailable("unsupported_process_width")
    try:
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        read = kernel.GetLogicalProcessorInformationEx
    except (AttributeError, OSError) as error:
        raise _Unavailable("api_unavailable") from error
    read.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    read.restype = ctypes.c_int

    def query(buffer):
        size = ctypes.c_uint32(0 if buffer is None else len(buffer))
        native = None if buffer is None else (ctypes.c_ubyte * len(buffer)).from_buffer(buffer)
        ok = read(_RELATION_ALL, native, ctypes.byref(size))
        return bool(ok), 0 if ok else ctypes.get_last_error(), size.value

    return _collect_records(query)


def get_cpu_topology(*, read_records=None):
    """Return a validated snapshot, or an unavailable result with no counts.

    Core indices are for this snapshot only. Logical identities are a
    (group_id, processor_number) pair; neither core order nor efficiency class
    is portable across machines or a durable affinity selection.
    """
    try:
        data = (_read_windows_records if read_records is None else read_records)()
    except _Unavailable as error:
        return _response(str(error))
    except (OSError, RuntimeError, ValueError):
        return _response("native_query_failed")
    try:
        return _parse_records(data)
    except ValueError:
        return _response("invalid_topology")
