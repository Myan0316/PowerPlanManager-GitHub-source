"""Action router for the desktop bridge. All system work is implemented in Python."""

import os
from pathlib import Path

from core.common import appearance
from core.monitoring import diagnostics
from core.power import plans, power_plans, presets, settings, visibility
from core.common.version import VERSION

SYSTEM32 = Path(os.environ["SystemRoot"]) / "System32"


def _required(values, name):
    if name not in values:
        raise ValueError(f"缺少参数：{name}")
    return values[name]


def _boolean(values, name):
    """Return an explicit JSON boolean; omitted means False, other types are refused."""
    if name not in values:
        return False
    value = values[name]
    if not isinstance(value, bool):
        raise ValueError(f"参数 {name} 必须是布尔值。")
    return value


def _legacy_plan(plan):
    """Restore the old plan-object field names used by management.js."""
    return {
        "Id": plan["id"],
        "Name": plan["name"],
        "IsActive": plan["active"],
    }


def _snapshot(plan_id, include_hidden):
    plan = plans.get_managed_plan(plan_id)
    data = settings.snapshot(plan["id"], include_hidden)
    for setting in data["Settings"]:
        reason = settings.read_only_reason(setting, setting["AcValue"])
        if not reason:
            reason = settings.read_only_reason(setting, setting["DcValue"])
        setting["ReadOnlyReason"] = reason or ""
    data["Version"] = VERSION
    return data


def execute(action, *, _notify=None, _authorization=None, **values):
    """Dispatch a whitelisted action and return {value, backup} for this call.

    ``backup`` starts empty on every call, so a previous operation's path can
    never leak into a later result.
    """
    backup = None
    if action == "presets":
        result = presets.list_presets()
        available = power_plans.list_plans()
        for preset in result:
            preset["BaseId"] = presets.default_base(available, preset["Id"])
    elif action == "previewPreset":
        result = presets.preview(_required(values, "preset"), _required(values, "id"),
                                 values.get("version", presets.CLASSIC))
    elif action == "createPreset":
        result = presets.create(_required(values, "id"), _required(values, "name"),
                                _required(values, "items"), _boolean(values, "activate"),
                                expected_active=values.get("expectedActive"),
                                preset_id=values.get("preset"), version=values.get("version", presets.CLASSIC),
                                token=values.get("token"))
    elif action == "diagnostics":
        result = {key: diagnostics.query(key) for key in diagnostics.REPORTS}
    elif action == "adminReport":
        result = diagnostics.query(_required(values, "command"), authorize=True)
    elif action == "copy":
        result = _legacy_plan(
            plans.copy_plan(_required(values, "id"), _required(values, "name"))
        )
    elif action == "rename":
        plan, backup = plans.rename_plan(
            _required(values, "id"),
            _required(values, "name"),
            _required(values, "expected"),
        )
        result = _legacy_plan(plan)
    elif action == "delete":
        result = backup = plans.delete_plan(
            _required(values, "id"), _required(values, "expected")
        )
    elif action == "export":
        result = plans.export_plan(
            _required(values, "id"),
            _required(values, "path"),
            _boolean(values, "overwrite"),
        )
    elif action == "import":
        result = _legacy_plan(plans.import_plan(_required(values, "path")))
    elif action == "snapshot":
        result = _snapshot(_required(values, "id"), _boolean(values, "hidden"))
    elif action == "saveBatch":
        from core.power.batch import BatchRun
        result = BatchRun(values, notify=_notify, authorization=_authorization).run()
        backup = result["backupPath"]
    elif action == "save":
        result = settings.save_setting(
            _required(values, "id"),
            _required(values, "setting"),
            _required(values, "ac"),
            _required(values, "dc"),
        )
        backup = result["BackupPath"]
    elif action == "visibility":
        plan = plans.get_managed_plan(_required(values, "id"))
        result = visibility.visibility_data(plan["id"])
    elif action == "reveal":
        result = visibility.enable_visibility(
            _required(values, "snapshot"), _required(values, "name")
        )
        backup = result
    elif action == "restoreVisibility":
        visibility.restore_visibility(_required(values, "path"))
        result = None
    elif action == "appearance":
        result = appearance.read_appearance()
    elif action == "setAppearance":
        result = appearance.save_appearance(
            _required(values, "mode"), _required(values, "accent")
        )
    else:
        raise ValueError("未知操作")
    return {"value": result, "backup": backup}


__all__ = ["SYSTEM32", "execute"]
