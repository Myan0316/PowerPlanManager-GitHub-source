"""Explain a recorded desktop state without scanning, writing or inferring actors."""

from collections.abc import Mapping
import math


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
