"""Shared pure foreground and supply predicates for preview and execution."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleCondition:
    app_match: str
    power: str


def parse_condition(value):
    """Validate the two supported predicates, without interpreting missing evidence."""
    if (type(value) is not dict or value.keys() != {"app_match", "power"}
            or type(value["app_match"]) is not str or value["app_match"] not in ("running", "foreground")
            or type(value["power"]) is not str or value["power"] not in ("any", "ac", "battery")):
        raise ValueError("请选择程序运行或前台匹配，以及有效供电条件。")
    return (None if value == {"app_match": "running", "power": "any"}
            else RuleCondition(value["app_match"], value["power"]))


def saved_conditions(rules):
    return {rule.id: rule.condition for rule in rules if rule.condition is not None}


@dataclass(frozen=True)
class ConditionSnapshot:
    foreground: str = "unknown"
    foreground_name: str | None = None
    source: str | None = None
    battery_present: bool | None = None
    foreground_path: str | None = None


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
                # One foreground process, never all same-name processes.
                # A synthetic/name-only foreground sample has no path proof.
                app, names = match(rule, {focus: [evidence.foreground_path]})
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
