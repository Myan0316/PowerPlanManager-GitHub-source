"""Pure preflight for reviewing ordered drafts, not permission to enable them."""

from core.rules.rule_book import RuleBook, parse_book, to_object
from core.common.validation import resolve_guid


def _inventory(plans):
    if type(plans) not in (list, tuple):
        return None, None
    labels = {}
    active = []
    for row in plans:
        if (type(row) is not dict or type(row.get("name")) is not str
                or not row["name"].strip() or type(row.get("active")) is not bool):
            return None, None
        try:
            identifier = resolve_guid(row.get("id"))
        except ValueError:
            return None, None
        if identifier in labels:
            return None, None
        labels[identifier] = row["name"]
        if row["active"]:
            active.append(identifier)
    return (labels, active[0]) if len(active) == 1 else (None, None)


def review_activation(book, plans):
    """Return one JSON-ready review, with draft priorities and fields intact.

    Pass only a complete verified list from the caller, or None when the
    inventory couldn't be read (never a partial list safe only for display).
    The caller must separately check any pending writes or active round. This
    result grants no authorization, starts no rule and predicts no write.
    """
    result = {"status": "blocked", "reason": "invalid_book", "read_only": True,
              "active_plan_id": None, "active_plan_name": None, "version": None,
              "interval_seconds": None, "rules": []}
    if type(book) is not RuleBook:
        return result
    try:
        normalized = parse_book(to_object(book))
    except (AttributeError, TypeError, ValueError):
        return result
    if any(rule.enabled for rule in normalized.rules):
        return result
    canonical = to_object(normalized, public=True)
    result.update(version=canonical["version"], interval_seconds=normalized.interval_seconds)
    if not canonical["rules"]:
        return {**result, "reason": "empty_book"}

    inventory, active = _inventory(plans)
    reviewed = []
    bindings = {}
    conflicts = set()
    for rule in normalized.rules:
        for match in rule.matches:
            if match.path is not None:
                if match.path in bindings and bindings[match.path] != match.binding:
                    conflicts.add(match.path)
                bindings[match.path] = match.binding
    for row in canonical["rules"]:
        target = row["target"]
        restore = row["restore_plan"] if row["restore"] == "plan" else None
        findings = []
        if not row["matches"]:
            findings.append("missing_match")
        if any(match["kind"] == "path" and match.get("bound") is not True for match in row["matches"]):
            findings.append("path_matching_unavailable")
        exact = [m["value"] for m in row["matches"] if m["kind"] == "path"]
        names = {m["value"] for m in row["matches"] if m["kind"] == "name"}
        if (any(m.get("bound") is True for m in row["matches"]) and
                (conflicts.intersection(exact) or any(path.rsplit("\\", 1)[-1] in names for path in exact))):
            findings.append("path_match_conflict")
        if exact and len(bindings) > 16:
            findings.append("too_many_bound_paths")
        if target is None or (inventory is not None and target not in inventory):
            findings.append("missing_target")
        if row["restore"] == "plan" and (
                restore is None or (inventory is not None and restore not in inventory)):
            findings.append("missing_restore")
        reviewed.append({**row, "target_name": inventory.get(target) if inventory is not None else None,
                         "restore_name": inventory.get(restore) if inventory is not None else None,
                         "target_is_current": target == active if inventory is not None else None,
                         "findings": findings})
    reason = ("inventory_unverified" if inventory is None else
              "rule_blocked" if any(row["findings"] for row in reviewed) else None)
    return {**result, "status": "review_ready" if reason is None else "blocked", "reason": reason,
            "active_plan_id": active, "active_plan_name": inventory[active] if active is not None else None,
            "rules": reviewed}
