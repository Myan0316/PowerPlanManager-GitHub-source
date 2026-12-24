"""Session-only multi-rule controller with injected ports.

This slice owns no scheduler or persistence. A staged file is never authority
to select/enable rules after restart. Integration must provide a common guard
used by every writer, a truly quiescing legacy stop port, durable fail-closed
restart handling, and locally verified explicit choices.
"""
from dataclasses import dataclass, replace
from enum import Enum
import re
from threading import Lock

from core.rules.rule_book import RuleBook
from core.rules.rule_conditions import ConditionSnapshot
from core.rules.rule_driver import DriverResult, RuleDriver, Snapshot, WriteRejectedBeforeEffect
from core.rules.rule_mode_change import (
    LiveEvidence, LocalChoice, ReviewedModeChange, plan_mode_change, review_mode_change,
)
from core.rules.rule_runtime import LiveState, plan_stop_restore


class EnableChoice(Enum):
    ENABLE_THIS_SESSION = "enable_this_session"


class StopChoice(Enum):
    KEEP_CURRENT = "keep_current"
    RESTORE_ROUND = "restore_round"


@dataclass(frozen=True)
class SessionSnapshot:
    staged_revision: str
    book: RuleBook
    plans: tuple | list
    live: LiveEvidence
    processes: tuple | list | None
    now: float
    legacy_pending: bool = False
    condition_snapshot: ConditionSnapshot | None = None


@dataclass(frozen=True)
class SessionReview:
    revision: str
    observation: ReviewedModeChange
    stage: str


@dataclass(frozen=True)
class StopReview:
    """In-process stop observation only; not a bridge token or authority."""
    phase: str
    state: LiveState | None


@dataclass(frozen=True)
class RestoreStopReview:
    """Exact this-session observation for a trusted local restore choice."""
    state: LiveState
    observation: SessionReview
    active: str
    target: str


@dataclass(frozen=True)
class SessionResult:
    status: str
    reason: str
    review: SessionReview | None = None
    driver: DriverResult | None = None
    stop_review: StopReview | None = None
    restore_stop_review: RestoreStopReview | None = None


