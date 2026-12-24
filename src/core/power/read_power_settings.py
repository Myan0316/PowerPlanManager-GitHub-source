"""Allowlisted, read-only projection of Windows power setting metadata."""

from collections.abc import Mapping

from core.common.validation import UINT32_MAX


# GUIDs are the identity. Do not share OS-controlled names, units, raw command
# output or unmatched OEM rows with an external client.
CATALOG = {
    ("54533251-82be-4824-96c1-47b60b740d00", "893dee8e-2bef-41e0-89c6-b55d0929964c"):
        ("最小处理器状态", "处理器可请求的最低性能百分比。", "%", None),
    ("54533251-82be-4824-96c1-47b60b740d00", "bc5038f7-23e0-4960-96da-33abaf5935ec"):
        ("最大处理器状态", "处理器可请求的最高性能百分比。", "%", None),
    ("7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"):
        ("关闭显示器", "空闲多少秒后熄屏，0 表示不自动熄屏。", "s", None),
    ("238c9fa8-0aad-41ed-83f4-97be242c8f20", "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"):
        ("进入睡眠", "空闲多少秒后睡眠，0 只关闭此空闲计时。", "s", None),
    ("2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226"):
        ("USB 选择性暂停", "允许系统暂停空闲的 USB 设备。", None, {0: "禁用", 1: "启用"}),
}


def uint32(value):
    return type(value) is int and 0 <= value <= UINT32_MAX


def project(rows):
    known = {}
    omitted = 0
    for row in rows:
        if not isinstance(row, Mapping):
            return None
        key = (row.get("GroupId"), row.get("SettingId"))
        if any(type(part) is not str for part in key) or key not in CATALOG:
            omitted += 1
            continue
        if key in known:
            return None
        known[key] = row
    result = []
    for key, row in known.items():
        name, meaning, unit, trusted_choices = CATALOG[key]
        ac, dc = (row.get(name) for name in ("AcValue", "DcValue"))
        domain = None
        if not row.get("MetadataError") and uint32(ac) and uint32(dc):
            choices = row.get("Choices")
            if trusted_choices is not None and isinstance(choices, list):
                values = [choice.get("Value") if isinstance(choice, Mapping) else None for choice in choices]
                if (values and all(uint32(value) and value in trusted_choices for value in values)
                        and len(set(values)) == len(values) and ac in values and dc in values):
                    domain = {"kind": "enum", "choices": [{"value": value, "label": trusted_choices[value]}
                                                           for value in sorted(values)]}
            elif trusted_choices is None and choices == []:
                low, high, step = (row.get(field) for field in ("Min", "Max", "Increment"))
                if (all(uint32(value) for value in (low, high, step)) and step > 0
                        and (unit != "%" or high <= 100)
                        and all(low <= value <= high and (value - low) % step == 0 for value in (ac, dc))):
                    domain = {"kind": "range", "minimum": low, "maximum": high, "step": step}
        result.append({"group_id": key[0], "setting_id": key[1], "name": name, "meaning": meaning,
                       "unit": unit, "ac_value": ac if domain else None, "dc_value": dc if domain else None,
                       "allowed_values": domain, "value_status": "available" if domain else "unverified",
                       "writable": False, "reason": "read_only_interface" if domain else "unverified_metadata"})
    return sorted(result, key=lambda row: (row["group_id"], row["setting_id"])), omitted
