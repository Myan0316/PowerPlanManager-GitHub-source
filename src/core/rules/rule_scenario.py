"""Read-only, user-specified snapshots for exploring several rule ticks.

There is no process discovery, scheduler, journal, or write port here. The
same planner used by the runtime advances only the simulation's in-memory
active plan. Requested timestamps are observations, not scheduled ticks.
"""
from dataclasses import replace

from core.common.app_settings import validate_process_name
from core.rules.rule_activation_review import _inventory
from core.rules.rule_book import MAX_RULES
from core.rules.rule_conditions import ConditionSnapshot, RuleCondition, saved_conditions
from core.rules.rule_preview import preview_rules
from core.rules.rule_runtime import LiveState, confirm_write, note_override, plan_tick
from core.common.validation import resolve_guid

MAX_STEPS = 12
MAX_SECONDS = 600
MAX_RUNNING = 32


def _conditions(supplied, rules):
    if supplied is None:
        return {}
    if type(supplied) is not list or len(supplied) > MAX_RULES:
        raise ValueError("组合条件必须是数量受限的草稿列表。")
    ids = {rule.id for rule in rules}
    result = {}
    for row in supplied:
        if type(row) is not dict or row.keys() != {"rule_id", "app_match", "power"}:
            raise ValueError("条件只接受一条草稿、匹配方式和供电来源。")
        rule, app, power = (row[key] for key in ("rule_id", "app_match", "power"))
        if (type(rule) is not str or len(rule) > 64 or rule not in ids or rule in result
                or type(app) is not str or app not in ("running", "foreground")
                or type(power) is not str or power not in ("any", "ac", "battery")):
            raise ValueError("请选择当前已存草稿和有效条件，每条草稿只选一次。")
        result[rule] = RuleCondition(app, power)
    return result


def _condition_snapshot(row, names):
    focus, supply = row.get("foreground"), row.get("power")
    foreground, focused = "unknown", None
    if focus is not None:
        if type(focus) is not dict:
            raise ValueError("前台假设须选择运行中的应用、其他窗口或无法核对。")
        if focus == {"status": "other"}:
            foreground = "other"
        elif focus.keys() == {"status", "name"} and focus["status"] == "app":
            supplied = focus["name"]
            if type(supplied) is not str or len(supplied) > 128:
                raise ValueError("前台应用须是本步运行的 EXE 文件名。")
            focused = validate_process_name(supplied)
            if focused not in names:
                raise ValueError("前台应用须是本步运行的 EXE 文件名。")
            foreground = "app"
        else:
            raise ValueError("前台假设须选择运行中的应用、其他窗口或无法核对。")
    source, battery = None, None
    if supply is not None:
        if type(supply) is not dict or supply.keys() != {"source", "battery_present"}:
            raise ValueError("供电假设须分别指定来源和电池是否可核对。")
        source, battery = supply["source"], supply["battery_present"]
        if ((source is not None and (type(source) is not str or source not in ("ac", "battery")))
                or (battery is not None and type(battery) is not bool)
                or (source == "battery" and battery is not True)):
            raise ValueError("只有确认存在电池时，才可将来源设为电池。")
    return ConditionSnapshot(foreground, focused, source, battery)


