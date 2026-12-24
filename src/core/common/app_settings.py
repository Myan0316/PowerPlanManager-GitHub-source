"""Application behaviour settings (close action, process auto-switch).

Persisted to %LOCALAPPDATA%\\PowerPlanManager\\settings.json with the same
atomic temp-file + os.replace and previous-version ``.bak`` pattern as
:mod:`core.common.appearance`.  Reading never raises; saving validates strictly.
"""

import copy
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from core.common.paths import data_directory
from core.common.validation import resolve_guid

MAX_BYTES = 64 * 1024
MAX_PROCESSES = 64
CLOSE_ACTIONS = ("exit", "tray")
RESTORE_MODES = ("previous", "plan")
SUPPLY_MODES = ("any", "ac", "battery")
_SUPPLY_ENABLED = "SupplyAutomaticEnabled"
COOLDOWN_RANGE = (3, 120)
INTERVAL_RANGE = (3, 5)

PROCESS_PATTERN = re.compile(r"^[\w .()\-\[\]+&]{1,100}\.exe$", re.I)
PROCESS_ERROR = (
    "进程名无效：请填写可执行文件名（如 cs2.exe），仅允许字母、数字、空格及 "
    "_ . ( ) - [ ] + & 字符，以 .exe 结尾，且不能包含路径。"
)

DEFAULT_AUTOSWITCH = {
    "Enabled": False,
    "Processes": [],
    "TargetPlan": None,
    "Restore": "previous",
    "RestorePlan": None,
    "CooldownSeconds": 8,
    "IntervalSeconds": 4,
}
DEFAULT = {"CloseAction": "exit", "StartInTray": False, "ProAuthorization": "onSave",
           "ExternalReadOnly": False, "AutoSwitch": DEFAULT_AUTOSWITCH}


def defaults():
    return copy.deepcopy(DEFAULT)


def settings_file():
    return data_directory() / "settings.json"


def validate_process_name(text):
    """Return the lowercased exe name or raise ValueError (Chinese message)."""
    if not isinstance(text, str):
        raise ValueError(PROCESS_ERROR)
    value = text.strip()
    if (
        not value
        or "/" in value or "\\" in value or ":" in value
        or not PROCESS_PATTERN.fullmatch(value)
    ):
        raise ValueError(PROCESS_ERROR)
    return value.lower()


def _int_in_range(value, bounds, label):
    low, high = bounds
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{label}须为 {low} 至 {high} 之间的整数。")
    return value


def _optional_guid(value, label):
    if value is None or value == "":
        return None
    try:
        return resolve_guid(value)
    except ValueError:
        raise ValueError(f"{label}无效，请重新选择电源计划。") from None


def _processes(value):
    if not isinstance(value, (list, tuple)):
        raise ValueError("触发进程名单格式无效。")
    result, seen = [], set()
    for item in value:
        name = validate_process_name(item)
        if name not in seen:
            seen.add(name)
            result.append(name)
    if len(result) > MAX_PROCESSES:
        raise ValueError(f"触发进程最多 {MAX_PROCESSES} 个。")
    return result


