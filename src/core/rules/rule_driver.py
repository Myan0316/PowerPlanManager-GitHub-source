"""Serialized, injected driver for the multi-rule planner; no Windows wiring.

The guard must protect the snapshot and writes from cooperating callers.
Windows has no compare-and-swap here: another process can change the active
plan between our last read and the write. Crash durability/reconciliation
and stopping/replacing a running configuration belong to future integration.
"""
from dataclasses import dataclass, replace
from threading import Lock

from core.rules.rule_conditions import ConditionSnapshot, saved_conditions
from core.rules.rule_runtime import LiveState, WriteIntent, confirm_write, note_override, plan_stop_restore, plan_tick
from core.common.validation import resolve_guid


class WriteRejectedBeforeEffect(RuntimeError):
    """The port can prove the requested write did not take effect.

    Never use this for timeout, lost response, failed read-back, uncertain
    provider errors, or cancellation after a write might have run.
    """


@dataclass(frozen=True)
class Snapshot:
    rules: tuple
    plans: tuple | list
    processes: tuple | list | None
    now: float
    condition_snapshot: ConditionSnapshot | None = None


@dataclass(frozen=True)
class DriverResult:
    status: str
    reason: str
    state: LiveState


class RuleDriver:
    """Run one decision at a time. A contending/reentrant operation is refused.

    source() returns a Snapshot; read_active() returns an active plan GUID;
    write_active(target, expected_active) must return None for a completed
    submission or raise. Only a matching independent read-back commits.
    guard() returns a non-suppressing context manager yielding exactly True
    when writes are authorized. Ports must not have unrelated side effects.
    """

    def __init__(self, *, source, read_active, write_active, guard):
        self._source = source
        self._read = read_active
        self._write = write_active
        self._guard = guard
        self._lock = Lock()
        self._state = LiveState()
        self._halt = None

    @property
    def state(self):
        return self._state

    def _result(self, status, reason):
        return DriverResult(status, reason, self._state)

    def _interrupt_absence(self):
        state = self._state
        if state.round and state.round.absent_since is not None:
            self._state = LiveState(replace(state.round, absent_since=None), state.revision + 1)

    def _stop(self, status, reason):
        self._halt = (status, reason)
        return self._result(status, reason)

    def note_user_override(self):
        """Latch a verified manual takeover; never clear a halted driver."""
        if not self._lock.acquire(blocking=False):
            return self._result("busy", "driver_busy")
        try:
            if self._halt:
                return self._result(*self._halt)
            self._state = note_override(self._state)
            return self._result("held", "manual_override")
        finally:
            self._lock.release()

    def _advance(self):
        try:
            source = self._source()
            if type(source) is not Snapshot:
                raise TypeError("Invalid snapshot.")
            conditions = saved_conditions(source.rules)
            if (conditions or any(match.path is not None for rule in source.rules for match in rule.matches)) \
                    and source.processes is None:
                raise ValueError("Process evidence unavailable for a conditional rule.")
            decision = plan_tick(self._state, source.rules, source.plans, source.processes, source.now,
                                 conditions=conditions,
                                 condition_snapshot=source.condition_snapshot)
        except Exception:
            self._interrupt_absence()
            return self._result("blocked", "snapshot_unavailable")
        return self._apply(decision)

    def _apply(self, decision):
        self._state = decision.state
        intent = decision.intent
        if intent is None:
            return self._result(decision.status, decision.reason)
        if type(intent) is not WriteIntent or intent.expected_state != self._state:
            self._interrupt_absence()
            return self._result("blocked", "stale_intent")

        try:
            current = resolve_guid(self._read())
        except Exception:
            self._interrupt_absence()
            return self._result("blocked", "prewrite_active_unavailable")
        if current != intent.expected_active:
            if self._state.round is not None:
                self._state = note_override(self._state)
                return self._result("held", "prewrite_active_changed")
            # No fresh round ownership has been established. Do not start a
            # new automatic takeover right after detecting external activity.
            return self._stop("paused", "prewrite_active_changed")

        try:
            submitted = self._write(intent.target, intent.expected_active)
        except WriteRejectedBeforeEffect:
            self._interrupt_absence()
            return self._stop("paused", "write_rejected_before_effect")
        except Exception:
            return self._stop("frozen", "write_outcome_unknown")
        except BaseException:
            self._stop("frozen", "write_outcome_unknown")
            raise
        if submitted is not None:
            return self._stop("frozen", "write_response_unknown")
        try:
            observed = resolve_guid(self._read())
            self._state = confirm_write(self._state, intent, observed)
        except Exception:
            return self._stop("frozen", "write_readback_unconfirmed")
        except BaseException:
            self._stop("frozen", "write_readback_unconfirmed")
            raise
        return self._result("applied", intent.reason)

    def _run(self, advance):
        if not self._lock.acquire(blocking=False):
            return self._result("busy", "driver_busy")
        try:
            if self._halt:
                return self._result(*self._halt)
            result = None
            try:
                with self._guard() as allowed:
                    if allowed is not True:
                        self._interrupt_absence()
                        result = self._result("blocked", "guard_rejected")
                    else:
                        result = advance()
            except Exception:
                if self._halt:
                    return self._result(*self._halt)
                if result and result.status == "applied":
                    return self._stop("frozen", "guard_failed_after_write")
                self._interrupt_absence()
                return self._result("blocked", "guard_unavailable")
            except BaseException:
                if result and result.status == "applied":
                    self._stop("frozen", "guard_failed_after_write")
                raise
            if result is None:
                # A guard violating the no-suppression contract cannot turn an
                # interrupted operation into authorization to try again.
                return self._stop("frozen", "guard_suppressed_error")
            return result
        finally:
            self._lock.release()

    def tick(self):
        return self._run(self._advance)

    def restore_for_stop(self, expected_state, capture):
        """Trusted controller's one action, through the same guarded writer.

        capture() supplies (plans, refusal); a refusal never permits a write.
        Verified plans still record external takeover or restore-target loss
        even when a different part of capture rejected the requested action.
        The controller owns the local stop review and terminal stop state.
        """
        def advance():
            plans, refusal = capture()
            if refusal == "restore_evidence_unavailable":
                return self._stop("paused", refusal)
            decision = plan_stop_restore(self._state, plans)
            if decision.reason == "inventory_unverified":
                return self._stop("paused", "restore_evidence_unavailable")
            if decision.status == "paused":
                return self._stop(decision.status, decision.reason)
            if decision.status == "held":
                return self._apply(decision)
            if self._state != expected_state:
                return self._result("blocked", "restore_stop_review_stale")
            if refusal is not None:
                return self._result("blocked", refusal)
            return self._apply(decision)

        return self._run(advance)
