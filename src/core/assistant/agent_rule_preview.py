"""External read-only preview from caller-supplied synthetic app observations."""

import json

from core.common.app_settings import COOLDOWN_RANGE
from core.common.validation import GUID_TEXT, resolve_guid
from core.rules.rule_book import RuleBook
from core.rules.rule_conditions import parse_condition
from core.rules.rule_preview import Match, Rule
from core.rules.rule_scenario import MAX_SECONDS, MAX_STEPS, preview_sequence


MAX_INPUT = 8192
MAX_APPS = 16
MAX_RULES = 8
_MAX_INVENTORY = 512


def _schema_object(required, optional=None):
    return {"type": "object", "properties": {**required, **(optional or {})},
            "required": list(required), "additionalProperties": False}


def _schema_integer(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def _schema_array(items, low, high, *, unique=False):
    return {"type": "array", "items": items, "minItems": low, "maxItems": high,
            **({"uniqueItems": True} if unique else {})}


_GUID = {"type": "string", "pattern": "^" + GUID_TEXT.replace("a-f", "a-fA-F") + "$",
         "not": {"const": "00000000-0000-0000-0000-000000000000"}}
_NULL = {"type": "null"}
_INDEX = _schema_integer(0, MAX_APPS - 1)
_CONDITION = _schema_object({"app_match": {"enum": ["running", "foreground"]},
                            "power": {"enum": ["any", "ac", "battery"]}})
_RULE = _schema_object(
    {"apps": _schema_array(_INDEX, 1, MAX_APPS, unique=True), "target_plan_id": _GUID,
     "restore": {"enum": ["previous", "plan"]}, "restore_plan_id": {"anyOf": [_GUID, _NULL]},
     "cooldown_seconds": _schema_integer(*COOLDOWN_RANGE)},
    {"condition": _CONDITION})
_RULE["allOf"] = [{"if": {"properties": {"restore": {"const": "plan"}}},
                  "then": {"properties": {"restore_plan_id": _GUID}},
                  "else": {"properties": {"restore_plan_id": _NULL}}}]
_STEP = _schema_object(
    {"at_seconds": _schema_integer(0, MAX_SECONDS), "running": _schema_array(_INDEX, 0, MAX_APPS, unique=True),
     "foreground": {"anyOf": [_INDEX, _NULL], "description": "Running app index, or null for a known other window."},
     "supply": {"enum": ["ac", "battery"]}})
APP_RULES_INPUT_SCHEMA = _schema_object(
    {"schema_version": {"type": "integer", "const": 1}, "initial_plan_id": _GUID,
     "apps": _schema_array({"type": "string", "minLength": 5, "maxLength": 104,
                            "description": "Executable basename ending in .exe; no path."},
                           1, MAX_APPS, unique=True),
     "rules": _schema_array(_RULE, 1, MAX_RULES), "steps": _schema_array(_STEP, 1, MAX_STEPS)})

_RULE_KEYS = frozenset(_RULE["required"])
_STEP_KEYS = frozenset(_STEP["required"])
_REQUEST_KEYS = frozenset(APP_RULES_INPUT_SCHEMA["required"])


def _invalid():
    return ValueError("Invalid hypothetical application rule preview.")


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise _invalid()
    return row


def _invalid_constant(_):
    raise _invalid()


def _in_range(value, low, high):
    return type(value) is int and low <= value <= high


def _references(value, count, *, nonempty=False):
    if (type(value) is not list or not int(nonempty) <= len(value) <= count
            or any(not _in_range(item, 0, count - 1) for item in value)
            or len(set(value)) != len(value)):
        raise _invalid()
    return value


def _app_list(values):
    if type(values) is not list or not 1 <= len(values) <= MAX_APPS:
        raise _invalid()
    matches = []
    for value in values:
        if type(value) is not str or not 5 <= len(value) <= 104 or value.strip() != value:
            raise _invalid()
        match = Match.filename(value)
        # The shared matcher accepts canonical names too. Reject a lowercase
        # expansion that cannot itself be represented as a supported basename.
        if Match.filename(match.name) != match or match in matches:
            raise _invalid()
        matches.append(match)
    return tuple(matches)


def _parse(raw):
    if type(raw) is not str or len(raw) > MAX_INPUT:
        raise _invalid()
    request = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    if (type(request) is not dict or request.keys() != _REQUEST_KEYS
            or not _in_range(request["schema_version"], 1, 1)):
        raise _invalid()
    initial = resolve_guid(request["initial_plan_id"])
    matches = _app_list(request["apps"])
    source_rules, source_steps = request["rules"], request["steps"]
    if (type(source_rules) is not list or not 1 <= len(source_rules) <= MAX_RULES
            or type(source_steps) is not list or not 1 <= len(source_steps) <= MAX_STEPS):
        raise _invalid()
    rules, all_refs, referenced_plans = [], set(), {initial}
    for index, row in enumerate(source_rules):
        if type(row) is not dict or row.keys() not in (_RULE_KEYS, _RULE_KEYS | {"condition"}):
            raise _invalid()
        refs = _references(row["apps"], len(matches), nonempty=True)
        all_refs.update(refs)
        target = resolve_guid(row["target_plan_id"])
        referenced_plans.add(target)
        restore = row["restore"]
        if type(restore) is not str or restore not in ("previous", "plan"):
            raise _invalid()
        if restore == "plan":
            restore_plan = resolve_guid(row["restore_plan_id"])
            referenced_plans.add(restore_plan)
        elif row["restore_plan_id"] is not None:
            raise _invalid()
        else:
            restore_plan = None
        cooldown = row["cooldown_seconds"]
        if not _in_range(cooldown, *COOLDOWN_RANGE):
            raise _invalid()
        condition = parse_condition(row["condition"]) if "condition" in row else None
        # Neither the synthetic ID nor the in-memory rule can enable a saved rule.
        rules.append(Rule(str(index), "Hypothetical rule", False, index + 1,
                          tuple(matches[ref] for ref in refs), target, restore, restore_plan, cooldown, condition))
    if all_refs != set(range(len(matches))):
        raise _invalid()
    steps, previous = [], -1
    for row in source_steps:
        if type(row) is not dict or row.keys() != _STEP_KEYS:
            raise _invalid()
        at = row["at_seconds"]
        if not _in_range(at, 0, MAX_SECONDS) or (not steps and at != 0) or at <= previous:
            raise _invalid()
        previous = at
        refs = _references(row["running"], len(matches))
        focus = row["foreground"]
        if focus is None:
            foreground = {"status": "other"}
        elif _in_range(focus, 0, len(matches) - 1) and focus in refs:
            foreground = {"status": "app", "name": matches[focus].name}
        else:
            raise _invalid()
        supply = row["supply"]
        if type(supply) is not str or supply not in ("ac", "battery"):
            raise _invalid()
        steps.append({"at_seconds": at, "running": [matches[ref].name for ref in refs], "foreground": foreground,
                      "power": {"source": supply, "battery_present": True if supply == "battery" else None}})
    return initial, RuleBook(4, tuple(rules)), referenced_plans, steps


def _plan_ids(rows):
    """Accept only a complete list (by caller contract) with one verified active row."""
    if type(rows) not in (list, tuple) or not 1 <= len(rows) <= _MAX_INVENTORY:
        return None
    identifiers = set()
    active = 0
    for row in rows:
        if type(row) is not dict or type(row.get("active")) is not bool:
            return None
        plan_id = resolve_guid(row.get("id"))
        if plan_id in identifiers:
            return None
        identifiers.add(plan_id)
        active += row["active"]
    return identifiers if active == 1 else None


def _step_result(row):
    values = {key: row[key] for key in (
        "at_seconds", "status", "reason", "explanation", "active_before", "active_after",
        "restore_target", "restore_basis", "cooldown_seconds")}
    for key in ("winner", "previous_winner", "restore_rule", "unverified_rule"):
        values[key] = None if row[key] is None else int(row[key])
    values["waiting"] = [int(item) for item in row["waiting"]]
    return values


def preview_app_rules(raw, read_inventory):
    """Simulate one caller-authored scenario; inventory is the only optional read.

    The injected zero-argument reader returns rows only for a complete inventory
    and returns None if unavailable. No input or result is a local save format,
    execution receipt, live observation, or authorization token.
    """
    try:
        initial, book, referenced, steps = _parse(raw)
    except (ValueError, RecursionError):
        raise _invalid() from None
    base = {"hypothetical": True, "read_only": True, "executed": False, "initial_plan_id": initial}
    try:
        observed = _plan_ids(read_inventory())
    except (OSError, RuntimeError, ValueError, TypeError):
        observed = None
    if observed is None:
        return {**base, "status": "blocked", "reason": "inventory_unverified", "steps": []}
    if not referenced <= observed:
        return {**base, "status": "blocked", "reason": "plan_not_found", "steps": []}
    # Supplying only requested plans (with synthetic labels and initial state)
    # prevents exposing the actual active plan, names, or unrelated GUIDs.
    plans = [{"id": guid, "name": "Hypothetical plan", "active": guid == initial} for guid in sorted(referenced)]
    simulated = preview_sequence(book, plans, steps)
    return {**base, "status": simulated["status"], "reason": simulated.get("reason"),
            "steps": [_step_result(row) for row in simulated["steps"]]}
