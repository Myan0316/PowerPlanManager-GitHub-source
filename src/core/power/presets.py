"""v0.5.0 F01: scenario presets built from standard setting GUIDs.

A preset never imports an external .pow.  It clones a base plan that already
exists on this machine, then writes a recipe of standard power-setting GUIDs.
Every recipe item is checked against the base plan's own ``powercfg /qh``
metadata: items the machine does not expose are skipped, numeric targets are
clamped/aligned to the local range and step, and enum targets that the local
metadata does not list are skipped instead of guessed.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from core.power import batch_protocol
from core.platform import elevation
from core.monitoring import hardware
from core.power import plans, power_plans
from core.platform import privileged
from core.power import settings
from core.common.validation import parse_input_number, resolve_guid, validate_plan_name

SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
SUB_USB = "2a737441-1930-4402-8d77-b2bebba308a3"
SUB_PCIE = "501a4d13-42af-4429-9fd1-a8218c268e20"
SUB_WIRELESS = "19cbb8fa-5279-450e-9fac-8a3d5fedd0c1"
SUB_DISK = "0012ee47-9041-4b5d-9b77-535fba8b1442"
SUB_DISPLAY = "7516b95f-f776-4464-8c53-06167f40cc99"
SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
SUB_BACKGROUND = "0d7dbae2-4294-402a-ba8e-26777e8488cd"
SUB_MULTIMEDIA = "9596fb26-9850-41fd-ac3e-f7c3c00afd4b"

# key: (group, setting, Chinese name, category, plain-language explanation)
SETTINGS: dict[str, tuple[str, str, str, str, str]] = {
    "proc_min": (SUB_PROCESSOR, "893dee8e-2bef-41e0-89c6-b55d0929964c",
                 "最小处理器状态", "处理器",
                 "CPU 空闲时允许降到的最低性能百分比。调高可减少从空闲拉起的延迟，调低更省电更凉。"),
    "proc_max": (SUB_PROCESSOR, "bc5038f7-23e0-4960-96da-33abaf5935ec",
                 "最大处理器状态", "处理器",
                 "CPU 允许达到的最高性能百分比。降低上限可能限制提升频率，具体取决于处理器与驱动。"),
    "boost": (SUB_PROCESSOR, "be337238-0d82-4146-a960-4f3749d470c7",
              "处理器性能提升模式", "处理器",
              "控制睿频（Turbo Boost / Precision Boost）激进程度。禁用可能降低发热和性能，效果取决于硬件支持。"),
    "epp": (SUB_PROCESSOR, "36687f9e-e3a5-4dbf-b1dc-15eb381c6863",
            "处理器能效偏好 (EPP)", "处理器",
            "0% 表示纯性能优先，100% 表示纯节能优先。仅在支持硬件调速（HWP / CPPC）的处理器上生效。"),
    "cooling": (SUB_PROCESSOR, "94d3a615-a899-4ac5-ae2b-e4d8f634367f",
                "系统散热方式", "处理器",
                "主动：先提高风扇转速再降频；被动：先降频再考虑风扇，更安静但性能会被限制。"),
    "usb_suspend": (SUB_USB, "48e6b7a6-50f5-4782-a5d4-53bb8f07e226",
                    "USB 选择性暂停", "USB",
                    "允许系统让空闲 USB 设备休眠。禁用可避免鼠标、声卡、采集卡偶发断连和唤醒卡顿。"),
    "aspm": (SUB_PCIE, "ee12f906-d277-404b-b6da-e5fa1a576df5",
             "PCI Express 链接状态电源管理", "PCI Express",
             "让显卡、NVMe 等 PCIe 设备在空闲时进入低功耗链路。关闭可消除唤醒延迟，开启最大节省更省电。"),
    "wireless": (SUB_WIRELESS, "12bbebe6-58d6-4636-95bb-3217ef867c1a",
                 "无线适配器节能模式", "无线适配器",
                 "无线网卡的省电档位。最高性能可降低游戏/远程桌面跳 ping，节能档位更省电但延迟略高。"),
    "disk_off": (SUB_DISK, "6738e2c4-e8a5-4a42-b16a-e040e769756e",
                 "在此时间后关闭硬盘", "硬盘",
                 "机械硬盘空闲多久后停转。设为“从不”可避免再次访问时的数秒卡顿；对固态硬盘影响很小。"),
    "display_off": (SUB_DISPLAY, "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
                    "在此时间后关闭显示器", "显示",
                    "无人操作多久后熄屏。熄屏不会中断下载、渲染或远程任务。"),
    "sleep_after": (SUB_SLEEP, "29f6c1db-86da-48c5-9fdb-f2b67b1f44da",
                    "在此时间后睡眠", "睡眠",
                    "无人操作多久后进入睡眠。“从不”只取消此项空闲睡眠计时，合盖、休眠和设备策略仍可能中断任务。"),
    "hibernate_after": (SUB_SLEEP, "9d7815a6-7ee4-497e-8888-515a05f02364",
                        "在此时间后休眠", "睡眠",
                        "睡眠一段时间后转入休眠（写入硬盘并断电）。“从不”可避免长时任务被休眠打断。"),
    "slideshow": (SUB_BACKGROUND, "309dce9b-bef4-4119-9921-a851fb12f0f4",
                  "桌面背景幻灯片放映", "桌面背景设置",
                  "暂停幻灯片可减少周期性的唤醒和磁盘/GPU 活动，略微省电。"),
    "media_sharing": (SUB_MULTIMEDIA, "03680956-93bc-4294-bba6-4e0f09bb717f",
                      "共享媒体时", "多媒体设置",
                      "当其他设备通过网络读取本机媒体时，是否阻止系统空闲睡眠。"),
    "video_bias": (SUB_MULTIMEDIA, "10778347-1370-4ee0-8bbd-33bdacaade49",
                   "视频播放质量偏好", "多媒体设置",
                   "播放视频时偏向画质性能还是偏向节能。"),
}

# Recipe entries: (setting key, AC target or None = keep base, DC target or None).
PRESETS: dict[str, dict[str, Any]] = {
    "performance": {
        "Name": "预调教满血高性能",
        "Icon": "bolt",
        "Scene": "游戏、编译、渲染等重度负载",
        "Summary": "插电时提高处理器性能偏好，减少多种外设节能。功耗和风扇噪声可能升高，电池侧保持基底值。",
        "Items": [
            ("proc_min", 100, None), ("proc_max", 100, None), ("boost", 2, None),
            ("epp", 0, None), ("cooling", 1, None), ("usb_suspend", 0, None),
            ("aspm", 0, None), ("wireless", 0, None), ("disk_off", 0, None),
            ("video_bias", 1, None),
        ],
    },
    "quiet": {
        "Name": "老电脑养老 · 清凉静音",
        "Icon": "leaf",
        "Scene": "散热老化的笔记本、风扇易狂转设备、日常轻办公与看视频",
        "Summary": "限制处理器上限和提升模式，优先节能和安静。响应和长任务速度可能下降。",
        "Items": [
            ("boost", 0, 0), ("proc_max", 99, 99), ("proc_min", 5, 5),
            ("cooling", 0, 0), ("epp", 75, 80), ("aspm", 2, 2),
            ("wireless", 1, 2), ("slideshow", 1, 1), ("video_bias", 0, 0),
        ],
    },
    "overnight": {
        "Name": "夜间挂机 · 下载渲染不断连",
        "Icon": "moon",
        "Scene": "长时间下载、跑脚本、视频导出、远程桌面值守",
        "Summary": "插电时 5 分钟熄屏，取消空闲睡眠和休眠计时。合盖、拔电或厂商策略仍可能中断任务。",
        "Items": [
            ("display_off", 300, None), ("sleep_after", 0, None),
            ("hibernate_after", 0, None), ("disk_off", 0, None),
            ("usb_suspend", 0, None), ("wireless", 0, None), ("boost", 0, None),
            ("epp", 60, None), ("media_sharing", 1, None),
        ],
    },
    "battery": {
        "Name": "现代笔记本离电长续航",
        "Icon": "battery",
        "Scene": "移动办公，兼顾插电响应与拔电续航",
        "Summary": "接通电源时保持基底计划的均衡响应；使用电池时睿频改为高效模式、EPP 偏节能、缩短熄屏与睡眠时间、开启 PCIe 与无线网卡节能。",
        "Items": [
            ("boost", None, 3), ("epp", None, 70), ("display_off", None, 180),
            ("sleep_after", None, 600), ("aspm", None, 2), ("wireless", None, 3),
            ("video_bias", None, 0),
        ],
    },
}

# Keep the shipped presets as the default until platform measurements exist.
CLASSIC = "classic-v1"
CANDIDATE = "focused-v1"
CANDIDATES = {
    "performance": ("插电时偏向性能，保留提升模式与外设节能。高负载可能增加功耗和噪声。",
                    [("proc_min", 5, None), ("proc_max", 100, None), ("epp", 25, None)]),
    "quiet": ("仅提高能效偏好，继承提升模式和处理器上限，响应速度可能下降。",
              [("epp", 75, 80)]),
    "overnight": ("插电时 5 分钟熄屏并取消空闲睡眠。继承的休眠计时、合盖和拔电仍可能中断任务。",
                  [("display_off", 300, None), ("sleep_after", 0, None)]),
    "battery": ("电池供电时优先节能，3 分钟熄屏、10 分钟睡眠，后台任务可能中断。",
                [("epp", None, 70), ("display_off", None, 180), ("sleep_after", None, 600)]),
}
PRINCIPAL = ("proc_min", "proc_max", "boost", "epp", "display_off", "sleep_after", "hibernate_after")
CORE_ITEMS = {"performance": ("proc_max", "epp"), "quiet": ("epp",), "overnight": ("sleep_after",),
              "battery": ("display_off", "sleep_after")}


def recipe(preset_id, version):
    if not isinstance(preset_id, str) or preset_id not in PRESETS:
        raise ValueError("未知的预设模式。")
    preset = PRESETS[preset_id]
    if version == CLASSIC:
        return preset
    if version != CANDIDATE:
        raise ValueError("配方版本已变化，请重新预览。")
    summary, items = CANDIDATES[preset_id]
    return {**preset, "Summary": summary, "Items": items}


BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
HIGH_PERFORMANCE = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
MAX_ITEMS = 64


def list_presets() -> list[dict[str, Any]]:
    result = []
    for preset_id, preset in PRESETS.items():
        result.append({
            "Id": preset_id,
            "Name": preset["Name"],
            "Icon": preset["Icon"],
            "Scene": preset["Scene"],
            "Summary": preset["Summary"],
            "Count": len(preset["Items"]),
        })
    return result


def default_base(plan_list: list[dict[str, Any]], preset_id: str) -> str | None:
    ids = [plan["id"] for plan in plan_list]
    order = [HIGH_PERFORMANCE, BALANCED] if preset_id == "performance" else [BALANCED, HIGH_PERFORMANCE]
    for candidate in order:
        if candidate in ids:
            return candidate
    active = [plan["id"] for plan in plan_list if plan.get("active")]
    return active[0] if active else (ids[0] if ids else None)


def _key(group: str, setting: str) -> str:
    return (group or "") + "/" + setting


def align_value(setting: dict[str, Any], target: int) -> tuple[int | None, str]:
    """Return (value, note).  ``None`` means the target cannot be applied."""
    choices = setting.get("Choices") or []
    if choices:
        if any(choice.get("Value") == target for choice in choices):
            return target, ""
        return None, "本机不提供此选项值"
    minimum, maximum, step = setting.get("Min"), setting.get("Max"), setting.get("Increment")
    if minimum is None or maximum is None or not step or minimum > maximum:
        return None, "本机范围元数据不完整"
    value = min(max(target, minimum), maximum)
    value = minimum + round((value - minimum) / step) * step
    if value > maximum:
        value -= step
    if value != target:
        return value, f"已按本机范围 {minimum}~{maximum}、步长 {step} 对齐"
    return value, ""


def _side(setting: dict[str, Any], current: Any, target: int | None) -> dict[str, Any]:
    if target is None:
        return {"Current": current, "Target": current, "Changed": False, "Note": "保持基底"}
    value, note = align_value(setting, target)
    if value is None:
        return {"Current": current, "Target": current, "Changed": False,
                "Note": note, "Unsupported": True}
    return {"Current": current, "Target": value, "Changed": value != current, "Note": note}


def preview(preset_id: str, base_id: str, version=CLASSIC) -> dict[str, Any]:
    base = plans.get_managed_plan(base_id)
    return _preview(preset_id, version, base, settings.snapshot(base["id"], True))


def _preview(preset_id, version, base, data):
    preset = recipe(preset_id, version)
    if data.get("PlanId") != base["id"] or not data.get("Settings"):
        raise ValueError(data.get("SettingsError") or "无法核对基底参数。")
    if data["SettingsError"]:
        raise ValueError(data["SettingsError"])
    by_key = {_key(item["GroupId"], item["SettingId"]): item for item in data["Settings"]}
    items = []
    for name, ac, dc in preset["Items"]:
        group, setting_id, label, category, description = SETTINGS[name]
        entry: dict[str, Any] = {
            "Key": _key(group, setting_id), "GroupId": group, "SettingId": setting_id,
            "Name": label, "Category": category, "Description": description,
            "Core": name in CORE_ITEMS[preset_id],
        }
        found = by_key.get(entry["Key"])
        if found is None:
            entry.update(Status="missing", Note="本机无此硬件项，自动跳过", Selected=False)
            items.append(entry)
            continue
        entry.update(
            LocalName=found.get("Name") or label, Unit=found.get("Unit", ""),
            Min=found.get("Min"), Max=found.get("Max"), Increment=found.get("Increment"),
            Choices=found.get("Choices") or [],
        )
        reason = settings.read_only_reason(found, found.get("AcValue")) or \
            settings.read_only_reason(found, found.get("DcValue"))
        if name in ("proc_min", "proc_max") and not all(
                _key(*SETTINGS[limit][:2]) in by_key for limit in ("proc_min", "proc_max")):
            reason = "无法同时核对处理器上下限"
        if reason:
            entry.update(Status="readonly", Note="本机元数据无法安全写入：" + reason, Selected=False)
            items.append(entry)
            continue
        entry["Ac"] = _side(found, found["AcValue"], ac)
        entry["Dc"] = _side(found, found["DcValue"], dc)
        notes = [side["Note"] for side in (entry["Ac"], entry["Dc"])
                 if side["Note"] and side["Note"] != "保持基底"]
        unsupported = any(side.get("Unsupported") for side in (entry["Ac"], entry["Dc"]))
        aligned = any(side["Note"].startswith("已按") for side in (entry["Ac"], entry["Dc"]))
        entry["Status"] = "partial" if unsupported else ("aligned" if aligned else "ok")
        entry["Note"] = "；".join(dict.fromkeys(notes))
        entry["Selected"] = entry["Ac"]["Changed"] or entry["Dc"]["Changed"]
        if not entry["Selected"] and entry["Status"] == "ok":
            entry["Note"] = "基底计划已是目标值"
        items.append(entry)
    inherited = []
    for name in PRINCIPAL:
        group, identifier, label, *_ = SETTINGS[name]
        found = by_key.get(_key(group, identifier)) or {}
        inherited.append({"Name": label, "Key": _key(group, identifier),
                          "Ac": found.get("AcValue"), "Dc": found.get("DcValue"),
                          "Choices": found.get("Choices", []), "Unit": found.get("Unit", "")})
    unavailable = ""
    if preset_id == "battery" and hardware.battery_present() is False:
        unavailable = "本机未检测到电池，离电参数无法生效。"
    # Bind hidden and inherited settings too. Sorting makes enumeration order irrelevant.
    token = hashlib.sha256(json.dumps(
        [preset_id, version, preset["Items"], base["id"], base["name"], by_key, unavailable],
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "PresetId": preset_id, "Name": preset["Name"], "Scene": preset["Scene"],
        "Summary": preset["Summary"], "BaseId": base["id"], "BaseName": base["name"],
        "Items": items, "Principal": inherited, "Version": version, "Token": token,
        "Unavailable": unavailable,
        "Limited": any(item["Core"] and item["Status"] in ("missing", "readonly", "partial")
                       for item in items),
    }


def _requested(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("预设参数列表无效。")
    result, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {"GroupId", "SettingId", "Ac", "Dc", "Name"}:
            raise ValueError("预设参数格式无效。")
        group = resolve_guid(item.get("GroupId"))
        setting_id = resolve_guid(item.get("SettingId"))
        key = _key(group, setting_id)
        if key in seen:
            raise ValueError("预设参数重复。")
        seen.add(key)
        sides = {}
        for side in ("Ac", "Dc"):
            raw = item.get(side)
            if raw is None:
                continue
            number = parse_input_number(raw)
            if number is None:
                raise ValueError("预设目标值必须是非负整数。")
            sides[side] = number
        if sides:
            result.append({"GroupId": group, "SettingId": setting_id, "Key": key,
                           "Name": str(item.get("Name") or key)[:120], "Sides": sides})
    return result


def create(base_id: str, name: str, items: Any, activate: bool = False, *,
           expected_active=None, preset_id=None, version=CLASSIC, token=None) -> dict[str, Any]:
    """Clone ``base_id`` into a new plan and batch-write the selected items.

    Runs in one write session (at most one UAC prompt).  Partial failures are
    reported item by item together with the new GUID; nothing is rolled back
    or deleted automatically.
    """
    validate_plan_name(name)
    if not isinstance(activate, bool):
        raise ValueError("参数 activate 必须是布尔值。")
    wanted = _requested(items)
    base = plans.get_managed_plan(base_id)
    data = settings.snapshot(base["id"], True)
    if data["SettingsError"]:
        raise ValueError(data["SettingsError"])
    if preset_id is not None:
        fresh = _preview(preset_id, version, base, data)
        if fresh["Unavailable"]:
            raise ValueError(fresh["Unavailable"])
        if not token or token != fresh["Token"]:
            raise ValueError("基底参数或配方已变化，请重新预览。")
        supported = {row["Key"]: row for row in fresh["Items"] if "Ac" in row}
        for item in wanted:
            row = supported.get(item["Key"])
            if not row or any(row[s].get("Unsupported") or row[s]["Note"] == "保持基底"
                              for s in item["Sides"]):
                raise ValueError("微调项超出当前预设可用范围，请重新预览。")
    by_key = {_key(s["GroupId"], s["SettingId"]): s for s in data["Settings"]}
    skipped = []
    for item in wanted:
        found = by_key.get(item["Key"])
        if found is None:
            raise ValueError(f"本机没有设置“{item['Name']}”，请重新预览。")
        for side, value in item["Sides"].items():
            reason = settings.read_only_reason(found, value)
            if reason:
                raise ValueError(f"“{item['Name']}”的{'接通电源' if side == 'Ac' else '使用电池'}值无效：{reason}")
        item["Base"] = {"Ac": found["AcValue"], "Dc": found["DcValue"]}
        for side in list(item["Sides"]):
            if item["Sides"][side] == item["Base"][side]:
                del item["Sides"][side]
        if not item["Sides"]:
            skipped.append(item["Name"])
    # Keep both sides of every requested setting for the final batch check,
    # including unchanged values that will be inherited from the base plan.
    expected = {item["Key"]: dict(item["Base"]) for item in wanted}
    recovery_settings = [{"GroupId": item["GroupId"], "SettingId": item["SettingId"]}
                         for item in wanted]
    requested = wanted
    wanted = [item for item in wanted if item["Sides"]]

    if not wanted:
        raise ValueError("没有有效变更，可直接使用已有计划。")
    custom = True
    if preset_id is not None:
        defaults = {(row["Key"], side): row[side]["Target"] for row in fresh["Items"]
                    if row["Selected"] for side in ("Ac", "Dc") if row[side]["Changed"]}
        custom = defaults != {(item["Key"], side): target for item in wanted
                              for side, target in item["Sides"].items()}
    index = {(row["GroupId"], row["SettingId"]): row for row in data["Settings"]}
    proposed = {(item["GroupId"], item["SettingId"]):
                {s.lower(): v for s, v in {**item["Base"], **item["Sides"]}.items()}
                for item in wanted}
    batch_protocol.check_limits(index, proposed)
    # Widen processor limits before narrowing them, even after manual tuning.
    order = batch_protocol.ordered_steps({"items": [
        {"groupId": item["GroupId"], "settingId": item["SettingId"],
         "expected": {s.lower(): v for s, v in item["Base"].items()},
         "target": {s.lower(): v for s, v in item["Sides"].items()}} for item in wanted]})
    new_id = str(uuid.uuid4())
    if new_id in {plan["id"] for plan in power_plans.list_plans()}:
        raise RuntimeError("新 GUID 意外冲突，请重试。")
    applied, failed = [], []
    activated = False
    created = False
    stage = "duplicate"
    stage_names = {"duplicate": "复制基底", "rename": "重命名", "write": "参数写入",
                   "verify": "最终核对", "activate": "启用"}
    # Do not silently replace an external plan switch made while creating the
    # preset. The helper independently checks this expected GUID at activation.
    previous_active = power_plans.get_active_plan_id() if activate or expected_active else None
    if expected_active is not None and previous_active != expected_active:
        raise ValueError("当前启用的计划已改变。请刷新后重新预览。")

    def result(error="", unconfirmed=False):
        return _result(new_id, name, applied, failed, skipped, activated,
                       error, unconfirmed, stage, recovery_settings)

    try:
        with privileged.open_session(
                "preset", plan_id=base["id"], new_id=new_id, name=name) as session:
            session.duplicate(base["id"], new_id)
            created = True
            copied = plans._confirm_plan(new_id)
            stage = "rename"
            session.rename(new_id, name, copied["name"])
            plans._confirm_plan(new_id, name)
            stage = "write"
            for number, lower_side in order:
                item = wanted[number]
                current = expected[item["Key"]]
                side = lower_side.capitalize()
                value = item["Sides"][side]
                try:
                    session.set_plan_value(
                        new_id, item["GroupId"], item["SettingId"], side, value,
                        current["Ac"], current["Dc"])
                    current[side] = value
                    applied.append({"Key": item["Key"], "Name": item["Name"],
                                    "Side": side, "Value": value})
                except elevation.ElevationError as error:
                    failed.append({"Name": item["Name"], "Side": side,
                                   "Stage": "write", "Error": str(error)})
                    if error.unconfirmed or error.code in ("cancelled", "start_failed", "connect_timeout"):
                        raise

            # Finish the whole-batch read-back while the same write session is
            # still open, before activation. Checking both sides also catches
            # external changes to an inherited side or an earlier batch item.
            stage = "verify"
            check = settings.snapshot(new_id, True)
            if (check.get("PlanId") != new_id or check.get("SettingsError")
                    or not check.get("Settings")):
                raise elevation.ElevationUnconfirmed(
                    check.get("SettingsError") or "新计划的完整设置仍无法可靠读回。")
            written = {_key(s["GroupId"], s["SettingId"]): s for s in check["Settings"]}
            mismatched = False
            for item in requested:
                actual_setting = written.get(item["Key"])
                for side, value in expected[item["Key"]].items():
                    actual = (actual_setting or {}).get(side + "Value")
                    reason = settings.read_only_reason(actual_setting, actual)
                    if reason or actual != value:
                        mismatched = True
                        failed.append({"Name": item["Name"], "Side": side,
                                       "Stage": "verify",
                                       "Error": reason or f"读回值 {actual} 与预期 {value} 不一致"})
            if preset_id is not None:
                # A change during UAC/duplication must not silently become part
                # of the copy, including on a side the recipe never touched.
                inherited_changed = set(written) != set(by_key) or any(
                    written[key].get(side + "Value") != (
                        expected[key][side] if key in expected else row.get(side + "Value"))
                    for key, row in by_key.items() for side in ("Ac", "Dc"))
                if inherited_changed:
                    raise elevation.ElevationUnconfirmed("副本的继承值已变化，未启用。请核对新计划。")
            if mismatched:
                raise elevation.ElevationUnconfirmed("最终读回不一致，未启用新计划。请刷新核对。")
            if activate and not failed:
                stage = "activate"
                session.set_active(new_id, previous_active)
                activated = True
    except elevation.ElevationError as error:
        if not created and not error.unconfirmed:
            raise error.with_context("预设计划创建失败。") from error
        return result(f"{stage_names[stage]}阶段未完整完成：{error}", bool(error.unconfirmed))
    except Exception as error:
        if not created:
            raise
        return result(f"{stage_names[stage]}阶段未完整完成：{error}", True)
    stage = "write" if failed else "complete"
    return {**result(), "Custom": custom}


def _result(new_id, name, applied, failed, skipped, activated, error, unconfirmed,
            stage, recovery_settings):
    return {
        "PlanId": new_id, "Name": name, "Applied": applied, "Failed": failed,
        "Skipped": skipped, "Activated": activated, "Error": error,
        "Unconfirmed": unconfirmed, "Complete": not failed and not error,
        "Stage": stage, "RecoverySettings": recovery_settings,
    }


__all__ = ["PRESETS", "SETTINGS", "list_presets", "default_base", "preview",
           "create", "align_value"]
