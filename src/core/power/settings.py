"""powercfg /query and /qh parsing, validation and guarded AC/DC writes."""

import re

from core.platform import elevation
from core.power import power_plans
from core.platform import privileged, system
from core.common.paths import backups_directory
from core.common.validation import (
    GUID_TEXT,
    UINT32_MAX,
    parse_input_number,
    parse_powercfg_number,
    resolve_guid,
)

GROUP_LINE = re.compile(
    rf"(?i)^\s*(?:子组|Subgroup)\s+GUID\s*:\s*({GUID_TEXT})\s*(?:\((.*)\))?\s*$"
)
GROUP_PREFIX = re.compile(r"(?i)^\s*(?:子组|Subgroup)\s+GUID\s*:")
SETTING_LINE = re.compile(
    rf"(?i)^\s*(?:电源设置|Power Setting)\s+GUID\s*:\s*({GUID_TEXT})\s*(?:\((.*)\))?\s*$"
)
SETTING_PREFIX = re.compile(r"(?i)^\s*(?:电源设置|Power Setting)\s+GUID\s*:")
FIELD_LINE = re.compile(
    r"(?i)^\s*(?P<label>最小可能的设置|最大可能的设置|可能的设置增量|"
    r"当前交流电源设置索引|当前直流电源设置索引|Minimum Possible Setting|"
    r"Maximum Possible Setting|Possible Settings? [Ii]ncrement|"
    r"Current AC Power Setting Index|Current DC Power Setting Index)\s*:\s*(?P<value>\S+)\s*$"
)
UNIT_LINE = re.compile(
    r"(?i)^\s*(?:可能的设置单位|Possible Settings? Units?)\s*:\s*(?P<value>.*)$"
)
CHOICE_LINE = re.compile(
    r"(?i)^\s*(?:可能的设置索引|Possible Setting Index)\s*:\s*(?P<value>\S+)\s*$"
)
FRIENDLY_LINE = re.compile(
    r"(?i)^\s*(?:可能的设置友好名称|Possible Setting Friendly Name)\s*:\s*(?P<value>.*)$"
)
SIDE_NAMES = {"Ac": "交流", "Dc": "直流"}
NO_WRITE_CODES = {
    "cancelled", "start_failed", "connect_timeout", "validation",
    "state_changed", "policy_denied",
}


def _field_property(label):
    if re.match(r"(?i)^(最小|Minimum)", label):
        return "Min"
    if re.match(r"(?i)^(最大|Maximum)", label):
        return "Max"
    if re.match(r"(?i)^(可能|Possible)", label):
        return "Increment"
    if re.match(r"(?i)^(当前交流|Current AC)", label):
        return "AcValue"
    return "DcValue"


