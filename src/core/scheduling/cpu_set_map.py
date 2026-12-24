"""Read-only x64 Windows CPU Set IDs and their home processor coordinates.

The mapping is optional and only valid as a current observation. It is not an
affinity assignment, availability for a process, or a predictor of execution.

Win32 contract:
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getsystemcpusetinformation
https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-system_cpu_set_information
"""

import os
import struct
import sysconfig

from core.scheduling import cpu_topology


SOURCE = "windows.get_system_cpu_set_information"
_CPU_SET_TYPE = 0
_CURRENT_RECORD_BYTES = 32
_MAX_BUFFER = 1024 * 1024
_MAX_ATTEMPTS = 4
_ERROR_INSUFFICIENT_BUFFER = 122


class _Unavailable(RuntimeError):
    """Internal stable result code only, not an exception from the OS."""


def _response(reason=None, *, rows=()):
    return {"schema_version": 1, "status": "available" if reason is None else "unavailable",
            "reason": reason, "source": SOURCE, "scope": "system_home_processor_snapshot", "rows": list(rows)}


def _active_coordinates(snapshot):
    if (type(snapshot) is not dict or snapshot.get("source") != cpu_topology.SOURCE
            or type(snapshot.get("schema_version")) is not int
            or snapshot["schema_version"] != cpu_topology.SCHEMA_VERSION
            or snapshot.get("status") != "available" or snapshot.get("reason") is not None
            or type(snapshot.get("groups")) is not list or not snapshot["groups"]
            or type(snapshot.get("logical_processor_count")) is not int):
        raise _Unavailable("topology_unavailable")
    groups = set()
    coordinates = set()
    for group in snapshot["groups"]:
        if type(group) is not dict:
            raise _Unavailable("topology_unavailable")
        group_id = group.get("group_id")
        processors = group.get("processor_numbers")
        count = group.get("logical_processor_count")
        if (type(group_id) is not int or not 0 <= group_id <= 0xFFFF or group_id in groups
                or type(processors) is not list or not 1 <= len(processors) <= 64
                or type(count) is not int or count != len(processors)
                or any(type(number) is not int or not 0 <= number < 64 for number in processors)
                or len(set(processors)) != count):
            raise _Unavailable("topology_unavailable")
        groups.add(group_id)
        coordinates.update((group_id, number) for number in processors)
    if len(coordinates) != snapshot["logical_processor_count"]:
        raise _Unavailable("topology_unavailable")
    return frozenset(coordinates)


def _parse_records(data):
    if type(data) is not bytes or len(data) > _MAX_BUFFER:
        raise _Unavailable("invalid_cpu_set_records")
    by_home = {}
    ids = set()
    offset = 0
    while offset < len(data):
        if len(data) - offset < 8:
            raise _Unavailable("invalid_cpu_set_records")
        # SYSTEM_CPU_SET_INFORMATION starts Size then Type, unlike the
        # reversed Relationship/Size header in the topology API.
        size, kind = struct.unpack_from("<II", data, offset)
        if not 8 <= size <= len(data) - offset:
            raise _Unavailable("invalid_cpu_set_records")
        if kind == _CPU_SET_TYPE:
            if size < _CURRENT_RECORD_BYTES:
                raise _Unavailable("invalid_cpu_set_records")
            cpu_set_id, group, processor = struct.unpack_from("<IHB", data, offset + 8)
            if processor >= 64:
                raise _Unavailable("invalid_cpu_set_records")
            home = (group, processor)
            # The OS does not promise a bijection in every configuration.
            # Duplicate homes are therefore unsuitable, not fabricated IDs.
            if cpu_set_id in ids or home in by_home:
                raise _Unavailable("ambiguous_cpu_set_mapping")
            ids.add(cpu_set_id)
            by_home[home] = cpu_set_id
        # Skip documented unknown types and any trailing extensions only
        # after establishing the size is inside this snapshot.
        offset += size
    if not by_home:
        raise _Unavailable("cpu_sets_not_reported")
    return by_home


def _collect_records(query):
    buffer = None
    for _ in range(_MAX_ATTEMPTS):
        ok, error, size = query(buffer)
        capacity = 0 if buffer is None else len(buffer)
        if type(size) is not int or size < 0:
            raise _Unavailable("invalid_cpu_set_records")
        if ok:
            if size == 0:
                return b""
            if not 8 <= size <= capacity:
                raise _Unavailable("invalid_cpu_set_records")
            return bytes(buffer[:size])
        if error != _ERROR_INSUFFICIENT_BUFFER:
            raise _Unavailable("native_query_failed")
        # Windows explicitly reports required length 0 when there are no sets.
        if buffer is None and size == 0:
            return b""
        if not 8 <= size <= _MAX_BUFFER or size <= capacity:
            raise _Unavailable("invalid_cpu_set_records")
        buffer = bytearray(size)
    raise _Unavailable("native_query_failed")


def _windows_reader():
    if os.name != "nt":
        raise _Unavailable("unsupported_platform")
    import ctypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise _Unavailable("unsupported_process_width")
    if sysconfig.get_platform() != "win-amd64":
        raise _Unavailable("unsupported_process_architecture")
    try:
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        native = kernel.GetSystemCpuSetInformation
    except (AttributeError, OSError) as error:
        raise _Unavailable("api_unavailable") from error
    native.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                       ctypes.c_void_p, ctypes.c_uint32]
    native.restype = ctypes.c_int

    def query(buffer):
        capacity = 0 if buffer is None else len(buffer)
        output = None if buffer is None else (ctypes.c_ubyte * capacity).from_buffer(buffer)
        size = ctypes.c_uint32()
        # No process target (thus no target-specific allocation inference),
        # reserved Flags zero. This adapter binds only the system query.
        ok = native(output, capacity, ctypes.byref(size), None, 0)
        return bool(ok), 0 if ok else ctypes.get_last_error(), size.value

    return lambda: _collect_records(query)


def get_cpu_set_map(*, read_topology=None, read_records=None):
    """Return a nonpersistent bijection, or no mapping if it cannot be verified.

    The system CPU Set read is bracketed by two active-topology reads. Their
    equal coordinates are a consistency check, not an atomic native snapshot
    or a guarantee that the mapping will still hold during a later operation.
    """
    try:
        reader = _windows_reader() if read_records is None else read_records
        topology_reader = cpu_topology.get_cpu_topology if read_topology is None else read_topology
        before = _active_coordinates(topology_reader())
        by_home = _parse_records(reader())
        after = _active_coordinates(topology_reader())
        if before != after:
            return _response("topology_changed")
        if before != by_home.keys():
            return _response("cpu_set_topology_mismatch")
        return _response(rows=({"cpu_set_id": set_id, "group_id": group, "processor_number": processor}
                               for (group, processor), set_id in sorted(by_home.items())))
    except _Unavailable as error:
        return _response(str(error))
    except (OSError, RuntimeError, TypeError, ValueError):
        return _response("native_query_failed")
