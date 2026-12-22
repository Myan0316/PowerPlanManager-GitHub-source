"""Freshness checks for a verified, opt-in CPU package temperature provider.

This layer never discovers, starts, or talks to a provider. A trusted adapter
must establish identity and report the provider's clock/sequence separately
from the time the application received the data.
"""

from dataclasses import dataclass
import math
import re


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
    """Track one explicitly bound source; never substitute another sensor."""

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

    def poll(self, measurement, now_ms, *, problem=None):
        """Return one projected measurement; never carry forward missing/failed reads."""
        result = {"metric": "temperature", "target": "cpu.package", "source": self.source,
                  "unit": "°C", "value": None, "observed_at_ms": None,
                  "status": "unavailable", "reason": None}
        if problem is not None or measurement is None:
            reason = problem if problem in ("provider_missing", "permission_denied", "read_failed") else "provider_missing"
            self._needs_advance = self._present is not None
            return {**result, "reason": reason}
        if (type(measurement) is not ProviderTemperature or measurement.source != self.source
                or measurement.sensor != self.sensor or measurement.target != "cpu.package"
                or measurement.unit != "°C" or not _identifier(measurement.session)
                or type(now_ms) is not int or type(measurement.observed_at_ms) is not int
                or type(measurement.session_started_at_ms) is not int
                or not 0 <= measurement.session_started_at_ms <= measurement.observed_at_ms <= now_ms
                or type(measurement.value) not in (int, float) or not -40 <= measurement.value <= 150
                or not math.isfinite(measurement.value)):
            self._needs_advance = self._present is not None
            return {**result, "reason": "invalid_provider_observation"}

        at = measurement.observed_at_ms
        next_session = not self._present or self._present.session != measurement.session
        previous = None if next_session else self._present
        if previous and (measurement.session_started_at_ms != previous.session_started_at_ms
                         or at < previous.observed_at_ms
                         or at == previous.observed_at_ms and measurement.value != previous.value):
            self._needs_advance = True
            return {**result, "reason": "provider_marker_inconsistent"}
        if now_ms - at > self.freshness_ms:
            self._needs_advance = self._present is not None
            return {**result, "observed_at_ms": at, "status": "stale", "reason": "provider_sample_expired"}
        if previous and self._needs_advance and at == previous.observed_at_ms:
            return {**result, "reason": "provider_awaiting_new_observation"}
        self._present = measurement
        self._needs_advance = False
        return {**result, "value": measurement.value, "observed_at_ms": at,
                "status": "available", "reason": None}