def parse_settings(output):
    """Parse Chinese or English powercfg settings output.

    Unknown or ambiguous metadata is retained as a read-only setting instead of
    guessing values. Duplicate setting GUIDs and unrecognized GUID lines abort.
    """
    settings = []
    group_id = None
    group_name = ""
    current = None

    def finish():
        nonlocal current
        if current is not None:
            settings.append(current)
            current = None

    for line in output.splitlines():
        match = GROUP_LINE.match(line)
        if match:
            finish()
            group_id = resolve_guid(match.group(1))
            group_name = match.group(2) or ""
            continue
        if GROUP_PREFIX.match(line):
            raise ValueError("系统返回了无法识别的子组标识，已停止编辑。")

        match = SETTING_LINE.match(line)
        if match:
            finish()
            current = {
                "GroupId": group_id,
                "GroupName": group_name,
                "SettingId": resolve_guid(match.group(1)),
                "Name": match.group(2) or "",
                "Unit": "",
                "Min": None,
                "Max": None,
                "Increment": None,
                "AcValue": None,
                "DcValue": None,
                "Choices": [],
                "MetadataError": "",
                "SeenFields": set(),
            }
            continue
        if SETTING_PREFIX.match(line):
            raise ValueError("系统返回了无法识别的设置标识，已停止编辑。")
        if current is None:
            continue

        field = FIELD_LINE.match(line)
        if field:
            prop = _field_property(field.group("label"))
            if prop in current["SeenFields"]:
                current["MetadataError"] = "设置元数据含重复字段，保持只读。"
            current["SeenFields"].add(prop)
            current[prop] = parse_powercfg_number(field.group("value"))
            if current[prop] is None:
                current["MetadataError"] = "设置数值无法可靠识别，保持只读。"
            continue

        unit = UNIT_LINE.match(line)
        if unit:
            current["Unit"] = unit.group("value").strip()
            continue

        choice = CHOICE_LINE.match(line)
        if choice:
            raw = choice.group("value")
            value = parse_powercfg_number(raw)
            unambiguous_hex = bool(
                re.fullmatch(r"(?i)[0-9a-f]{1,8}", raw) and re.search(r"(?i)[a-f]", raw)
            )
            if unambiguous_hex:
                value = parse_powercfg_number("0x" + raw)
            if not raw.lower().startswith("0x") and not unambiguous_hex and (
                value is None or value > 9
            ):
                current["MetadataError"] = (
                    "此枚举索引的数字格式无法可靠确认，当前版本保持只读。"
                )
                value = None
            if value is None:
                current["MetadataError"] = "此枚举索引无法可靠确认，当前版本保持只读。"
            current["Choices"].append({"Value": value, "Name": "", "RawValue": raw})
            continue

        friendly = FRIENDLY_LINE.match(line)
        if friendly and current["Choices"]:
            current["Choices"][-1]["Name"] = friendly.group("value")
            continue

    finish()
    if not settings:
        raise ValueError(
            "没有读取到可识别的设置。当前版本只支持中文或英文 powercfg 设置输出，"
            "其他语言不会猜测写入。"
        )
    seen = set()
    for setting in settings:
        key = (setting["GroupId"] or "") + "/" + setting["SettingId"]
        if key in seen:
            raise ValueError("设置列表存在重复 GUID，已停止编辑。")
        seen.add(key)
        setting.pop("SeenFields", None)
        if not setting["GroupId"] or setting["AcValue"] is None or setting["DcValue"] is None:
            setting["MetadataError"] = "没有完整的分组或交流/直流当前值，保持只读。"
        if any(not str(choice["Name"]).strip() for choice in setting["Choices"]):
            setting["MetadataError"] = "枚举名称缺失，保持只读。"
    return settings


def snapshot(plan_id, include_hidden=False, *, group_id=None):
    guid = resolve_guid(plan_id)
    scope = (resolve_guid(group_id),) if group_id is not None else ()
    output = system.powercfg("/qh" if include_hidden else "/query", guid, *scope)
    try:
        settings = parse_settings(output)
        settings_error = ""
    except Exception as error:  # parse failures are reported to the UI, not raised
        settings = []
        settings_error = str(error)
    return {
        "PlanId": guid,
        "RawOutput": output,
        "Settings": settings,
        "SettingsError": settings_error,
    }


def read_only_reason(setting, value):
    """Return a user-facing reason when a value may not be written, else None."""
    if setting is None:
        return "没有选择设置。"
    number = parse_input_number(value)
    if number is None:
        return "数值必须是 0 到 4294967295 之间的十进制整数。"
    if setting.get("MetadataError"):
        return setting["MetadataError"]
    choices = setting.get("Choices") or []
    if choices:
        if any(choice.get("Value") is None for choice in choices):
            return "枚举元数据不完整，保持只读。"
        if not any(choice.get("Value") == number for choice in choices):
            allowed = ", ".join(str(choice.get("Value")) for choice in choices)
            return f"只能使用列出的枚举值：{allowed}。"
        return None
    minimum = setting.get("Min")
    maximum = setting.get("Max")
    increment = setting.get("Increment")
    if (
        minimum is None
        or maximum is None
        or increment is None
        or minimum > maximum
        or maximum > UINT32_MAX
        or increment < 1
    ):
        return "该设置没有完整可靠的范围和步长，保持只读。"
    if number < minimum or number > maximum:
        return f"数值必须在 {minimum} 到 {maximum} 之间。"
    if (number - minimum) % increment:
        return f"数值必须从 {minimum} 开始按 {increment} 递增。"
    return None