def _inputs(steps, known_names, plan_ids):
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"顺序预演需要 1 至 {MAX_STEPS} 个步骤。")
    result = []
    for row in steps:
        if (type(row) is not dict or not 2 <= len(row) <= 5
                or not {"at_seconds", "running"} <= row.keys()
                or not row.keys() <= {"at_seconds", "running", "manual_plan", "foreground", "power"}):
            raise ValueError("每一步只接受时间、文件名、可选的手动计划及前台和供电假设。")
        at, running = row["at_seconds"], row["running"]
        if (type(at) is not int or not 0 <= at <= MAX_SECONDS
                or (not result and at != 0) or (result and at <= result[-1][0])):
            raise ValueError(f"预演从第 0 秒开始，时间必须严格递增，最多 {MAX_SECONDS} 秒。")
        if type(running) is not list or len(running) > MAX_RUNNING:
            raise ValueError(f"每步最多选择 {MAX_RUNNING} 个运行文件名。")
        names = set()
        for supplied in running:
            if type(supplied) is not str or len(supplied) > 128:
                raise ValueError("预演只接受草稿中的 EXE 文件名，不接受完整路径。")
            name = validate_process_name(supplied)
            if name not in known_names or name in names:
                raise ValueError("每步只能选择草稿中的文件名，且不重复选择。")
            names.add(name)
        manual = row.get("manual_plan")
        if manual is not None:
            if type(manual) is not str or len(manual) != 36:
                raise ValueError("手动计划必须来自本次已核对的计划清单。")
            manual = resolve_guid(manual)
            if manual not in plan_ids:
                raise ValueError("手动计划必须来自本次已核对的计划清单。")
        result.append((at, tuple(sorted(names)), manual, _condition_snapshot(row, names)))
    return tuple(result)


def preview_sequence(book, plans, steps, conditions=None):
    """Use verified plan labels and a saved draft book, never the real runtime."""
    scope = {"hypothetical": True, "read_only": True}
    names, active = _inventory(plans)
    if active is None:
        return {**scope, "status": "blocked", "reason": "inventory_unverified", "steps": []}
    if not book.rules:
        return {**scope, "status": "blocked", "reason": "no_saved_drafts", "steps": []}
    rules = tuple(replace(rule, enabled=True) for rule in book.rules)
    # A hypothesis can override the saved trigger for this simulation only.
    conditions = saved_conditions(rules) | _conditions(conditions, rules)
    known = {match.name for rule in rules for match in rule.matches}
    restore_basis = {rule.id: "previous" if rule.restore == "previous" else "explicit" for rule in rules}
    snapshots = _inputs(steps, known, names)
    initial, state, outcomes = active, LiveState(), []
    for at, running, manual, evidence in snapshots:
        before, old_round = active, state.round
        if manual is not None:
            active = manual
            # An explicit hypothetical user take-over, including choosing the
            # already active GUID, holds the current round until its full exit.
            state = note_override(state)
        rows = [{"id": guid, "name": label, "active": guid == active} for guid, label in names.items()]
        observed = [{"name": name} for name in running]
        # Use the shared matcher on the same synthetic snapshot. Its waiting
        # IDs are confirmed matches not selected this step, not future winners.
        view = preview_rules(rules, rows, observed, running_round=state.round.policy if state.round else None,
                             conditions=conditions, condition_snapshot=evidence)
        decision = plan_tick(state, rules, rows, observed, at,
                             conditions=conditions, condition_snapshot=evidence)
        state, status = decision.state, decision.status
        if decision.intent is not None:
            # Confirm only a transition in this local simulation; there is no
            # read-back of an actual command and no execution receipt.
            active = decision.intent.target
            state = confirm_write(state, decision.intent, active)
            status = "switch"
        current = state.round
        policy = (current or old_round).policy if (current or old_round) else None
        winner = current.winner if current is not None and status in ("switch", "keep") else None
        explanation, previous_winner = decision.reason, None
        if winner is not None and old_round is not None:
            if old_round.winner == winner:
                explanation = "same_winner"
            else:
                explanation, previous_winner = "handoff", old_round.winner
        findings = ({"condition_findings": [row["condition"] for row in view["states"] if "condition" in row]}
                    if conditions else {})
        outcomes.append({"at_seconds": at, "active_before": before, "active_after": active,
                         "manual_plan": manual, "status": status, "reason": decision.reason,
                         "explanation": explanation, "winner": winner, "previous_winner": previous_winner,
                         "waiting": view["waiting"], "unverified_rule": view.get("uncertain"),
                         "restore_target": policy.restore_target if policy else None,
                         "restore_rule": policy.started_by if policy else None,
                         "restore_basis": restore_basis[policy.started_by] if policy else None,
                         "cooldown_seconds": policy.cooldown if policy else None, **findings})
    return {**scope, "status": "preview_ready", "initial_plan": initial,
            "plan_names": names, "steps": outcomes}
