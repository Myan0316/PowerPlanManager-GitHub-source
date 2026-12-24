"""Freshness checks for a verified, opt-in CPU package temperature provider.

This layer never discovers, starts, or talks to a provider. A trusted adapter
must establish identity and report the provider's clock/sequence separately
from the time the application received the data.
"""

from dataclasses import dataclass
import math
import re


# Retain retired identities for the entire qualification lifetime; evicting
# one could admit its replay with revised timestamps.
_MAX_SESSION_EPOCHS = 4096


@dataclass(frozen=True)
class ProviderTemperature:
    source: str
    session: str
    sensor: str
    target: str
    unit: str
    value: float
    observed_at_ms: int
    session_started_at_ms: int


def _identifier(text):
    return type(text) is str and bool(re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,120}", text))


class PackageChannel:
    """Track one explicitly bound source; never substitute another sensor.

    Epoch exhaustion is terminal for this channel. An eventual integration
    must explicitly qualify a new adapter/source lifetime; it must not clear
    history or construct a replacement channel in response to incoming data.
    """

    def __init__(self, *, source, sensor, freshness_ms):
        if not _identifier(source) or not _identifier(sensor):
            raise ValueError("Invalid trusted temperature adapter identity")
        if type(freshness_ms) is not int or not 100 <= freshness_ms <= 60_000:
            raise ValueError("Invalid temperature provider freshness limit")
        self.source = source
        self.sensor = sensor
        self.freshness_ms = freshness_ms
        self._present = None
        self._needs_advance = False
        self._seen_sessions = set()
        self._session_budget_exhausted = False
        self._now_watermark = None
        self._clock_fence = None

    def poll(self, measurement, now_ms, *, problem=None):
        """Return one projected measurement; never carry forward missing/failed reads."""
        result = {"metric": "temperature", "target": "cpu.package", "source": self.source,
                  "unit": "°C", "value": None, "observed_at_ms": None,
                  "status": "unavailable", "reason": None}
        if type(now_ms) is not int or now_ms < 0:
            self._needs_advance = self._present is not None
            return {**result, "reason": "invalid_provider_observation"}
        # Observe receipt-clock order even with no usable provider sample.
        # Both times are in the adapter's declared clock domain. A backward
        # jump invalidates it; never guess an offset for the old epoch.
        if self._now_watermark is not None and now_ms < self._now_watermark:
            self._clock_fence = self._now_watermark
            self._needs_advance = self._present is not None
            return {**result, "reason": "local_clock_rollback"}
        self._now_watermark = now_ms

        if self._session_budget_exhausted:
            return {**result, "reason": "provider_epoch_limit_requires_requalification"}
        if problem is not None or measurement is None:
            reason = problem if problem in ("provider_missing", "permission_denied", "read_failed") else "provider_missing"
            self._needs_advance = self._present is not None
            return {**result, "reason": reason}
        if (type(measurement) is not ProviderTemperature or measurement.source != self.source
                or measurement.sensor != self.sensor or measurement.target != "cpu.package"
                or measurement.unit != "°C" or not _identifier(measurement.session)
                or type(measurement.observed_at_ms) is not int
                or type(measurement.session_started_at_ms) is not int
                or not 0 <= measurement.session_started_at_ms <= measurement.observed_at_ms <= now_ms
                or type(measurement.value) not in (int, float) or not -40 <= measurement.value <= 150
                or not math.isfinite(measurement.value)):
            self._needs_advance = self._present is not None
            return {**result, "reason": "invalid_provider_observation"}

        at = measurement.observed_at_ms
        previous = self._present
        next_session = previous is None or previous.session != measurement.session
        if next_session:
            # A replacement epoch must have started after the last accepted
            # observation, and cannot resurrect a retired identity. Preserve
            # the watermark across absent, invalid and stale observations.
            if (measurement.session in self._seen_sessions
                    or previous and measurement.session_started_at_ms <= previous.observed_at_ms):
                self._needs_advance = previous is not None
                return {**result, "reason": "provider_session_inconsistent"}
        elif (measurement.session_started_at_ms != previous.session_started_at_ms
              or at < previous.observed_at_ms
              or at == previous.observed_at_ms and measurement.value != previous.value):
            self._needs_advance = True
            return {**result, "reason": "provider_marker_inconsistent"}
        if (self._clock_fence is not None
                and (not next_session or measurement.session_started_at_ms <= self._clock_fence)):
            self._needs_advance = previous is not None
            return {**result, "reason": "clock_requalification_required"}
        if now_ms - at > self.freshness_ms:
            self._needs_advance = self._present is not None
            return {**result, "observed_at_ms": at, "status": "stale", "reason": "provider_sample_expired"}
        if not next_session and self._needs_advance and at == previous.observed_at_ms:
            return {**result, "reason": "provider_awaiting_new_observation"}
        if next_session:
            if len(self._seen_sessions) >= _MAX_SESSION_EPOCHS:
                # A fresh replacement is present. Do not keep displaying the
                # old session or silently reset replay protection.
                self._session_budget_exhausted = True
                return {**result, "reason": "provider_epoch_limit_requires_requalification"}
            self._seen_sessions.add(measurement.session)
        self._present = measurement
        self._needs_advance = False
        self._clock_fence = None
        return {**result, "value": measurement.value, "observed_at_ms": at,
                "status": "available", "reason": None}