def assert_setting_value(setting, value):
    reason = read_only_reason(setting, value)
    if reason:
        raise ValueError(reason)
    return parse_input_number(value)


def get_managed_setting(plan_id, group_id, setting_id):
    group = resolve_guid(group_id)
    setting = resolve_guid(setting_id)
    for include_hidden in (False, True):
        data = snapshot(plan_id, include_hidden)
        if data["SettingsError"]:
            raise ValueError(data["SettingsError"])
        matches = [
            item for item in data["Settings"]
            if item["GroupId"] == group and item["SettingId"] == setting
        ]
        if len(matches) > 1:
            raise ValueError("目标设置已不存在或无法唯一识别，请重新打开编辑窗口。")
        if len(matches) == 1:
            return matches[0]
    raise ValueError("目标设置已不存在或无法唯一识别，请重新打开编辑窗口。")


def _same_number(actual, expected):
    if actual is None or expected is None:
        return actual is None and expected is None
    parsed = parse_input_number(expected)
    return parsed is not None and actual == parsed


def assert_setting_snapshot(actual, ac_value, dc_value):
    if (
        actual.get("AcValue") is None
        or actual.get("DcValue") is None
        or not _same_number(actual.get("AcValue"), ac_value)
        or not _same_number(actual.get("DcValue"), dc_value)
    ):
        raise RuntimeError(
            "设置已被其他程序改变或读取不完整；已停止后续写入，请刷新后重试。"
        )


