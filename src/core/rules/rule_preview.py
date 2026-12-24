"""Pure, deterministic automatic-rule preview. Never reads or changes Windows."""

from dataclasses import dataclass, field
import ntpath
import re

from core.common.app_settings import validate_autoswitch, validate_process_name
from core.rules.rule_conditions import RuleCondition, evaluate_condition
from core.common.validation import resolve_guid


def _path(text):
    if (type(text) is not str or len(text) > 520
            or not re.fullmatch(r"[a-zA-Z]:\\[^<>:\"/|?*\x00-\x1f]+", text)):
        raise ValueError("路径匹配需要本机 EXE 的完整路径。")
    if not all(part and not part.endswith((" ", ".")) for part in text[3:].split("\\")):
        raise ValueError("路径含不确定的目录，请选择完整文件路径。")
    value = ntpath.normcase(text)
    return value, validate_process_name(ntpath.basename(value))


@dataclass(frozen=True)
class Match:
    name: str
    path: str | None = None
    binding: tuple[str, str] | None = field(default=None, repr=False)

    @classmethod
    def exact(cls, text):
        path, name = _path(text)
        return cls(name, path)

    @classmethod
    def bound(cls, text, spelling, fingerprint):
        path, name = _path(text)
        if (_path(spelling) != (path, name) or type(fingerprint) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)):
            raise ValueError("完整路径的绑定身份无效。")
        return cls(name, path, (spelling, fingerprint))

    @classmethod
    def filename(cls, text):
        return cls(validate_process_name(text))


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    enabled: bool
    order: int
    matches: tuple
    target: str | None
    restore: str
    restore_plan: str | None
    cooldown: int
    # Missing means the historical running/any behavior.
    condition: RuleCondition | None = None


@dataclass(frozen=True)
class Round:
    """A live or simulated round keeps the first winner's restoration policy."""
    started_by: str
    restore_target: str
    cooldown: int
    overridden: bool = False


def single_rule(draft):
    """Adapt the current editor without changing the existing config format."""
    config = validate_autoswitch(draft)
    return Rule("current_rule", "当前草稿", config["Enabled"], 1,
                tuple(Match.filename(item) for item in config["Processes"]),
                config["TargetPlan"], config["Restore"], config["RestorePlan"], config["CooldownSeconds"])


def _inventory(plans):
    found = {}
    if not isinstance(plans, (tuple, list)):
        return found, None
    for row in plans:
        try:
            identifier = resolve_guid(row["id"])
            name, active = row["name"], row["active"]
            if type(name) is not str or type(active) is not bool or identifier in found:
                return {}, None
            found[identifier] = name, active
        except (TypeError, KeyError, ValueError):
            return {}, None
    candidates = [identifier for identifier, (_, active) in found.items() if active]
    return found, candidates[0] if len(candidates) == 1 else None


def _observations(processes):
    if processes is None:
        return None
    rows = {}
    for row in processes:
        try:
            name = validate_process_name(row["name"])
        except (TypeError, KeyError, ValueError):
            # Windows may report special virtual process names. An explicit
            # bad entry is never proof of a matching ordinary EXE.
            continue
        path = row.get("path")
        try:
            path, matched_name = _path(path)
            if matched_name != name:
                path = None
        except ValueError:
            path = None
        rows.setdefault(name, []).append(path)
    return rows


def _match(rule, rows):
    if not rule.enabled:
        return "disabled", []
    if rows is None:
        return "unverified", []
    matched = []
    uncertain = False
    for pattern in rule.matches:
        options = rows.get(pattern.name, [])
        if options and (pattern.path is None or pattern.path in options):
            if pattern.name not in matched:
                matched.append(pattern.name)
        elif options and None in options:
            uncertain = True
    return ("matched" if matched else "unverified" if uncertain else "not_running"), matched


def preview_rules(rules, plans, processes, *, running_round=None, conditions=None, condition_snapshot=None):
    """Project a decision from one snapshot. Never promotes a lower rule on uncertainty."""
    rules = tuple(rules)
    if (len({rule.id for rule in rules}) != len(rules)
            or len({rule.order for rule in rules}) != len(rules)):
        raise ValueError("规则标识与优先顺序必须唯一。")
    inventory, active = _inventory(plans)
    observed = _observations(processes)
    states = []
    related_apps_may_run = False
    top = None
    matches = []
    for rule in sorted(rules, key=lambda item: item.order):
        condition = conditions.get(rule.id) if conditions else None
        if condition is None:
            state, names = _match(rule, observed)
            evidence = {}
            app_may_run = state not in ("not_running", "disabled")
        else:
            state, names, finding, app_may_run = evaluate_condition(
                rule, observed, condition, condition_snapshot, _match)
            evidence = {"condition": finding}
        related_apps_may_run = related_apps_may_run or app_may_run
        states.append({"id": rule.id, "name": rule.name, "order": rule.order, "state": state,
                       "matched_names": names, **evidence})
        if state in ("matched", "unverified") and top is None:
            top = state, rule
        if state == "matched":
            matches.append(rule.id)
    result = {"status": "idle", "reason": "no_match", "active": active, "winner": None, "target": None,
              "waiting": matches, "restore_target": None, "restore_basis": None, "cooldown_seconds": None,
              "states": states, "read_only": True}
    if conditions:
        result["related_apps_may_run"] = related_apps_may_run
    if active is None:
        return {**result, "status": "blocked", "reason": "inventory_unverified"}
    if running_round and running_round.overridden:
        return {**result, "status": "held", "reason": "manual_override"}
    if top and top[0] == "unverified":
        return {**result, "status": "blocked", "reason": "higher_priority_unverified", "uncertain": top[1].id}
    winner = top[1] if top else None
    if running_round:
        restore_target = running_round.restore_target
        cooldown = running_round.cooldown
        restore_basis = "first_winner"
    elif winner:
        restore_target = active if winner.restore == "previous" else winner.restore_plan
        cooldown = winner.cooldown
        restore_basis = "previous" if winner.restore == "previous" else "explicit"
    else:
        return result
    if restore_target not in inventory:
        return {**result, "status": "blocked", "reason": "restore_missing"}
    result.update(restore_target=restore_target, restore_basis=restore_basis, cooldown_seconds=cooldown)
    if winner is None:
        reason = "conditions_not_met" if conditions and related_apps_may_run else "all_apps_exited"
        return {**result, "status": "cooldown", "reason": reason}
    if winner.target not in inventory:
        return {**result, "status": "blocked", "reason": "target_missing", "winner": winner.id,
                "waiting": [identifier for identifier in matches if identifier != winner.id]}
    return {**result, "status": "keep" if winner.target == active else "switch",
            "reason": "highest_priority_match", "winner": winner.id, "target": winner.target,
            "waiting": [identifier for identifier in matches if identifier != winner.id]}
