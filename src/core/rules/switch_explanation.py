"""Explain a recorded desktop state without scanning, writing or inferring actors."""

from collections.abc import Mapping
import json
import math
import secrets
import threading

from core.common.validation import resolve_guid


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
        basis = "waiting_for_supply" if status.get("supplyState") == "not_met" else "no_observed_round"
        return result("waiting", basis, "not_scheduled")
    if status.get("engaged") is not True:
        return result("unavailable", "state_not_verified", "unknown")
    if status.get("overridden") is True:
        basis = "restored_early" if status.get("skipped") is True else "round_released"
        return result("yielded", basis, "keep_current")

    if status.get("cooling") is True:
        remaining = status.get("cooldownRemaining")
        seconds = (math.ceil(remaining) if (type(remaining) in (int, float)
                   and 0 <= remaining <= 120) else None)
        basis = "supply_condition_not_met" if status.get("cooldownCause") == "supply" else "all_matches_exited"
        return result("cooling", basis, "recheck_after_cooldown", matched=0, seconds=seconds)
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


def possible_plan_conflict(history, *, now_ms):
    """Observe a recent alternating pattern, without assigning blame or changing plans."""
    if type(now_ms) is not int or now_ms < 0:
        return None
    sequence = []
    for entry in history[-20:]:
        if not isinstance(entry, Mapping):
            continue
        when = entry.get("observed_at_ms")
        if type(when) is not int or when > now_ms:
            sequence.clear()
            continue
        if now_ms - when > 60_000:
            continue
        if entry.get("unconfirmed") is True or entry.get("type") == "unavailable":
            sequence.clear()
            continue
        external = (entry.get("type") in ("override", "released")
                    and entry.get("origin") == "unconfirmed_external")
        own = entry.get("type") in ("engaged", "restored") and entry.get("switched") is True
        if not own and not external:
            continue
        try:
            old = resolve_guid(entry.get("expected") if external else entry.get("previous"))
            new = resolve_guid(entry.get("plan"))
        except ValueError:
            sequence.clear()
            continue
        if old == new:
            continue
        if sequence and (when < sequence[-1][0] or old != sequence[-1][2]):
            sequence.clear()
        sequence.append((when, old, new, external))
    if len(sequence) >= 3:
        first, second, third = sequence[-3:]
        pair = first[1:3]
        if second[1:3] == pair[::-1] and third[1:3] == pair and any(e[3] for e in (first, second, third)):
            return {"status": "possible_conflict", "observations": 3, "window_seconds": 60,
                    "source": "desktop_session_history", "origin_confirmed": False}
    return None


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


class TimelineReportPreview:
    """One local preview. A newer preview or clear invalidates a pending save."""

    def __init__(self):
        self._lock = threading.Lock()
        self._current = None

    def preview(self, collect, *, version):
        with self._lock:
            report = timeline_preview(collect(), version=version)
            if not report["events"]:
                self._current = None
                return {**report, "preview_id": None}
            preview_id = secrets.token_hex(16)
            payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            self._current = (preview_id, payload)
            return {**report, "preview_id": preview_id}

    def clear(self, purge):
        with self._lock:
            purge()
            self._current = None

    def save(self, preview_id, pick):
        with self._lock:
            preview = self._current
            if type(preview_id) is not str or preview is None or preview[0] != preview_id:
                raise ValueError("预览已更新或清空，请重新预览后再保存。")
        path = pick()
        if path is None:
            return False
        with self._lock:
            if self._current is not preview:
                raise ValueError("预览已更新或清空，没有保存文件。")
            try:
                with path.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(preview[1])
            except FileExistsError:
                raise ValueError("未覆盖现有文件。请另选一个文件名。") from None
            except OSError:
                raise ValueError("未能保存诊断记录，请另选本机文件夹。") from None
            self._current = None
        return True
