"""Local opt-in comparison lifecycle; this module neither samples nor reads OS state.

One instance per PlanApi, all calls serialized by its existing monitor
lock. The native owner enters when an already-requested Monitor is live,
leaves whenever it pauses/closes/is replaced, and privately keeps the returned
epoch object. *Never* pass an epoch, projected sample or plan/supply evidence
from the renderer or Agent. The UI only requests/cancels comparisons using
local controls; comparison tickets reject stale commands, not authenticate the
caller.

When needs_context(epoch) is false, no comparison-related verification is
needed. When true, the owner pairs the same scheduled monitor sample with
read-only active-plan checks immediately before and after acquisition and
uses the positively known supply captured by the same monitor read. A
failure, mismatch or unassociated snapshot does not become an observation.
An equal before/after plan does not prove there was no intervening change.

This first slice deliberately cannot carry an analysis into a different
monitor lifetime. Between completed windows it awaits explicit confirmation
within the same still-visible monitor; it does not request or restart
sampling. The plan can differ between windows, not during one.
"""

from dataclasses import dataclass

from core.monitor_comparison import LocalContext, MonitorComparison
from core.monitor_metrics import MAX_SAMPLE_AGE_MS
from core.validation import resolve_guid


_ARM_TIMEOUT_MS = 2 * MAX_SAMPLE_AGE_MS
_CAPTURING = ("capturing_before", "capturing_after")


@dataclass(frozen=True)
class NativeSampleContext:
    epoch: object
    observed_at_ms: int
    active_before: str
    active_after: str
    # The owner classifies the same Windows power-status read. Battery is
    # acceptable only if a battery was positively observed; no inference
    # from AC offline alone and no cached homepage source.
    supply_source: str


def _time(value):
    return type(value) is int and 0 <= value < 2**63


def _context(evidence, epoch, at):
    if (type(evidence) is not NativeSampleContext or evidence.epoch is not epoch
            or not _time(at) or not _time(evidence.observed_at_ms) or evidence.observed_at_ms != at
            or type(evidence.supply_source) is not str or evidence.supply_source not in ("ac", "battery")):
        return None
    try:
        before = resolve_guid(evidence.active_before)
        after = resolve_guid(evidence.active_after)
    except ValueError:
        return None
    if before != after:
        return None
    return LocalContext(before, evidence.supply_source)


class MonitorComparisonSession:
    def __init__(self):
        self._epoch = None
        self._ticket = 0
        self._trial = self._armed = self._problem = None

    def enter(self):
        """Bind a new visible native monitor lifetime, discarding old evidence."""
        self._epoch = object()
        self._trial = self._armed = self._problem = None
        return self._epoch

    def leave(self, epoch):
        """Invalidate on route departure, hide, blur, monitor close or replacement."""
        if self._current(epoch):
            self._epoch = self._trial = self._armed = self._problem = None

    def _current(self, epoch):
        return self._epoch is not None and epoch is self._epoch

    def _ticket_matches(self, epoch, ticket):
        return self._current(epoch) and type(ticket) is int and ticket == self._ticket and self._trial is not None

    def needs_context(self, epoch):
        return (self._current(epoch) and self._trial is not None and self._problem is None
                and (self._armed is not None or self._trial.report()["status"] in _CAPTURING))

    def request_before(self, epoch, *, metric, duration_ms, same_workload_confirmed, now_ms):
        if not self._current(epoch):
            return None
        if self._trial is not None and not self._problem:
            current = self._trial.report()["status"]
            if self._armed is not None or current in (*_CAPTURING, "ready_after"):
                return self.report(epoch)
        trial = MonitorComparison(metric, duration_ms, same_workload_confirmed=same_workload_confirmed)
        trial.advance(now_ms=now_ms, context=None)
        self._trial = trial
        self._ticket += 1
        self._problem = None
        self._armed = ("before", now_ms) if trial.report()["status"] == "ready_before" else None
        return self.report(epoch)

    def request_after(self, epoch, ticket, *, same_workload_confirmed, now_ms):
        if not self._ticket_matches(epoch, ticket):
            return None
        if (same_workload_confirmed is not True or self._problem or self._armed is not None
                or self._trial.report()["status"] != "ready_after"):
            return self.report(epoch)
        report = self._trial.advance(now_ms=now_ms, context=None)
        if report["status"] == "ready_after":
            self._armed = ("after", now_ms)
        return self.report(epoch)

    def cancel(self, epoch, ticket):
        if not self._ticket_matches(epoch, ticket):
            return None
        self._armed = None
        self._trial.cancel()
        return self.report(epoch)

    def observe(self, epoch, snapshot, *, evidence=None, now_ms):
        """Feed one already-acquired local projection. No operation starts a poll."""
        if not self._current(epoch) or self._trial is None:
            return None
        if self._problem:
            return self.report(epoch)
        at = snapshot.get("observed_at_ms") if type(snapshot) is dict else None
        if self._armed is not None:
            _, requested_at = self._armed
            if not _time(now_ms) or now_ms < requested_at:
                self._armed = None
                self._trial.advance(now_ms=now_ms, context=None)
            elif now_ms - requested_at > _ARM_TIMEOUT_MS:
                self._armed = None
                self._problem = "waiting_for_fresh_sample_expired"
            elif not _time(at) or at < requested_at:
                # A receipt predating explicit confirmation cannot start a
                # window; notice clock order without consuming the sample.
                if self._trial.advance(now_ms=now_ms, context=None)["status"] == "not_comparable":
                    self._armed = None
            else:
                self._armed = None
                context = _context(evidence, epoch, at)
                if at > now_ms or now_ms - at > MAX_SAMPLE_AGE_MS:
                    context = None
                self._trial.begin(now_ms=now_ms, context=context, sample_started_at_ms=at)
                self._trial.observe(snapshot, now_ms=now_ms, context=context)
        elif self._trial.report()["status"] in _CAPTURING:
            context = _context(evidence, epoch, at)
            if not _time(now_ms) or not _time(at) or at > now_ms or now_ms - at > MAX_SAMPLE_AGE_MS:
                context = None
            self._trial.observe(snapshot, now_ms=now_ms, context=context)
        else:
            self._trial.advance(now_ms=now_ms, context=None)
        return self.report(epoch)

    def report(self, epoch):
        if not self._current(epoch) or self._trial is None:
            return None
        data = self._trial.report()
        if self._problem:
            data.update(status="not_comparable", reason=self._problem, result=None)
        elif self._armed is not None:
            data["status"] = "armed_" + self._armed[0]
        return {"ticket": self._ticket, **data}
