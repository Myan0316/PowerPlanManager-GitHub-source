"""Offline qualifier for captured AMD CPU/CCD temperature evidence.

No provider discovery, OS I/O, clock reads, metric publication, or trust
inference. An independent capture must establish provider/process identity,
the physical CPU group, exact channel meaning, and a successful acquisition
marker produced independently for each sensor. Replaying fixture data through
this probe never establishes live adapter or hardware support.
"""

from dataclasses import dataclass
from enum import Enum
import math
import unicodedata


TARGETS = ("cpu.tctl_tdie", "cpu.ccd1", "cpu.ccd2")


class FreshnessOrigin(Enum):
    SENSOR_SUCCESS = "sensor_success"
    PROVIDER_POLL = "provider_poll"


def _label(value):
    return (type(value) is str and 0 < len(value) <= 120 and value == value.strip()
            and not any(unicodedata.category(ch).startswith("C") for ch in value))


def _positive(value):
    return type(value) is int and 0 < value < 2**63


@dataclass(frozen=True)
class SensorPin:
    target: str
    sensor: str
    original_label: str


@dataclass(frozen=True)
class ProviderPin:
    source: str
    version: str
    cpu_group: str
    sensors: tuple[SensorPin, ...]


@dataclass(frozen=True)
class ProviderRun:
    source: str
    version: str
    cpu_group: str
    pid: int
    started_at_ms: int


@dataclass(frozen=True)
class Capture:
    run: ProviderRun
    readings: tuple["SensorReading", ...]


@dataclass(frozen=True)
class SensorReading:
    sensor: str
    original_label: str
    unit: str
    success: bool
    origin: FreshnessOrigin
    sequence: int | None
    observed_at_ms: int | None
    value: float | None


@dataclass
class _History:
    row: SensorReading | None = None
    advance_required: bool = False
    successes: int = 0

    def reset_evidence(self):
        self.advance_required = self.row is not None
        self.successes = 0


def _valid_run(run):
    return (type(run) is ProviderRun and all(_label(item) for item in
            (run.source, run.version, run.cpu_group)) and _positive(run.pid)
            and _positive(run.started_at_ms))


def _unavailable(pin, reason, *, observed=None):
    return {"target": pin.target, "sensor": pin.sensor, "original_label": pin.original_label,
            "status": "stale" if observed is not None else "unavailable", "reason": reason,
            "unit": "°C", "value": None, "observed_at_ms": observed, "new_sample": False,
            "fresh_successes": 0}


