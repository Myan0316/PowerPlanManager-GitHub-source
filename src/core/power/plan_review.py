"""A read-only review of verified settings, not a tuning or measurement engine."""

from collections.abc import Mapping

from core.power.read_power_settings import uint32


_MIN_CPU = "893dee8e-2bef-41e0-89c6-b55d0929964c"
_MAX_CPU = "bc5038f7-23e0-4960-96da-33abaf5935ec"
_DISPLAY = "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"
_SLEEP = "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"


def review_snapshot(snapshot):
    """Never infer plan effects from unsupported, unavailable or ambiguous values."""
    result = {"status": snapshot["status"], "reason": snapshot["reason"], "plan_id": snapshot["plan_id"],
              "observed_at_ms": snapshot["observed_at_ms"], "conflicts": [], "tradeoffs": [], "limitations": [
                  "仅检查当前快照中可核对的参数；不代表已验证整个计划。",
                  "没有温度、噪声、耗电或编译性能的实测证据，不判断实际调节效果。",
              ]}
    if snapshot["status"] not in ("available", "partial"):
        return result

    rows = {row["setting_id"]: row for row in snapshot["settings"] if isinstance(row, Mapping)
            and row.get("value_status") == "available"}

    def values(left, right, side, unit):
        pair = rows.get(left, {}), rows.get(right, {})
        items = tuple(row.get(side + "_value") for row in pair)
        if all(row.get("unit") == unit for row in pair) and all(uint32(value) for value in items):
            return items
        return None

    for side, label in (("ac", "接通电源"), ("dc", "使用电池")):
        limits = values(_MIN_CPU, _MAX_CPU, side, "%")
        if limits is None:
            result["limitations"].append(f"{label}：缺少可核对的处理器上下限，未判断有无冲突。")
        elif limits[0] > limits[1]:
            result["conflicts"].append({"code": "processor_min_above_max", "side": side,
                                        "message": f"{label}：处理器最低值高于最高值。",
                                        "values": {"minimum": limits[0], "maximum": limits[1], "unit": "%"}})
        timeout = values(_DISPLAY, _SLEEP, side, "s")
        if timeout is None:
            result["limitations"].append(f"{label}：空闲计时器信息不完整。")
        elif 0 < timeout[1] < timeout[0]:
            result["tradeoffs"].append({"code": "sleep_timer_shorter_than_display", "side": side,
                                        "message": f"{label}：空闲睡眠计时短于熄屏计时；实际效果还受系统策略约束。",
                                        "values": {"display": timeout[0], "sleep": timeout[1], "unit": "s"}})
    return result
