"""Pure foreground and supply predicates for read-only rule simulation."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleCondition:
    app_match: str
    power: str


@dataclass(frozen=True)
class ConditionSnapshot:
    foreground: str = "unknown"
    foreground_name: str | None = None
    source: str | None = None
    battery_present: bool | None = None


def observe_supply(snapshot):
    """Use only the bounded result of the caller's Windows supply read."""
    if type(snapshot) is not dict:
        return ConditionSnapshot()
    battery = snapshot.get("battery_present")
    if type(battery) is not bool:
        battery = None
    source = snapshot.get("source")
    if source != "ac" and not (source == "battery" and battery is True):
        source = None
    return ConditionSnapshot(source=source, battery_present=battery)


def power_condition(required, evidence):
    if required == "any":
        return "not_required"
    if evidence.source == required:
        return "met"
    if evidence.source is not None or (required == "battery" and evidence.battery_present is False):
        return "not_met"
    return "unverified"


def evaluate_condition(rule, observed, condition, evidence, match):
    """Use the same process matcher, then combine independent predicates.

    A known false condition defeats uncertainty in the other half of the
    conjunction. A missing focus must not be confused with a known other
    application. No Windows reads or assumptions about execution occur here.
    """
    evidence = evidence if evidence is not None else ConditionSnapshot()
    app, names = match(rule, observed)
    app_may_run = app not in ("not_running", "disabled")
    if condition.app_match == "foreground" and app != "disabled":
        if evidence.foreground == "other":
            app, names = "not_running", []
        elif evidence.foreground == "app":
            focus = evidence.foreground_name
            if not any(pattern.name == focus for pattern in rule.matches):
                app, names = "not_running", []
            elif observed is None or focus not in observed:
                app, names = "unverified", []
            else:
                app, names = match(rule, {focus: observed[focus]})
        elif app != "not_running":
            app, names = "unverified", []
    power = power_condition(condition.power, evidence)
    if app == "disabled":
        combined = "disabled"
    elif app == "not_running" or power == "not_met":
        combined = "not_running"
    elif app == "unverified" or power == "unverified":
        combined = "unverified"
    else:
        combined = "matched"
    public_app = "not_matched" if app == "not_running" else app
    public_combined = "not_matched" if combined == "not_running" else combined
    explanation = {"rule_id": rule.id, "app_match": condition.app_match, "power": condition.power,
                   "app_state": public_app, "power_state": power, "state": public_combined}
    return combined, names if combined == "matched" else [], explanation, app_may_run
