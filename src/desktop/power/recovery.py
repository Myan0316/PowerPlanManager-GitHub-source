"""Read back the affected object before releasing an unconfirmed-write guard."""

from core.power import power_plans, settings, visibility
from core.common.validation import UINT32_MAX, resolve_guid


def _setting_target(item):
    return {"GroupId": resolve_guid(item.get("GroupId")),
            "SettingId": resolve_guid(item.get("SettingId"))}


def operation_target(action, values):
    """Capture direct targets; restore errors carry their actual loaded IDs."""
    if action == "saveBatch":
        return {"kind": "settings", "plan": resolve_guid(values["id"]),
                "requestId": values["requestId"],
                "items": [{"GroupId": resolve_guid(item["groupId"]),
                           "SettingId": resolve_guid(item["settingId"]),
                           "expected": dict(item["expected"])} for item in values["items"]]}
    if action == "save":
        return {"kind": "settings", "plan": resolve_guid(values.get("id")),
                "items": [_setting_target(values.get("setting") or {})]}
    if action == "restoreVisibility":
        # The restore implementation reads the record once and attaches the
        # exact IDs it used to any unknown-result error. A separate read here
        # could capture a different object if the file changes before restore.
        return None
    if action == "reveal":
        item = values.get("snapshot") or {}
        return {"kind": "visibility", "group": resolve_guid(item.get("GroupId")),
                "setting": resolve_guid(item["SettingId"]) if item.get("SettingId") else ""}
    return {"kind": "plans"}


def preset_target(result):
    return {"kind": "settings", "plan": resolve_guid(result.get("PlanId")),
            "items": [_setting_target(item) for item in result["RecoverySettings"]]}


def verify(target, plan_list):
    """Confirm readable current state, never replay or undo the uncertain write.

    Values need not equal the original request: cancellation, partial writes,
    or an external change are all possible. A successful fresh read establishes
    what exists now; future edits still have their own expected-value checks.
    """
    if not isinstance(target, dict):
        raise ValueError("缺少上次写入的核对目标，无法解除保护。")
    active = [plan["id"] for plan in plan_list if plan.get("active")]
    if len(active) != 1 or power_plans.get_active_plan_id() != active[0]:
        raise ValueError("活动计划仍无法一致读回。")
    kind = target.get("kind")
    if kind in {"active", "plans"}:
        return
    if kind == "visibility":
        current = visibility.get_attribute_state(target["group"], target["setting"])
        if (current.get("GroupId") != target["group"]
                or current.get("SettingId", "") != target["setting"]):
            raise ValueError("显示属性读回目标不一致。")
        value = current.get("Value")
        if not (current.get("Exists") is True and current.get("Kind") == "DWord"
                and type(value) is int and 0 <= value <= UINT32_MAX):
            raise ValueError("上次修改的显示属性仍无法可靠读取。")
        return
    if kind == "draft_copy":
        from core.power.draft_copy_review import observed_source_digest
        identifier = resolve_guid(target["plan"])
        if any(plan["id"] == identifier for plan in plan_list):
            observed_source_digest(identifier, settings.snapshot(identifier, True))
        return
    if kind != "settings":
        raise ValueError("未知的写入核对目标，保护仍然保留。")
    plan_id = target["plan"]
    if not any(plan["id"] == plan_id for plan in plan_list):
        # A confirmed deletion/absent duplicate leaves no setting to reconcile.
        if target.get("requestId"):
            return {"planId": plan_id, "requestId": target["requestId"], "deleted": True}
        return
    data = settings.snapshot(plan_id, True)
    if data.get("PlanId") != plan_id or data.get("SettingsError") or not data.get("Settings"):
        raise ValueError(data.get("SettingsError") or "目标计划的设置仍无法读回。")
    observed = []
    for item in target["items"]:
        matches = [row for row in data["Settings"]
                   if row.get("GroupId") == item["GroupId"]
                   and row.get("SettingId") == item["SettingId"]]
        if len(matches) != 1:
            raise ValueError("上次修改的设置仍无法唯一读回。")
        row = matches[0]
        for side in ("AcValue", "DcValue"):
            reason = settings.read_only_reason(row, row.get(side))
            if reason:
                raise ValueError("上次修改的设置仍无法可靠核对：" + reason)
        observed.append({"groupId": item["GroupId"], "settingId": item["SettingId"],
                         "ac": row["AcValue"], "dc": row["DcValue"]})
    if target.get("requestId"):
        return {"planId": plan_id, "requestId": target["requestId"], "items": observed}
