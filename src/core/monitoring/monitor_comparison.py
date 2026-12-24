"""Explicit same-device, same-source comparison of trusted monitor snapshots.

A local caller owns sampling, visibility and active-plan/supply verification.
Pass only existing monitor projections (never a client-supplied reading) and
matching verified context, in event order. This reducer reads no system state,
has no timer, and can neither change a plan nor certify an effect.
"""

from dataclasses import dataclass, field
import math

from core.monitoring.monitor_metrics import MAX_SAMPLE_AGE_MS
from core.common.validation import resolve_guid


# Aggregate CPU identity is stable within the one local device owned by the
# caller. Public GPU slots are snapshot-local and Windows thermal zones do
# not identify the same physical CPU sensor across snapshots.
_COMPARE = {
    "utilization": ("windows.system_times", "%", "percentage_points", 100),
    "mean_frequency": ("windows.processor_frequency", "GHz", "GHz", 100),
    "peak_frequency": ("windows.processor_frequency", "GHz", "GHz", 100),
}
MAX_WINDOW_MS = 120_000
MIN_WINDOW_MS = 4_000
_MAX_EVENTS = 256
_MAX_ROWS = 170  # current projection: base rows + 32 GPU observations × 5
_READY = ("ready_before", "ready_after")
_LIVE = (*_READY, "capturing_before", "capturing_after")


@dataclass(frozen=True)
class LocalContext:
    """Active plan and power source independently verified by the local caller."""
    plan_id: str
    power_source: str


def _context(value):
    if type(value) is not LocalContext or value.power_source not in ("ac", "battery"):
        return None
    try:
        return (resolve_guid(value.plan_id), value.power_source)
    except ValueError:
        return None


def _time(value):
    return type(value) is int and 0 <= value < 2**63


def comparison_supply(rows, at):
    if type(rows) is not list or len(rows) > _MAX_ROWS:
        return None
    supply = [row for row in rows if type(row) is dict and row.get("target") == "system.power"
              and row.get("metric") == "power_source"]
    if len(supply) != 1:
        return None
    row = supply[0]
    if (row.get("status") != "available" or row.get("source") != "windows.power_status"
            or "unit" not in row or row["unit"] is not None
            or not _time(row.get("observed_at_ms")) or row["observed_at_ms"] != at
            or row.get("value") not in ("ac", "battery")):
        return None
    return row["value"]


@dataclass
class _Window:
    start: int
    end: int
    context: tuple
    values: list = field(default_factory=list)
    missing: int = 0

    def coverage_gap_ms(self):
        times = [self.start, *(stamp for stamp, _ in self.values), self.end]
        return max(after - before for before, after in zip(times, times[1:]))