def save_setting(plan_id, setting, ac_value, dc_value, backup_root=None):
    """Validate, back up, write both sides and verify, rolling back this attempt."""
    from core.power import plans  # local import avoids a plans/settings import cycle

    if not isinstance(setting, dict):
        raise ValueError("设置数据无效，请重新打开编辑窗口。")
    group_id = resolve_guid(setting.get("GroupId"))
    setting_id = resolve_guid(setting.get("SettingId"))
    plan = plans.get_managed_plan(plan_id)
    fresh = get_managed_setting(plan["id"], group_id, setting_id)
    assert_setting_snapshot(
        fresh, setting.get("AcValue"), setting.get("DcValue")
    )
    try:
        target_ac = assert_setting_value(fresh, ac_value)
    except ValueError as error:
        raise ValueError(f"交流值无效：{error}") from error
    try:
        target_dc = assert_setting_value(fresh, dc_value)
    except ValueError as error:
        raise ValueError(f"直流值无效：{error}") from error
    old_ac = fresh["AcValue"]
    old_dc = fresh["DcValue"]
    if old_ac == target_ac and old_dc == target_dc:
        return {"BackupPath": None, "Changed": False, "PlanId": plan["id"]}

    backup = plans.backup_plan(plan, backup_root)
    attempted = {"Ac": False, "Dc": False}
    expected = {"Ac": old_ac, "Dc": old_dc}
    targets = {"Ac": target_ac, "Dc": target_dc}
    session = privileged.open_session(
        "save", plan_id=plan["id"], group_id=group_id, setting_id=setting_id
    )
    with session:
        try:
            for side in ("Ac", "Dc"):
                target = targets[side]
                if target == expected[side]:
                    continue
                plan = plans.get_managed_plan(plan["id"])
                now = get_managed_setting(plan["id"], group_id, setting_id)
                assert_setting_snapshot(now, expected["Ac"], expected["Dc"])
                reason = read_only_reason(now, target)
                if reason:
                    raise RuntimeError(f"设置范围已变化：{reason}")
                try:
                    session.set_value(
                        side, target, expected["Ac"], expected["Dc"]
                    )
                except Exception as write_error:
                    if (isinstance(write_error, elevation.ElevationError)
                            and write_error.code not in NO_WRITE_CODES):
                        # The primitive may have reached the system; let the
                        # rollback path inspect the actual state.
                        attempted[side] = True
                    raise
                attempted[side] = True
                expected[side] = target
                try:
                    now = get_managed_setting(plan["id"], group_id, setting_id)
                    assert_setting_snapshot(now, expected["Ac"], expected["Dc"])
                except Exception as read_error:
                    raise elevation.ElevationUnconfirmed(
                        f"设置写入后无法确认{side}侧值，结果未确认。"
                        "请刷新核对。"
                    ) from read_error

            # Only refresh the active plan if it is still the target.
            if power_plans.get_active_plan_id() == plan["id"]:
                session.set_active(plan["id"], plan["id"])
            try:
                now = get_managed_setting(plan["id"], group_id, setting_id)
                assert_setting_snapshot(now, target_ac, target_dc)
            except Exception as read_error:
                raise elevation.ElevationUnconfirmed(
                    "设置写入后最终读回不一致，结果未确认。请刷新核对。"
                ) from read_error
            return {"BackupPath": backup, "Changed": True, "PlanId": plan["id"]}
        except Exception as error:
            original = str(error)
            rollback = []
            role = {"Ac": "交流", "Dc": "直流"}
            did_restore = False
            unconfirmed = (
                isinstance(error, elevation.ElevationError)
                and error.unconfirmed
            )
            for side in ("Dc", "Ac"):
                if not attempted[side]:
                    continue
                old = old_ac if side == "Ac" else old_dc
                target = targets[side]
                prop = side + "Value"
                try:
                    plan = plans.get_managed_plan(plan["id"])
                    now = get_managed_setting(plan["id"], group_id, setting_id)
                    if now.get(prop) == old:
                        rollback.append(f"{role[side]}值保持原值")
                        continue
                    if now.get(prop) is None or now.get(prop) != target:
                        rollback.append(
                            f"{role[side]}值已由其他来源改变或无法读取，未覆盖"
                        )
                        continue
                    reason = read_only_reason(now, old)
                    if reason:
                        rollback.append(
                            f"{role[side]}值元数据已变化，无法安全恢复：{reason}"
                        )
                        continue
                    session.set_value(
                        side, old, now["AcValue"], now["DcValue"]
                    )
                    verify = get_managed_setting(plan["id"], group_id, setting_id)
                    if verify.get(prop) != old:
                        raise elevation.ElevationUnconfirmed(
                            "恢复后核对不一致，结果未确认。"
                        )
                    did_restore = True
                    rollback.append(f"{role[side]}值已恢复并核对")
                except Exception as rollback_error:
                    # A failed rollback leaves a partial/unknown state even
                    # when the original error was a clean command failure.
                    unconfirmed = True
                    rollback.append(
                        f"{role[side]}值恢复未确认：{rollback_error}"
                    )
            if did_restore:
                try:
                    if power_plans.get_active_plan_id() == plan["id"]:
                        session.set_active(plan["id"], plan["id"])
                except Exception as refresh_error:
                    if (isinstance(refresh_error, elevation.ElevationError)
                            and refresh_error.unconfirmed):
                        unconfirmed = True
                    rollback.append(
                        f"恢复值已写入，但刷新当前计划失败：{refresh_error}"
                    )
            if not rollback:
                rollback.append("未开始写入设置值")
            message = (
                f"设置修改未完成：{original}\n{'；'.join(rollback)}。"
                f"\n备份：{backup}"
            )
            if unconfirmed:
                raise elevation.ElevationUnconfirmed(message) from error
            raise RuntimeError(message) from error
