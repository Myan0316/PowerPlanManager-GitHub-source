"""Verified, source-labelled basic sensor snapshot shared by desktop and Agent."""

from collections.abc import Mapping
import math

from core.gpu_observations import project_gpu_memory, project_gpu_observations


MAX_SAMPLE_AGE_MS = 5000

# These outputs are deliberately allowlisted. Do not add plan names, process
# data, device IDs or a raw provider error to something clients may consume.
_METRICS = (
    ("cpu", "utilization", "cpu.total", "%", "windows.system_times", 0, 100),
    ("mean", "mean_frequency", "cpu.total", "GHz", "windows.processor_frequency", 0, None),
    ("peak", "peak_frequency", "cpu.total", "GHz", "windows.processor_frequency", 0, None),
    ("battery", "charge", "battery", "%", "windows.power_status", 0, 100),
    ("thermal", "temperature", "system.thermal_zone", "°C", "windows.thermal_zone", None, None),
)


def _timestamp(value):
    return type(value) is int and value >= 0


def project_sample(data, now):
    """Drop stale or ambiguous values without conflating temperature targets."""
    def result(status, reason, observed_at=None, metrics=()):
        return {"status": status, "reason": reason, "observed_at_ms": observed_at,
                "metrics": list(metrics)}

    if not isinstance(data, Mapping):
        return result("unavailable", "invalid_sample")
    observed_at = data.get("sampledAt")
    if not _timestamp(now) or not _timestamp(observed_at) or observed_at > now:
        return result("unavailable", "invalid_sample_time")
    if now - observed_at > MAX_SAMPLE_AGE_MS:
        return result("stale", "sample_expired", observed_at)

    rows = []
    for key, metric, target, unit, source, minimum, maximum in _METRICS:
        value = data.get(key)
        valid = ((type(value) is int or type(value) is float and math.isfinite(value))
                 and (minimum is None or value >= minimum)
                 and (maximum is None or value <= maximum))
        reason = (None if valid else "warmup" if key in ("cpu", "thermal") and data.get("cold") is True
                  and value is None else "unavailable_from_provider")
        rows.append({"metric": metric, "target": target, "unit": unit, "source": source,
                     "value": value if valid else None, "observed_at_ms": observed_at,
                     "status": "available" if valid else "unavailable", "reason": reason})
    power_value = data.get("power")
    power = {"接通电源": "ac", "使用电池": "battery"}.get(power_value) if isinstance(power_value, str) else None
    rows.append({"metric": "power_source", "target": "system.power", "unit": None,
                 "source": "windows.power_status", "value": power, "observed_at_ms": observed_at,
                 "status": "available" if power else "unavailable",
                 "reason": None if power else "unavailable_from_provider"})
    rows.append({"metric": "temperature", "target": "cpu.package", "unit": "°C", "source": None,
                 "value": None, "observed_at_ms": None, "status": "unavailable",
                 "reason": "enhanced_provider_not_enabled"})
    rows.extend(project_gpu_observations(data.get("gpu"), observed_at))
    memory = project_gpu_memory(data.get("gpu"), observed_at)
    has_metrics = any(row["status"] == "available" for row in rows + memory)
    snapshot = result("available" if has_metrics else "unavailable",
                      None if has_metrics else "no_valid_metrics", observed_at, rows)
    # Keep the existing metrics list (including CPU comparison validation)
    # unchanged. A device memory balance is one correlated three-value record.
    if memory:
        snapshot["gpu_memory"] = memory
    return snapshot