class MonitorComparison:
    """Two explicit, equally timed windows; cancellation is terminal.

    Use this only for a single local device and one user-confirmed workload.
    Once a window opens, supply/plan changes or a rollback invalidate the
    pair. Unusable readings are counted, never replaced with old values.
    Comparison describes the sampled observations, not workload equivalence
    measurement, causation, CPU temperature, or adaptive tuning.
    """

    def __init__(self, metric, duration_ms, *, same_workload_confirmed):
        if type(metric) is not str or metric not in _COMPARE:
            raise ValueError("Only existing aggregate CPU usage or frequency metrics are comparable.")
        if type(duration_ms) is not int or not MIN_WINDOW_MS <= duration_ms <= MAX_WINDOW_MS:
            raise ValueError("Comparison windows must be 4 to 120 seconds.")
        if same_workload_confirmed is not True:
            raise ValueError("Confirm the same workload on the same device before comparing.")
        self._metric = metric
        self._duration = duration_ms
        self._source, self._unit, self._delta_unit, self._max_value = _COMPARE[metric]
        self._before = self._after = self._active = None
        self._now = self._seen = None
        self._last_valid = None
        self._reason = None
        self._status = "ready_before"

    def _stop(self, status, reason=None):
        self._status, self._reason = status, reason
        self._active = None

    def _clock(self, now_ms):
        if not _time(now_ms) or (self._now is not None and now_ms < self._now):
            self._stop("not_comparable", "clock_unverified")
            return False
        self._now = now_ms
        return True

    def begin(self, *, now_ms, context, sample_started_at_ms=None):
        """Open one explicit window. The receipt clock is not the sample marker."""
        if self._status not in _LIVE or not self._clock(now_ms) or self._status not in _READY:
            return self.report()
        start = now_ms if sample_started_at_ms is None else sample_started_at_ms
        context = _context(context)
        if context is None:
            self._stop("not_comparable", "plan_or_supply_unverified")
        elif self._before and context[1] != self._before.context[1]:
            self._stop("not_comparable", "supply_changed")
        elif (not _time(start) or not now_ms - MAX_SAMPLE_AGE_MS <= start <= now_ms
              or (self._before is not None and start < self._before.end)
              or not _time(start + self._duration)):
            self._stop("not_comparable", "window_start_unverified")
        else:
            self._active = _Window(start, start + self._duration, context)
            self._status = "capturing_after" if self._before else "capturing_before"
        return self.report()

    def _advance(self, now_ms, context):
        # Calls between windows still establish trusted wall-clock order.
        # Otherwise a late receipt in ready_after can be silently ignored and
        # a subsequent rollback can admit a fabricated second time window.
        if self._status not in _LIVE or not self._clock(now_ms) or self._active is None:
            return False
        window = self._active
        context = _context(context)
        if context is None:
            self._stop("not_comparable", "plan_or_supply_unverified")
        elif context[1] != window.context[1]:
            self._stop("not_comparable", "supply_changed")
        elif context[0] != window.context[0]:
            self._stop("not_comparable", "plan_changed_during_window")
        elif now_ms >= window.end:
            reason = ("not_enough_fresh_observations" if len(window.values) < 2
                      else "observation_window_has_gap" if window.coverage_gap_ms() > MAX_SAMPLE_AGE_MS
                      else None)
            if reason:
                if self._before:
                    self._after = window
                else:
                    self._before = window
                self._stop("not_comparable", reason)
            elif self._before:
                self._after = window
                self._stop("completed")
            else:
                self._before = window
                self._stop("ready_after")
        return self._active is not None

    def advance(self, *, now_ms, context):
        """Close a due window without acquiring a reading."""
        self._advance(now_ms, context)
        return self.report()

    def cancel(self):
        """The local owner cancels on explicit action, hide, pause or exit."""
        if self._status in _LIVE:
            self._stop("cancelled")
        return self.report()

    def observe(self, snapshot, *, now_ms, context):
        """Consume an already-acquired trusted projection, without re-reading."""
        window = self._active
        if window is not None and _time(now_ms) and now_ms >= window.end:
            # The receipt can close a window even if acquisition began just
            # before the deadline. Its source must still be independently
            # readable in that same projection; do not close successfully
            # based only on the separately paired plan/supply context.
            at = snapshot.get("observed_at_ms") if type(snapshot) is dict else None
            if (not _time(at) or not window.start <= at <= now_ms
                    or now_ms - at > MAX_SAMPLE_AGE_MS
                    or (self._seen is not None and at <= self._seen)
                    or snapshot.get("status") != "available"):
                context = None
            else:
                supply = comparison_supply(snapshot.get("metrics"), at)
                verified_context = _context(context)
                if supply is None:
                    context = None
                elif verified_context is not None and supply != verified_context[1]:
                    if self._clock(now_ms):
                        self._stop("not_comparable", "supply_changed")
                    return self.report()
        if not self._advance(now_ms, context):
            return self.report()
        window = self._active
        if window.missing + len(window.values) >= _MAX_EVENTS:
            self._stop("not_comparable", "observation_limit")
            return self.report()

        def missing():
            window.missing += 1
            return self.report()

        if type(snapshot) is not dict:
            return missing()
        at = snapshot.get("observed_at_ms")
        if not _time(at) or not window.start <= at <= now_ms:
            return missing()
        if self._seen is not None and at < self._seen:
            return missing()
        repeated = at == self._seen
        self._seen = at
        rows = snapshot.get("metrics")
        if (snapshot.get("status") != "available" or now_ms - at > MAX_SAMPLE_AGE_MS
                or type(rows) is not list or len(rows) > _MAX_ROWS):
            return self.report() if repeated else missing()
        supply = comparison_supply(rows, at)
        if supply is None:
            return self.report() if repeated else missing()
        if supply != window.context[1]:
            self._stop("not_comparable", "supply_changed")
            return self.report()

        matching = [row for row in rows if type(row) is dict
                    and row.get("target") == "cpu.total" and row.get("metric") == self._metric]
        if len(matching) != 1:
            return self.report() if repeated else missing()
        row = matching[0]
        if row.get("source") != self._source or row.get("unit") != self._unit:
            self._stop("not_comparable", "source_or_unit_changed")
            return self.report()
        value = row.get("value")
        if (row.get("status") != "available" or not _time(row.get("observed_at_ms"))
                or row["observed_at_ms"] != at or type(value) not in (int, float)
                or not 0 <= value <= self._max_value or not math.isfinite(value)):
            return self.report() if repeated else missing()
        if repeated:
            if self._last_valid is not None and self._last_valid[0] == at and value != self._last_valid[1]:
                self._stop("not_comparable", "observation_marker_conflict")
            return self.report()
        self._last_valid = (at, value)
        window.values.append((at, value))
        return self.report()

    def report(self):
        """Return bounded aggregate evidence, not hardware or plan identifiers."""
        def describe(window):
            if window is None:
                return None
            return {"started_at_ms": window.start, "scheduled_end_ms": window.end,
                    "observations": len(window.values), "missing_observations": window.missing,
                    "first_observed_at_ms": window.values[0][0] if window.values else None,
                    "last_observed_at_ms": window.values[-1][0] if window.values else None,
                    "observed_span_ms": window.values[-1][0] - window.values[0][0] if window.values else None,
                    "maximum_window_gap_ms": window.coverage_gap_ms()}
        data = {"status": self._status, "reason": self._reason, "target": "cpu.total",
                "metric": self._metric, "source": self._source, "unit": self._unit,
                "comparison_scope": "observations_only", "workload_basis": "user_confirmed",
                "duration_ms": self._duration,
                "before": describe(self._before or (self._active if self._status == "capturing_before" else None)),
                "after": describe(self._after or (self._active if self._status == "capturing_after" else None)),
                "result": None}
        if self._status == "completed":
            before, after = (math.fsum(v for _, v in w.values) / len(w.values)
                             for w in (self._before, self._after))
            data["result"] = {"mean_basis": "accepted_samples_not_time_weighted",
                              "before_sample_mean": before, "after_sample_mean": after,
                              "delta": after - before, "delta_unit": self._delta_unit,
                              "same_plan": self._before.context[0] == self._after.context[0],
                              "power_source": self._before.context[1]}
        return data
