import ctypes
from functools import lru_cache
import os
import re
import uuid

from core import elevation, privileged, system
from core.timeouts import read_timeouts
from core.validation import GUID_TEXT, resolve_guid

PLAN = re.compile(rf"({GUID_TEXT})\s*\((.*)\)\s*(\*)?\s*$", re.I)
ACTIVE = re.compile(rf"(?im)^\s*[^:\r\n]+:\s*({GUID_TEXT})\s*\(.*\)\s*$", re.I)


class _Guid(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


@lru_cache(maxsize=1)
def _friendly_name_reader():
    if os.name != "nt":
        raise OSError("Power plan names require the Windows power API.")
    # Resolve only through Windows' system DLL directory, independently of
    # the current directory and any caller-supplied SystemRoot environment.
    library = ctypes.WinDLL("powrprof.dll", use_last_error=True, winmode=0x00000800)
    function = library.PowerReadFriendlyName
    function.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(_Guid),
                         ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_ubyte),
                         ctypes.POINTER(ctypes.c_uint32)]
    function.restype = ctypes.c_uint32
    return function


def _read_plan_name(plan_id):
    """Read the exact Unicode name, independent of powercfg's output code page.

    PowerReadFriendlyName returns a UTF-16 string and a size in bytes. Bound
    allocations and retries if a concurrent rename grows the required buffer.
    A failed native read must fail the list, not fall back to a lossy CLI name
    used later by the rename/delete concurrency checks.
    """
    identifier = _Guid.from_buffer_copy(uuid.UUID(resolve_guid(plan_id)).bytes_le)
    read = _friendly_name_reader()
    size = ctypes.c_uint32()
    code = read(None, ctypes.byref(identifier), None, None, None, ctypes.byref(size))
    if code not in (0, 234):  # ERROR_SUCCESS / ERROR_MORE_DATA
        raise OSError(code, "无法读取电源计划的 Unicode 名称。")
    for _ in range(3):
        capacity = size.value
        if capacity < 2 or capacity > 65536 or capacity % 2:
            raise ValueError("系统返回的电源计划名称长度无效。")
        buffer = (ctypes.c_ubyte * capacity)()
        code = read(None, ctypes.byref(identifier), None, None, buffer, ctypes.byref(size))
        if code == 234:
            continue
        if code:
            raise OSError(code, "无法读取电源计划的 Unicode 名称。")
        if size.value < 2 or size.value > capacity or size.value % 2:
            raise ValueError("系统返回的电源计划名称长度无效。")
        text = bytes(buffer[:size.value]).decode("utf-16-le")
        if not text.endswith("\0") or "\0" in text[:-1]:
            raise ValueError("系统返回的电源计划名称格式无效。")
        return text[:-1]
    raise RuntimeError("读取期间电源计划名称持续变化，请刷新后重试。")


def powercfg(*arguments, **options):
    """Compatibility wrapper; tests and callers may replace either layer."""
    return system.powercfg(*arguments, **options)


def list_plans():
    plans = []
    seen = set()
    for line in powercfg("/list").splitlines():
        match = PLAN.search(line)
        if not match:
            if re.search(GUID_TEXT, line, re.I):
                raise ValueError("无法识别系统返回的计划，请刷新。")
            continue
        guid, _display_name, active = match.groups()
        guid = resolve_guid(guid)
        if guid in seen:
            raise ValueError("计划列表有重复项，请刷新。")
        seen.add(guid)
        name = _read_plan_name(guid)
        plans.append({"id": guid, "name": name, "active": bool(active),
                      "timeouts": read_timeouts(guid)})
    if not plans:
        raise ValueError("系统没有返回可识别的电源计划。")
    if sum(plan["active"] for plan in plans) != 1:
        raise ValueError("无法确认当前启用的计划，请刷新。")
    return plans


def get_active_plan_id():
    output = powercfg("/getactivescheme")
    identifiers = ACTIVE.findall(output)
    if len(identifiers) != 1:
        raise ValueError("无法唯一识别系统返回的电源计划 GUID。")
    return resolve_guid(identifiers[0])


def activate(plan_id):
    guid = resolve_guid(plan_id)
    current = list_plans()
    target = next((plan for plan in current if plan["id"] == guid), None)
    if target is None:
        raise ValueError("该计划已不存在，请刷新。")
    if target["active"]:
        return current
    active = next((plan["id"] for plan in current if plan["active"]), None)
    if active is None:
        raise ValueError("无法确认当前启用的计划，请刷新。")
    with privileged.open_session("activate", plan_id=guid) as session:
        session.set_active(guid, active)
    try:
        updated = list_plans()
    except Exception as error:
        raise elevation.ElevationUnconfirmed(
            "切换后无法读回计划列表，结果未确认。请刷新核对。"
        ) from error
    if not any(plan["id"] == guid and plan["active"] for plan in updated):
        raise elevation.ElevationUnconfirmed(
            "系统未确认切换成功，结果未确认。请刷新查看当前状态。"
        )
    return updated
