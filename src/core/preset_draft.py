"""Validate a pasted assistant draft and build a read-only preview from Windows evidence."""

import json

from core.plan_review import review_snapshot
from core.read_power_settings import CATALOG, uint32
from core.validation import resolve_guid


_LIMIT = 8192


class DraftFormatError(ValueError):
    pass


def _unique_fields(items):
    result = dict(items)
    if len(result) != len(items):
        raise DraftFormatError("草案含重复字段，请重新复制。")
    return result


def _bad_number(_):
    raise DraftFormatError("草案只能使用有效整数。")


def parse_draft(raw):
    if type(raw) is not str or len(raw) > _LIMIT:
        raise DraftFormatError("只接受不超过 8192 字符的 JSON 草案。")
    try:
        payload = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_bad_number)
    except DraftFormatError:
        raise
    except (ValueError, RecursionError):
        raise DraftFormatError("草案不是有效 JSON，请只粘贴 JSON 对象。") from None
    if (type(payload) is not dict or set(payload) != {"schema_version", "plan_id", "supply", "changes"}
            or type(payload["schema_version"]) is not int or payload["schema_version"] != 1
            or payload["supply"] not in ("ac", "dc") or type(payload["changes"]) is not list
            or not 1 <= len(payload["changes"]) <= len(CATALOG)):
        raise DraftFormatError("草案需要版本、基底、单一供电侧和 1 至 5 项参数，不能包含执行或确认字段。")
    plan_id = resolve_guid(payload["plan_id"])
    changes = {}
    for row in payload["changes"]:
        if type(row) is not dict or set(row) != {"group_id", "setting_id", "value", "unit"}:
            raise DraftFormatError("每项参数只接受分组、参数标识、目标值和单位。")
        key = resolve_guid(row["group_id"]), resolve_guid(row["setting_id"])
        if key not in CATALOG or key in changes:
            raise DraftFormatError("草案含未知参数或重复参数，未尝试读取系统。")
        unit = CATALOG[key][2]
        if row["unit"] != unit or not uint32(row["value"]):
            raise DraftFormatError("参数单位不匹配，或目标值不是有效的非负整数。")
        changes[key] = row["value"]
    return plan_id, payload["supply"], changes


def _within(value, domain):
    if domain["kind"] == "enum":
        return any(choice["value"] == value for choice in domain["choices"])
    low, high, step = domain["minimum"], domain["maximum"], domain["step"]
    return low <= value <= high and (value - low) % step == 0


def preview_draft(raw, read_base):
    plan_id, side, changes = parse_draft(raw)
    snapshot = read_base(plan_id)
    rows = []
    issues = []
    result = {"status": "blocked", "plan_id": plan_id, "supply": side, "changes": rows, "issues": issues}
    if snapshot["status"] not in ("available", "partial") or snapshot["plan_id"] != plan_id:
        issues.append("无法核对所选基底。请刷新计划或重新提供现有计划的 GUID。")
        return result
    planned = {(row["group_id"], row["setting_id"]): dict(row) for row in snapshot["settings"]}
    for index, (key, value) in enumerate(changes.items()):
        row = planned.get(key)
        name, _, unit, _ = CATALOG[key]
        if not row or row["value_status"] != "available" or not row["allowed_values"]:
            issues.append(f"{name}：本机参数或当前值无法核对。")
            continue
        current = row[side + "_value"]
        if not _within(value, row["allowed_values"]):
            issues.append(f"{name}：目标值超出本机范围、枚举或步长，未进行换算或钳制。")
            continue
        row[side + "_value"] = value
        if value != current:
            rows.append({"input_index": index, "name": name, "before": current, "after": value, "unit": unit})
    processor_keys = {key for key in CATALOG if CATALOG[key][2] == "%"}
    if processor_keys.intersection(changes) and not all(
            key in planned and planned[key]["value_status"] == "available" for key in processor_keys):
        issues.append("处理器上下限需要一起核对；本机无法核对其中一项。")
    conflicts = review_snapshot({**snapshot, "settings": list(planned.values())})["conflicts"]
    issues.extend(conflict["message"] for conflict in conflicts if conflict["side"] == side)
    if not rows and not issues:
        issues.append("没有实际变化，不会创建副本。")
    if rows and not issues:
        result["status"] = "preview_only"
    return result