class CpuTemperatureProbe:
    """Evaluate successive offline frames against already-reviewed bindings.

    `verified_run` comes from independent observation, not the file or memory
    blob holding the reading, and is None when the producer is unavailable.
    Timestamps share a checked clock basis. A passing run means suitable for
    same-host comparison, not device/adapter approval.
    """

    def __init__(self, pin, *, freshness_ms):
        if (type(pin) is not ProviderPin or not all(_label(item) for item in
                (pin.source, pin.version, pin.cpu_group)) or type(pin.sensors) is not tuple
                or len(pin.sensors) != len(TARGETS)
                or not all(type(row) is SensorPin and _label(row.target) and _label(row.sensor)
                           and _label(row.original_label) for row in pin.sensors)
                or {row.target for row in pin.sensors} != set(TARGETS)
                or len({row.sensor for row in pin.sensors}) != len(TARGETS)
                or len({row.original_label for row in pin.sensors}) != len(TARGETS)):
            raise ValueError("Need a version-pinned, independently mapped Tctl/Tdie and two distinct CCDs.")
        if type(freshness_ms) is not int or not 100 <= freshness_ms <= 60_000:
            raise ValueError("Freshness window must be between 100 and 60000 ms.")
        self._identity = (pin.source, pin.version, pin.cpu_group)
        self._pins = tuple(sorted(pin.sensors, key=lambda row: TARGETS.index(row.target)))
        self._history = {pin.sensor: _History() for pin in self._pins}
        self._freshness = freshness_ms
        self._run = self._now = None

    def _report(self, rows):
        source, version, cpu_group = self._identity
        return {"evidence_only": True,
                "pinned_provider": {"source": source, "version": version, "cpu_group": cpu_group},
                "ready_for_same_host_comparison": all(
                row["status"] == "available" and row["fresh_successes"] >= 2 for row in rows),
                "readings": rows}

    def _block(self, reason):
        for history in self._history.values():
            history.reset_evidence()
        return self._report([_unavailable(pin, reason) for pin in self._pins])

    def inspect(self, capture, *, verified_run, now_ms):
        if not _positive(now_ms) or (self._now is not None and now_ms < self._now):
            return self._block("assessment_clock_rolled_back")
        self._now = now_ms
        if verified_run is None:
            return self._block("provider_not_verified_running")
        if (not _valid_run(verified_run) or verified_run.started_at_ms > now_ms
                or (verified_run.source, verified_run.version, verified_run.cpu_group) != self._identity):
            return self._block("provider_identity_unverified")
        if self._run is not None and verified_run != self._run:
            if verified_run.started_at_ms <= self._run.started_at_ms:
                return self._block("provider_session_rolled_back")
            for key in self._history:
                self._history[key] = _History()
        self._run = verified_run
        if (type(capture) is not Capture or not _valid_run(capture.run) or capture.run != self._run
                or type(capture.readings) is not tuple or len(capture.readings) > 128
                or not all(type(row) is SensorReading and _label(row.sensor) for row in capture.readings)):
            return self._block("capture_does_not_match_verified_run")

        by_sensor = {}
        for row in capture.readings:
            if row.sensor in self._history:
                by_sensor.setdefault(row.sensor, []).append(row)
        return self._report([self._inspect_sensor(pin, by_sensor.get(pin.sensor, ()), now_ms)
                             for pin in self._pins])

    def _inspect_sensor(self, pin, rows, now_ms):
        history = self._history[pin.sensor]

        def reject(reason, **fields):
            history.reset_evidence()
            return _unavailable(pin, reason, **fields)

        if len(rows) != 1:
            return reject("sensor_missing" if not rows else "duplicate_sensor")
        row = rows[0]
        if row.original_label != pin.original_label or row.unit != "°C":
            return reject("sensor_label_or_unit_changed")
        if row.success is not True:
            return reject("sensor_read_not_successful")
        if row.origin is not FreshnessOrigin.SENSOR_SUCCESS:
            return reject("no_per_sensor_success_marker")
        if (not _positive(row.sequence) or not _positive(row.observed_at_ms)
                or not self._run.started_at_ms <= row.observed_at_ms <= now_ms
                or type(row.value) not in (int, float) or not -40 <= row.value <= 150
                or not math.isfinite(row.value)):
            return reject("invalid_sensor_measurement")

        previous = history.row
        advancing = previous is None or row.sequence > previous.sequence
        if previous is not None and ((advancing and row.observed_at_ms <= previous.observed_at_ms)
                or (not advancing and (row.sequence != previous.sequence
                     or row.observed_at_ms != previous.observed_at_ms or row.value != previous.value))):
            return reject("sensor_marker_inconsistent")
        if now_ms - row.observed_at_ms > self._freshness:
            # Even expired evidence sets a lower bound; an older marker cannot
            # subsequently be offered as a fresh replacement.
            if advancing:
                history.row = row
            return reject("sensor_sample_expired", observed=row.observed_at_ms)
        if history.advance_required and not advancing:
            return reject("awaiting_new_sensor_success")
        if advancing:
            if previous is not None and now_ms - previous.observed_at_ms > self._freshness:
                history.successes = 0
            history.successes = min(2, history.successes + 1)
            history.row = row
            history.advance_required = False
        return {**_unavailable(pin, None), "status": "available", "value": row.value,
                "observed_at_ms": row.observed_at_ms, "new_sample": advancing,
                "fresh_successes": history.successes}
