import ctypes
from functools import lru_cache
import os
import re
import uuid

from core.platform import elevation, privileged, system
from core.common.timeouts import read_timeouts
from core.common.validation import GUID_TEXT, resolve_guid

PLAN_ID = re.compile(rf"^\s*[^:\r\n]+:\s*({GUID_TEXT})", re.I)
PLAN = re.compile(r"^\s*\(.*\)\s*(\*)?\s*$")
ACTIVE = re.compile(rf"(?im)^\s*[^:\r\n]+:\s*({GUID_TEXT})\s*\(.*\)\s*$", re.I)


class PlanListError(ValueError):
    """An incomplete plan inventory can only be used for display."""

    def __init__(self, problems, plans):
        super().__init__("\n".join(problems))
        self.plans = [dict(plan, active=False) for plan in plans]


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
    Names used by rename/delete concurrency checks must come from this read.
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
        name = text.rstrip("\0")
        if name == text or "\0" in name:
            raise ValueError("系统返回的电源计划名称格式无效。")
        return name
    raise RuntimeError("读取期间电源计划名称持续变化，请刷新后重试。")


def powercfg(*arguments, **options):
    """Compatibility wrapper; tests and callers may replace either layer."""
    return system.powercfg(*arguments, **options)


def list_plans():
    """Read a complete, validated list or raise with any safe display rows."""
    rows = {}
    seen = set()
    problems = []
    for line in powercfg("/list").splitlines():
        identifier = PLAN_ID.match(line)
        if not identifier:
            if match := re.search(GUID_TEXT, line, re.I):
                problems.append(f"{match[0]}：无法识别计划条目。")
            continue
        guid = identifier[1].lower()
        if guid in seen:
            rows.pop(guid, None)
            problems.append(f"{guid}：计划列表有重复项。")
            continue
        seen.add(guid)
        match = PLAN.fullmatch(line[identifier.end():])
        if not match:
            problems.append(f"{guid}：无法识别计划条目。")
            continue
        rows[guid] = bool(match[1])

    plans = []
    for guid, active in rows.items():
        try:
            name = _read_plan_name(guid)
        except (OSError, ValueError, RuntimeError) as error:
            problems.append(f"{guid}：{error}")
            continue
        plans.append({"id": guid, "name": name, "active": active,
                      "timeouts": read_timeouts(guid)})

    active_ids = [plan["id"] for plan in plans if plan["active"]]
    if not seen and not problems:
        problems.append("系统没有返回可识别的电源计划。")
    elif len(active_ids) != 1:
        problems.append("无法唯一确认当前启用的计划。")
    elif not problems:
        try:
            if get_active_plan_id() != active_ids[0]:
                problems.append("计划列表与系统返回的当前启用计划不一致。")
        except (OSError, ValueError, RuntimeError) as error:
            problems.append(f"无法核对当前启用的计划：{error}")
    if problems:
        raise PlanListError(problems, plans)
    return plans


def get_active_plan_id():
    output = powercfg("/getactivescheme")
    identifiers = ACTIVE.findall(output)
    if len(identifiers) != 1:
        raise ValueError("无法唯一识别系统返回的电源计划 GUID。")
    return resolve_guid(identifiers[0])


def activate(plan_id, *, expected_active=None, local_only=False, before_local_submit=None):
    if before_local_submit is not None and not local_only:
        raise ValueError("A local submission check cannot authorize an elevated operation.")
    guid = resolve_guid(plan_id)
    current = list_plans()
    if expected_active is not None and not any(
            plan["active"] and plan["id"] == expected_active for plan in current):
        raise ValueError("当前启用的计划已改变。请刷新后重新确认。")
    target = next((plan for plan in current if plan["id"] == guid), None)
    if target is None:
        raise ValueError("该计划已不存在，请刷新。")
    if target["active"]:
        return current
    active = next((plan["id"] for plan in current if plan["active"]), None)
    if active is None:
        raise ValueError("无法确认当前启用的计划，请刷新。")
    try:
        if local_only:
            # The caller just re-read the reviewed copy. Do not wait through
            # UAC and then apply settings the user did not confirm.
            from core.platform import elevation_server
            config = elevation.SessionConfig(operation="activate", plan_id=guid).validate()
            options = {} if before_local_submit is None else {"before_submit": before_local_submit}
            receipt = elevation_server.execute_local(
                config, "setactive", {"PlanId": guid, "ExpectedActive": active}, **options
            )
        else:
            with privileged.open_session("activate", plan_id=guid) as session:
                receipt = session.set_active(guid, active)
    except elevation.ElevationError as error:
        if error.unconfirmed or error.code in {
            "cancelled", "start_failed", "connect_timeout", "validation", "state_changed",
        }:
            raise
        try:
            actual = get_active_plan_id()
        except Exception:
            actual = None
        if actual != active:
            raise elevation.ElevationUnconfirmed(
                "切换报错，且当前计划未能证实保持不变。请刷新核对。"
            ) from error
        if local_only and error.code in {"access_denied", "policy_denied"}:
            raise elevation.ElevationDenied(
                "Windows 不允许用当前权限启用副本。未申请更高权限，当前计划没有改变。",
                code=error.code,
            ) from error
        raise
    if not isinstance(receipt, dict) or receipt.get("Changed") is not True or receipt.get("PlanId") != guid:
        raise elevation.ElevationUnconfirmed(
            "切换没有返回有效的写入回执。请刷新核对。"
        )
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