class RuleModeController:
    _STOPPABLE = {"selected_disabled", "enabled_session", "paused", "frozen"}

    def __init__(self, *, guard, source, stop_legacy, legacy_is_quiescent, read_active, write_active,
                 before_enable=None):
        self._guard, self._source = guard, source
        self._stop_legacy, self._quiescent = stop_legacy, legacy_is_quiescent
        self._read, self._write, self._before_enable = read_active, write_active, before_enable
        self._lock = Lock()
        self._phase = "legacy"
        self._selection = self._review = self._arm_review = self._driver = self._halt = None
        self._stop_review = self._restore_review = None

    @property
    def phase(self):
        return self._phase

    def _freeze(self, reason, driver=None):
        self._phase = "frozen"
        self._review = self._arm_review = self._stop_review = self._restore_review = None
        self._halt = SessionResult("frozen", reason, driver=driver)
        return self._halt

    def _serial(self, action, *, use_guard=True, allow_halted=False, on_guard_rejected=None):
        if not self._lock.acquire(blocking=False):
            return SessionResult("busy", "controller_busy")
        try:
            if self._halt is not None and not allow_halted:
                return self._halt
            if not use_guard:
                return action()
            result = None
            try:
                with self._guard() as allowed:
                    if allowed is True:
                        result = action()
                    elif on_guard_rejected is not None:
                        result = on_guard_rejected()
                    else:
                        result = SessionResult("blocked", "guard_rejected")
            except Exception:
                if self._phase != "legacy":
                    return self._halt or self._freeze("guard_or_port_failed")
                return SessionResult("blocked", "guard_or_port_failed")
            except BaseException:
                if self._phase != "legacy":
                    self._freeze("guard_or_port_interrupted")
                raise
            return result if result is not None else self._freeze("guard_suppressed_error")
        finally:
            self._lock.release()

    def _capture(self, stage):
        sample = self._source()
        if (type(sample) is not SessionSnapshot or type(sample.staged_revision) is not str
                or re.fullmatch(r"[0-9a-f]{64}", sample.staged_revision) is None
                or type(sample.legacy_pending) is not bool):
            return SessionResult("blocked", "invalid_snapshot"), None
        if sample.legacy_pending:
            return SessionResult("blocked", "legacy_operation_pending"), sample
        if (stage in ("select", "enable") and sample.book is not None
                and any(m.path is not None for rule in sample.book.rules for m in rule.matches)
                and sample.processes is None):
            return SessionResult("blocked", "path_observation_unavailable"), sample
        mode = review_mode_change(sample.book, sample.plans, sample.live)
        if mode.observation is None:
            return SessionResult("blocked", mode.reason), sample
        if mode.observation.live.round is not None:
            return SessionResult("blocked", "legacy_round_engaged"), sample
        review = SessionReview(sample.staged_revision, mode.observation, stage)
        if self._selection is not None:
            before = self._selection
            if (review.revision != before.revision or review.observation.drafts != before.observation.drafts
                    or review.observation.live.config_generation != before.observation.live.config_generation):
                return SessionResult("blocked", "selected_candidate_or_legacy_config_changed"), sample
        return SessionResult("review_ready", "read_only_review", review=review), sample

    def review_selection(self):
        def action():
            self._review = None
            if self._phase != "legacy":
                return SessionResult("blocked", "legacy_mode_not_selected")
            result, _ = self._capture("select")
            self._review = result.review
            return result
        return self._serial(action)

    def select_staged(self, reviewed=None, *, local_choice=None):
        def action():
            before, self._review = self._review, None
            if self._phase != "legacy":
                return SessionResult("blocked", "legacy_mode_not_selected")
            if local_choice is None or local_choice in (LocalChoice.CANCEL, LocalChoice.PRESERVE_LEGACY):
                return SessionResult("unchanged", "legacy_preserved")
            if local_choice is not LocalChoice.SWITCH_IDLE:
                return SessionResult("blocked", "explicit_idle_selection_required")
            if before is None or type(reviewed) is not SessionReview or reviewed != before or reviewed.stage != "select":
                return SessionResult("blocked", "selection_review_required")
            checked, sample = self._capture("select")
            if checked.review is None:
                return checked
            if checked.review != before:
                return SessionResult("blocked", "selection_review_stale")
            proposal = plan_mode_change(before.observation, sample.book, sample.plans, sample.live,
                                        local_choice=local_choice)
            if proposal.status != "proposed" or proposal.restore is not None:
                return SessionResult("blocked", proposal.reason)

            # Mark the irreversible boundary before calling the injected port.
            # Stop must not restore/change the active plan. An ambiguous stop
            # must never start another writer or implicitly restart legacy.
            self._phase = "selecting"
            if self._stop_legacy() is not None or self._quiescent() is not True:
                return self._freeze("legacy_stop_unconfirmed")
            after, _ = self._capture("select")
            if after.review != before:
                return self._freeze("evidence_changed_while_stopping_legacy")
            self._selection = before
            self._phase = "selected_disabled"
            return SessionResult("selected_disabled", "separate_enable_required")
        return self._serial(action)

    def review_enable(self):
        def action():
            self._review = None
            if self._phase != "selected_disabled":
                return SessionResult("blocked", "disabled_selection_required")
            if self._quiescent() is not True:
                return self._freeze("legacy_writer_not_quiescent")
            result, _ = self._capture("enable")
            if result.review is None:
                if result.reason == "path_observation_unavailable":
                    return result
                return self._freeze(result.reason)
            self._review = result.review
            return result
        return self._serial(action)

    def enable_session(self, reviewed=None, *, local_choice=None):
        def action():
            before, self._review = self._review, None
            if self._phase != "selected_disabled":
                return SessionResult("blocked", "disabled_selection_required")
            if local_choice is None:
                return SessionResult("unchanged", "multi_rules_remain_disabled")
            if local_choice is not EnableChoice.ENABLE_THIS_SESSION:
                return SessionResult("blocked", "explicit_session_enable_required")
            if before is None or type(reviewed) is not SessionReview or reviewed != before or reviewed.stage != "enable":
                return SessionResult("blocked", "enable_review_required")
            if self._quiescent() is not True:
                return self._freeze("legacy_writer_not_quiescent")
            fresh, _ = self._capture("enable")
            if fresh.review is None:
                if fresh.reason == "path_observation_unavailable":
                    return fresh
                return self._freeze(fresh.reason)
            if fresh.review != before:
                return SessionResult("blocked", "enable_review_stale")
            if self._before_enable is not None and self._before_enable(fresh.review) is not True:
                return self._freeze("owned_write_history_unconfirmed")
            self._driver = RuleDriver(source=self._driver_source, read_active=self._read,
                                      write_active=self._driver_write, guard=self._guard)
            self._arm_review = fresh.review
            self._phase = "enabled_session"
            return SessionResult("enabled_session", "no_write_until_tick")
        return self._serial(action)

    def _writer_is_quiescent(self):
        try:
            quiet = self._quiescent()
        except Exception:
            self._freeze("legacy_quiescence_unverified")
            return False
        if quiet is not True:
            self._freeze("legacy_writer_not_quiescent")
            return False
        return True

    def _driver_source(self):
        if not self._writer_is_quiescent():
            raise RuntimeError("Writer boundary lost.")
        result, sample = self._capture("tick")
        if result.review is None:
            self._freeze(result.reason)
            raise RuntimeError("Live evidence unavailable.")
        if self._arm_review is not None:
            if result.review.observation != self._arm_review.observation:
                self._freeze("evidence_changed_before_first_tick")
                raise RuntimeError("First observation no longer matches the enable review.")
            self._arm_review = None
        # Transform copies in memory only. The staged book remains disabled
        # and cannot be the authority for resuming after a restart.
        rules = tuple(replace(rule, enabled=True) for rule in result.review.observation.drafts.rules)
        return Snapshot(rules, sample.plans, sample.processes, sample.now, sample.condition_snapshot)

    def _driver_write(self, target, expected_active):
        if not self._writer_is_quiescent():
            raise WriteRejectedBeforeEffect("Another writer may be active.")
        return self._write(target, expected_active)

    def _stop_observation(self):
        return StopReview(self._phase, self._driver.state if self._driver is not None else None)

    def review_stop(self):
        """For trusted UI only; does not inspect or claim the current plan."""
        def action():
            self._stop_review = None
            if self._phase not in self._STOPPABLE:
                return SessionResult("blocked", "session_not_stoppable")
            self._stop_review = self._stop_observation()
            return SessionResult("review_ready", "keep_current_without_write", stop_review=self._stop_review)
        return self._serial(action, use_guard=False, allow_halted=True)

    def _restore_sample(self):
        if not self._writer_is_quiescent():
            return self._halt, None
        try:
            captured, sample = self._capture("restore_stop")
        except Exception:
            return SessionResult("paused", "restore_evidence_unavailable"), None
        if sample is None or captured.reason in ("invalid_live_evidence", "invalid_book"):
            # No authoritative full sample, including the real candidate
            # store's missing (None, None) revision/book. A later complete
            # sample cannot prove what changed during this gap.
            return SessionResult("paused", "restore_evidence_unavailable"), None
        return captured, sample

    def _restore_review_guard_rejected(self):
        if self._phase != "enabled_session" or self._driver.state.round is None:
            return SessionResult("blocked", "guard_rejected")
        return self._pause(DriverResult("paused", "guard_rejected", self._driver.state))

    def review_stop_restore(self):
        """Show this round's fixed restore target; no journal or power write."""
        def action():
            self._restore_review = None
            if self._phase != "enabled_session" or self._driver.state.round is None:
                return SessionResult("blocked", "no_enabled_round_to_restore")
            captured, sample = self._restore_sample()
            if sample is None:
                if captured.status == "paused":
                    return self._pause(DriverResult("paused", captured.reason, self._driver.state))
                return captured
            state = self._driver.state
            decision = plan_stop_restore(state, sample.plans)
            if decision.reason == "inventory_unverified":
                return self._pause(DriverResult("paused", "restore_evidence_unavailable", state))
            if decision.status == "held":
                # A newly observed takeover remains known even if the user
                # ignores this review and a later read shows the old GUID.
                self._driver.note_user_override()
                return SessionResult(decision.status, decision.reason)
            if decision.status == "paused":
                return self._pause(DriverResult(decision.status, decision.reason, state))
            if captured.review is None:
                return captured
            if decision.status not in ("write_pending", "keep"):
                return SessionResult(decision.status, decision.reason)
            if decision.intent is not None and type(sample.processes) not in (tuple, list):
                return SessionResult("blocked", "process_observation_unavailable")
            shown = RestoreStopReview(state, captured.review, captured.review.observation.active_plan,
                                      state.round.policy.restore_target)
            self._restore_review = shown
            return SessionResult("review_ready", "restore_and_stop", restore_stop_review=shown)
        return self._serial(action, on_guard_rejected=self._restore_review_guard_rejected)

    def _restore_and_stop(self, reviewed):
        shown, self._restore_review = self._restore_review, None
        if self._phase != "enabled_session" or shown is None or reviewed is not shown:
            return SessionResult("blocked", "restore_stop_review_required")

        def capture():
            fresh, sample = self._restore_sample()
            plans = sample.plans if sample is not None else None
            if fresh.review is None:
                # A valid inventory can prove loss of ownership even though
                # pending recovery or other evidence vetoes authorization.
                return plans, fresh.reason
            if fresh.review != shown.observation:
                return plans, "restore_stop_review_stale"
            if shown.active != shown.target and type(sample.processes) not in (tuple, list):
                return plans, "process_observation_unavailable"
            return plans, None

        try:
            result = self._driver.restore_for_stop(shown.state, capture)
        except Exception:
            return self._halt or self._freeze("driver_failed")
        except BaseException:
            self._freeze("driver_interrupted")
            raise
        if self._halt:
            return self._halt
        if result.status == "frozen":
            return self._freeze(result.reason, result)
        if result.status == "paused":
            return self._pause(result)
        if result.status == "blocked" and result.reason in (
                "guard_rejected", "guard_unavailable", "prewrite_active_unavailable"):
            # The restore transaction could not verify its authority. This
            # was before submission; preserve the plan and allow only stop.
            return self._pause(DriverResult("paused", result.reason, result.state))
        changed = result.status == "applied"
        if changed or (result.status, result.reason) == ("keep", "already_restored"):
            self._phase = "stopped"
            self._stop_review = self._review = self._arm_review = None
            reason = "restored_and_stopped" if changed else "already_restored"
            self._halt = SessionResult("stopped", reason, driver=result if changed else None)
            return self._halt
        return SessionResult(result.status, result.reason, driver=result)

    def stop_session(self, reviewed=None, *, local_choice=None):
        """Keep-current is no-write; restoring needs a separate local review.

        Shares the tick mutex and refuses a busy call instead of declaring an
        in-flight write stopped. Keep-current calls no ports. Restore uses the
        same guarded writer as a tick and cannot reconcile a frozen write,
        drain another owner, or restart the fenced legacy worker.
        """
        def action():
            if local_choice is None:
                self._stop_review = self._restore_review = None
                return SessionResult("unchanged", "session_not_stopped")
            if local_choice is StopChoice.RESTORE_ROUND:
                return self._restore_and_stop(reviewed)
            if local_choice is not StopChoice.KEEP_CURRENT:
                return SessionResult("blocked", "explicit_keep_current_required")
            if self._phase not in self._STOPPABLE:
                return SessionResult("blocked", "session_not_stoppable")
            shown, self._stop_review = self._stop_review, None
            if shown is None or reviewed is not shown:
                return SessionResult("blocked", "stop_review_required")
            if shown != self._stop_observation():
                return SessionResult("blocked", "stop_review_stale")
            previous_halt = self._halt
            needs_recovery = self._phase == "frozen"
            self._phase = "stopped_recovery_required" if needs_recovery else "stopped"
            self._review = self._arm_review = self._restore_review = None
            self._halt = SessionResult(self._phase,
                                       previous_halt.reason if needs_recovery else "kept_without_plan_change",
                                       driver=previous_halt.driver if previous_halt else None)
            return self._halt
        return self._serial(action, use_guard=False, allow_halted=True)

    def _pause(self, result):
        self._phase = "paused"
        self._review = self._arm_review = self._stop_review = self._restore_review = None
        self._halt = SessionResult("paused", result.reason, driver=result)
        return self._halt

    def tick(self):
        def action():
            if self._phase != "enabled_session":
                return SessionResult("unchanged", "multi_rules_not_enabled")
            try:
                result = self._driver.tick()
            except Exception:
                return self._halt or self._freeze("driver_failed")
            except BaseException:
                self._freeze("driver_interrupted")
                raise
            if self._halt:
                return self._halt
            if result.status == "frozen":
                return self._freeze(result.reason, result)
            if result.status == "paused":
                return self._pause(result)
            return SessionResult(result.status, result.reason, driver=result)
        # RuleDriver owns the injected guard at tick time. Avoid reacquiring
        # a non-reentrant desktop guard; the controller lock still serializes.
        return self._serial(action, use_guard=False)