def validate_autoswitch(value):
    """Strictly validate an AutoSwitch dict; missing keys take defaults."""
    if not isinstance(value, dict):
        raise ValueError("自动切换设置格式无效。")
    merged = dict(DEFAULT_AUTOSWITCH)
    merged.update(value)
    enabled = merged["Enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("自动切换总开关的值无效。")
    processes = _processes(merged["Processes"])
    target = _optional_guid(merged["TargetPlan"], "目标计划")
    restore = merged["Restore"]
    if restore not in RESTORE_MODES:
        raise ValueError("恢复策略无效。")
    restore_plan = _optional_guid(merged["RestorePlan"], "恢复计划")
    cooldown = _int_in_range(merged["CooldownSeconds"], COOLDOWN_RANGE, "退场冷却时间（秒）")
    interval = _int_in_range(merged["IntervalSeconds"], INTERVAL_RANGE, "扫描间隔（秒）")
    supply = merged.get("Supply", "any")
    if supply not in SUPPLY_MODES:
        raise ValueError("供电条件无效。")
    if enabled:
        if target is None:
            raise ValueError("启用自动切换前请先选择目标计划。")
        if not processes:
            raise ValueError("启用自动切换前请至少添加一个触发进程。")
        if restore == "plan" and restore_plan is None:
            raise ValueError("恢复策略为“切换至指定计划”时请选择恢复计划。")
    return {
        "Enabled": enabled,
        "Processes": processes,
        "TargetPlan": target,
        "Restore": restore,
        "RestorePlan": restore_plan,
        "CooldownSeconds": cooldown,
        "IntervalSeconds": interval,
        **({"Supply": supply} if supply != "any" else {}),
    }


def validate_settings(value):
    if not isinstance(value, dict):
        raise ValueError("软件设置格式无效。")
    close_action = value.get("CloseAction", DEFAULT["CloseAction"])
    if close_action not in CLOSE_ACTIONS:
        raise ValueError("关闭窗口行为选项无效。")
    auto = value.get("AutoSwitch", DEFAULT_AUTOSWITCH)
    tray = value.get("StartInTray", False)
    if type(tray) is not bool:
        raise ValueError("登录后收入托盘的值无效。")
    authorization = value.get("ProAuthorization", "onSave")
    if authorization not in ("onEntry", "onSave"):
        raise ValueError("参数授权方式无效。")
    external_read = value.get("ExternalReadOnly", False)
    if type(external_read) is not bool:
        raise ValueError("外部只读查询开关的值无效。")
    return {"CloseAction": close_action, "StartInTray": tray, "ProAuthorization": authorization,
            "ExternalReadOnly": external_read, "AutoSwitch": validate_autoswitch(auto)}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("设置文件含重复字段。")
    return data


def read_settings(path=None, *, strict=False):
    """Never activate a partially recovered rule or silently rewrite bad data."""
    try:
        target = Path(path) if path is not None else settings_file()
        with target.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("设置文件超过 64 KiB。")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        auto = data.get("AutoSwitch") if isinstance(data, dict) else None
        if isinstance(auto, dict) and _SUPPLY_ENABLED in auto:
            if (auto.pop(_SUPPLY_ENABLED) is not True or auto.get("Enabled") is not False
                    or auto.get("Supply") not in ("ac", "battery")):
                raise ValueError("供电条件的启用记录无效。")
            auto["Enabled"] = True
        elif (isinstance(auto, dict) and auto.get("Enabled") is True
              and auto.get("Supply") in ("ac", "battery")):
            raise ValueError("供电条件的兼容启用记录缺失。")
        return validate_settings(data)
    except FileNotFoundError:
        return defaults()
    except (OSError, ValueError, RuntimeError) as error:
        if strict:
            raise ValueError("设置文件无法核对，已以默认设置打开，原文件已保留。") from error
        return defaults()


def save_settings(value, path=None):
    """Validate and atomically persist settings; returns the normalised dict."""
    normalised = validate_settings(value)
    target = Path(path) if path is not None else settings_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    backup_pending = pending.with_suffix(".bak.tmp")
    try:
        persisted = normalised
        auto = normalised["AutoSwitch"]
        if auto["Enabled"] and "Supply" in auto:
            # Older versions ignore Supply. They must see this saved rule
            # disabled rather than silently turning it into an unrestricted rule.
            persisted = {**normalised, "AutoSwitch": {**auto, "Enabled": False, _SUPPLY_ENABLED: True}}
        pending.write_text(json.dumps(persisted, ensure_ascii=False, indent=2),
                           encoding="utf-8")
        if target.exists():
            # Complete the previous-version backup before replacing settings.
            shutil.copyfile(target, backup_pending)
            os.replace(backup_pending, target.with_name(target.name + ".bak"))
        os.replace(pending, target)
    finally:
        for temporary in (pending, backup_pending):
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return normalised


__all__ = [
    "DEFAULT", "DEFAULT_AUTOSWITCH", "MAX_PROCESSES", "defaults", "settings_file",
    "read_settings", "save_settings", "validate_settings", "validate_autoswitch",
    "validate_process_name",
]
