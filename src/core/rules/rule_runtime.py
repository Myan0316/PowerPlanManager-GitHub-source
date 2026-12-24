"""Pure transition planner for one future multi-rule scheduler.

No store, Windows call, scheduler, or automatic retry is implemented here.
The caller must serialize config revisions and manual actions, revalidate the
expected active plan under its write guard, and never replay an uncertain write.
"""
from dataclasses import dataclass, replace
import math

from core.rules.rule_activation_review import _inventory
from core.rules.rule_preview import Round, preview_rules


@dataclass(frozen=True)
class LiveRound:
    policy: Round
    previous: str
    last_confirmed_active: str
    winner: str
    absent_since: float | None = None


@dataclass(frozen=True)
class LiveState:
    round: LiveRound | None = None
    revision: int = 0


@dataclass(frozen=True)
class WriteIntent:
    expected_state: LiveState
    expected_active: str
    target: str
    proposed_state: LiveState
    reason: str


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    state: LiveState
    intent: WriteIntent | None = None


def _state(before, current):
    return before if current == before.round else LiveState(current, before.revision + 1)


def _write(before, active, target, current, reason):
    # Return only the committed observations until the actual write is confirmed.
    proposed = LiveState(current, before.revision + 1)
    return Decision("write_pending", reason, before,
                    WriteIntent(before, active, target, proposed, reason))


def confirm_write(state, intent, observed_active):
    """Commit only a current intent after the caller's successful write/read-back.

    An unknown outcome must stay blocked at the caller; this function neither
    infers a write from state alone nor implements retry/recovery.
    """
    if type(intent) is not WriteIntent or state != intent.expected_state:
        raise ValueError("Stale rule write intent.")
    if observed_active is None or observed_active != intent.target:
        raise ValueError("Rule write read-back does not match its target.")
    return intent.proposed_state


def note_override(state):
    """Latch a manual take-over even when the caller knows no new active GUID."""
    current = state.round
    if current is None or current.policy.overridden:
        return state
    return _state(state, replace(current, policy=replace(current.policy, overridden=True),
                                 absent_since=None))


def plan_stop_restore(state, plans):
    """Plan an explicit stop using this round's first-winner restore target."""
    current = state.round
    if current is None:
        return Decision("blocked", "no_round_to_restore", state)
    inventory, active = _inventory(plans)
    target = current.policy.restore_target
    if active is None:
        return Decision("blocked", "inventory_unverified", state)
    # A verified removal invalidates this session's authority to restore.
    # Seeing the same GUID later does not undo this observation.
    if target not in inventory:
        return Decision("paused", "restore_missing", state)
    if current.policy.overridden:
        return Decision("held", "manual_override", state)
    if active != current.last_confirmed_active:
        return Decision("held", "external_override", note_override(state))
    if target == active:
        # Do not clear the round until the enclosing controller has stopped.
        return Decision("keep", "already_restored", state)
    return _write(state, active, target, None, "explicit_stop_restore")


def plan_tick(state, rules, plans, processes, now, *, conditions=None, condition_snapshot=None):
    """Return the next read-only decision from a monotonic observation."""
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ValueError("Invalid observation time.")
    current = state.round
    view = preview_rules(rules, plans, processes, running_round=current.policy if current else None,
                         conditions=conditions, condition_snapshot=condition_snapshot)
    active = view["active"]
    if active is None:
        return Decision("blocked", view["reason"],
                        _state(state, replace(current, absent_since=None) if current else None))
    if current and not current.policy.overridden and active != current.last_confirmed_active:
        # Override detection must precede winner selection, even with a partial scan.
        return Decision("held", "external_override", note_override(state))
    if current and current.policy.overridden:
        # Override persists across matches and uncertain process reads. Five
        # ambiguous exits cannot accumulate time toward the re-arm boundary.
        # Losing focus or changing supply can justify an ordinary cooldown,
        # but not cancel a deliberate takeover while the apps still run.
        may_run = (view["related_apps_may_run"] if conditions else
                   any(row["state"] not in ("not_running", "disabled") for row in view["states"]))
        if may_run:
            return Decision("held", "manual_override", _state(state, replace(current, absent_since=None)))
    elif view["status"] == "blocked":
        return Decision("blocked", view["reason"],
                        _state(state, replace(current, absent_since=None) if current else None))
    elif view["winner"] is not None:
        target, winner = view["target"], view["winner"]
        reason = "handoff" if current else "first_winner"
        if current:
            next_round = replace(current, winner=winner, last_confirmed_active=target, absent_since=None)
        else:
            policy = Round(winner, view["restore_target"], view["cooldown_seconds"])
            next_round = LiveRound(policy, active, target, winner)
        if target == active:
            return Decision("keep", reason, _state(state, next_round))
        # A confirmed re-entry invalidates the old exit deadline even if a
        # new winner's proposed power write is still pending/unconfirmed.
        observed = _state(state, replace(current, absent_since=None)) if current else state
        return _write(observed, active, target, next_round, reason)
    elif current is None:
        return Decision("idle", view["reason"], state)

    # Only confirmed absence from every effective match starts this timer.
    # With conditions, a known miss can mean the app still runs in the
    # background or the supply changed. An overridden round above is stricter.
    cooldown_reason = "conditions_not_met" if view.get("related_apps_may_run") else "all_apps_exited"
    if current.absent_since is None:
        return Decision("cooldown", cooldown_reason, _state(state, replace(current, absent_since=now)))
    if now < current.absent_since:
        raise ValueError("Observation time went backwards.")
    if now - current.absent_since < current.policy.cooldown:
        return Decision("cooldown", cooldown_reason, state)
    if current.policy.overridden:
        return Decision("released", "manual_override", _state(state, None))
    target = current.policy.restore_target
    if target == active:
        return Decision("released", "already_restored", _state(state, None))
    return _write(state, active, target, None, "restore")
