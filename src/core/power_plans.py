import re

from core import elevation, privileged, system
from core.timeouts import read_timeouts
from core.validation import GUID_TEXT, resolve_guid

PLAN = re.compile(rf"({GUID_TEXT})\s*\((.*)\)\s*(\*)?\s*$", re.I)
ACTIVE = re.compile(rf"(?im)^\s*[^:\r\n]+:\s*({GUID_TEXT})\s*\(.*\)\s*$", re.I)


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
        guid, name, active = match.groups()
        guid = resolve_guid(guid)
        if guid in seen:
            raise ValueError("计划列表有重复项，请刷新。")
        seen.add(guid)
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
