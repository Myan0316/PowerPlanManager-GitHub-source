import os
import re
import subprocess
from pathlib import Path
from uuid import UUID

from core.timeouts import read_timeouts

GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PLAN = re.compile(rf"({GUID})\s*\((.*)\)\s*(\*)?\s*$", re.I)


def powercfg(*arguments):
    executable = Path(os.environ["SystemRoot"]) / "System32" / "powercfg.exe"
    result = subprocess.run(
        [str(executable), *arguments], capture_output=True, encoding="mbcs",
        errors="replace", timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "系统电源操作失败")
    return result.stdout


def list_plans():
    plans = []
    seen = set()
    for line in powercfg("/list").splitlines():
        match = PLAN.search(line)
        if not match:
            if re.search(GUID, line, re.I):
                raise ValueError("无法识别系统返回的计划，请刷新。")
            continue
        guid, name, active = match.groups()
        guid = guid.lower()
        if guid in seen:
            raise ValueError("计划列表有重复项，请刷新。")
        seen.add(guid)
        plans.append({"id": guid, "name": name, "active": bool(active),
                      "timeouts": read_timeouts(guid)})
    if sum(plan["active"] for plan in plans) != 1:
        raise ValueError("无法确认当前启用的计划，请刷新。")
    return plans


def activate(plan_id):
    guid = str(UUID(plan_id))
    current = list_plans()
    target = next((plan for plan in current if plan["id"] == guid), None)
    if target is None:
        raise ValueError("该计划已不存在，请刷新。")
    if target["active"]:
        return current
    powercfg("/setactive", guid)
    updated = list_plans()
    if not any(plan["id"] == guid and plan["active"] for plan in updated):
        raise RuntimeError("系统未确认切换成功，请刷新查看当前状态。")
    return updated
