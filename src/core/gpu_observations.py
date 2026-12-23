"""Allowlisted GPU measurements, without publishing hardware identifiers."""

import math


NVML = "nvidia.nvml"
PDH_GPU_ENGINE = "windows.pdh_gpu_engine"
_MAX_OBSERVATIONS = 32
_MAX_EXACT_BYTES = (1 << 53) - 1  # The renderer and clients can represent these integers exactly.
_MEMORY_BYTES = ("total_bytes", "used_bytes", "free_bytes")
_MEMORY_ERRORS = ("unsupported", "permission_denied", "read_failed", "invalid_memory_info", "ambiguous_device")

# Bounds reject implausible or sentinel readings, not device specifications.
# NVML's kernel busy time and the busiest individual PDH engine are not the
# same measurement. A change of source also changes the metric name.
_METRICS = {
    ("usage", NVML): ("kernel_utilization", "%", 100),
    ("usage", PDH_GPU_ENGINE): ("busiest_engine_utilization", "%", 100),
    ("temperature", NVML): ("temperature", "°C", 150),
    ("clock", NVML): ("graphics_clock", "MHz", 100_000),
    ("watts", NVML): ("power", "W", 10_000),
}


def _valid(value, maximum):
    return ((type(value) is int or type(value) is float and math.isfinite(value))
            and 0 <= value <= maximum)


def source_values(reading, source):
    """Keep only values that the specified native reader can actually supply."""
    return {key: reading[key] for (key, provider), (_, _, maximum) in _METRICS.items()
            if provider == source and _valid(reading.get(key), maximum)}


def project_gpu_observations(observations, observed_at_ms):
    """Group within this snapshot only; time is the app's read, not driver time."""
    if type(observations) is not list:
        return []
    if len(observations) > _MAX_OBSERVATIONS:
        return [{"metric": "observation", "target": "gpu", "unit": None, "source": None,
                 "value": None, "observed_at_ms": observed_at_ms, "status": "unavailable",
                 "reason": "gpu_observation_limit"}]

    rows = []
    for index, observation in enumerate(observations, 1):
        if type(observation) is not dict or type(observation.get("sources")) is not dict:
            continue
        for (key, source), (metric, unit, maximum) in _METRICS.items():
            value = observation.get(key)
            if observation["sources"].get(key) != source or not _valid(value, maximum):
                continue
            rows.append({"metric": metric, "target": f"gpu.observation.{index}", "unit": unit,
                         "source": source, "value": value, "observed_at_ms": observed_at_ms,
                         "status": "available", "reason": None, "identity_scope": "snapshot_only",
                         "time_basis": "snapshot_read_start",
                         "possible_duplicate": observation.get("possibleDuplicate") is True})
    return rows


def nvml_memory_values(reading):
    """Validate one v1 report; never repair or fill missing byte fields."""
    if type(reading) is not dict:
        return None
    status = reading.get("status")
    if status == "available":
        amounts = tuple(reading.get(key) for key in _MEMORY_BYTES)
        if not all(type(value) is int and 0 <= value <= _MAX_EXACT_BYTES for value in amounts):
            return None
        total, used, free = amounts
        if total <= 0 or used + free != total:
            return None
        return {"status": "available", "reason": None, **dict(zip(_MEMORY_BYTES, amounts))}
    if status == "unavailable" and reading.get("reason") in _MEMORY_ERRORS:
        return {"status": "unavailable", "reason": reading["reason"], **dict.fromkeys(_MEMORY_BYTES)}
    return None


def project_gpu_memory(observations, observed_at_ms):
    """Optional one-snapshot framebuffer accounting; no stable device identifiers."""
    if type(observations) is not list or len(observations) > _MAX_OBSERVATIONS:
        return []
    rows = []
    for index, gpu in enumerate(observations, 1):
        if (type(gpu) is not dict or type(gpu.get("sources")) is not dict
                or gpu["sources"].get("vram") != NVML):
            continue
        memory = nvml_memory_values(gpu.get("vram"))
        if memory is None:
            continue
        rows.append({
            **memory, "target": f"gpu.observation.{index}", "unit": "B", "source": NVML,
            "observed_at_ms": observed_at_ms, "time_basis": "snapshot_read_start",
            "identity_scope": "snapshot_only", "possible_duplicate": gpu.get("possibleDuplicate") is True,
            "memory_scope": "device_framebuffer", "used_includes_reserved": True,
            "free_is_application_budget": False,
        })
    return rows
