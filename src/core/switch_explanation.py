"""Explain a recorded desktop state without scanning, writing or inferring actors."""

from collections.abc import Mapping
import math

from core.validation import resolve_guid


def explain(status, *, unknown, config_issue=False):
    """Use only the controller's published facts, never an unsaved rule draft."""
    def result(state, basis, restore, *, matched=None, seconds=None):
        return {"state": state, "basis": basis, "restore": restore,
                "matched_count": matched, "remaining_seconds": seconds}

    if not isinstance(status, Mapping):
        return result("unavailable", "desktop_session_not_observed", "unknown")
    if unknown is not False or config_issue or status.get("issue"):
        return result("unavailable", "state_not_verified", "unknown")
    if status.get("paused") is True:
        return result("paused", "monitoring_paused", "not_automatic")
    if status.get("enabled") is False:
        return result("disabled", "rule_disabled", "not_automatic")
    if status.get("enabled") is not True:
        return result("unavailable", "state_not_verified", "unknown")
    if status.get("engaged") is False:
        return result("waiting", "no_observed_round", "not_scheduled")
    if status.get("engaged") is not True:
        return result("unavailable", "state_not_verified", "unknown")
    if status.get("overridden") is True:
        basis = "restored_early" if status.get("skipped") is True else "round_released"
        return result("yielded", basis, "keep_current")

    if status.get("cooling") is True:
        remaining = status.get("cooldownRemaining")
        seconds = (math.ceil(remaining) if (type(remaining) in (int, float)
                   and 0 <= remaining <= 120) else None)
        return result("cooling", "all_matches_exited", "recheck_after_cooldown", matched=0, seconds=seconds)
    count = status.get("count")
    if type(count) is int and count > 0 and type(status.get("switched")) is bool:
        basis = "app_switched_to_target" if status["switched"] is True else "target_already_active"
        return result("matched", basis, "after_all_matches_exit", matched=count)
    return result("unavailable", "state_not_verified", "unknown")


_EVENTS = {
    "engaged": "开始本轮规则", "matched": "命中应用数量变化",
    "cooldown": "进入恢复等待", "restored": "结束恢复检查",
    "released": "结束本轮规则", "override": "本轮让位",
    "paused": "暂停监测", "unavailable": "读取不可用", "available": "读取恢复",
}
_EVIDENCE = {
    "confirmed_application_switch": "本应用已核对切换", "already_at_target": "未切换，计划已符合目标",
    "confirmed_application_action": "本应用内操作已确认", "external_origin_unconfirmed": "观察到计划不符，来源未确认",
    "result_unconfirmed": "结果未确认", "observation_only": "状态记录，不代表发生切换",
}


def timeline_preview(history, *, version):
    """Last 20 observations; no system names, IDs, paths or free-form messages."""
    plans = {}

    def alias(value):
        try:
            identifier = resolve_guid(value)
        except ValueError:
            return None
        if identifier not in plans:
            plans[identifier] = "计划 " + str(len(plans) + 1)
        return plans[identifier]

    rows = []
    for entry in history[-20:]:
        if not isinstance(entry, Mapping):
            continue
        kind = entry.get("type")
        timestamp = entry.get("observed_at_ms")
        if type(kind) is not str or kind not in _EVENTS or type(timestamp) is not int or timestamp < 0:
            continue
        unconfirmed = entry.get("unconfirmed") is True
        before = alias(entry.get("previous")) if not unconfirmed else None
        expected = alias(entry.get("expected")) if not unconfirmed else None
        observed = alias(entry.get("plan")) if not unconfirmed else None
        if unconfirmed:
            evidence = "result_unconfirmed"
        elif entry.get("origin") == "unconfirmed_external" and expected and observed and expected != observed:
            evidence = "external_origin_unconfirmed"
        elif kind == "override" and entry.get("origin") == "application_action" and observed:
            evidence = "confirmed_application_action"
        elif kind in ("engaged", "restored") and observed and entry.get("switched") is True:
            evidence = "confirmed_application_switch"
        elif kind in ("engaged", "restored") and observed and entry.get("switched") is False:
            evidence = "already_at_target"
        else:
            evidence = "observation_only"
        rows.append({"observed_at_ms": timestamp, "event": _EVENTS[kind], "evidence": _EVIDENCE[evidence],
                     "previous_plan": before, "expected_plan": expected, "observed_plan": observed})
    return {"app_version": version, "scope": "仅本次运行中观察到的最近 20 条；时间相邻不代表因果。", "events": rows}
