"""First read-only query slice. No desktop controller or client transport."""

from collections.abc import Mapping
from dataclasses import dataclass
import math
import os
import time

from core.plan_review import review_snapshot
from core.read_power_settings import project
from core.validation import resolve_guid


QUERY_NAMES = ("get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings",
               "review_plan", "explain_setting", "preview_preset", "propose_preset")
_STATIC_QUERIES = ("get_capabilities", "explain_setting")
_MAX_SAMPLE_AGE_MS = 5000

# These outputs are deliberately allowlisted. Do not add plan names, process
# data, device IDs or a raw provider error to something clients may consume.
_METRICS = (
    ("cpu", "utilization", "cpu.total", "%", "windows.system_times", 0, 100),
    ("mean", "mean_frequency", "cpu.total", "GHz", "windows.processor_frequency", 0, None),
    ("peak", "peak_frequency", "cpu.total", "GHz", "windows.processor_frequency", 0, None),
    ("battery", "charge", "battery", "%", "windows.power_status", 0, 100),
    ("thermal", "temperature", "system.thermal_zone", "°C", "windows.thermal_zone", None, None),
)


@dataclass(frozen=True)
class PlanInventory:
    rows: tuple
    complete: bool


def _local_inventory():
    # Import the Windows-specific modules only when doing an actual local read.
    from core import power_plans

    try:
        return PlanInventory(tuple(power_plans.list_plans()), True)
    except power_plans.PlanListError as error:
        return PlanInventory(tuple(error.plans), False)


def _local_power_settings(plan_id):
    from core.settings import snapshot

    return snapshot(plan_id)


def _local_sample():
    from core.hardware import Monitor

    monitor = Monitor()
    try:
        return monitor.sample()
    finally:
        monitor.close()


def _clock_ms():
    return time.time_ns() // 1_000_000


def _timestamp(value):
    return type(value) is int and value >= 0


class ReadOnlyQueries:
    """Project OS evidence without reconciling writes or starting a poller."""

    def __init__(self, *, read_inventory=_local_inventory, read_sample=_local_sample,
                 read_power_settings=_local_power_settings, clock=_clock_ms, supported=None):
        self._read_inventory = read_inventory
        self._read_sample = read_sample
        self._read_power_settings = read_power_settings
        self._clock = clock
        self._supported = os.name == "nt" if supported is None else supported

    def get_capabilities(self):
        return {
            "schema_version": 1,
            "permission": "read_only",
            "external_access": "not_enabled",
            "queries": {
                name: {"available": name in _STATIC_QUERIES or self._supported,
                       "reason": None if name in _STATIC_QUERIES or self._supported
                       else "unsupported_platform"}
                for name in QUERY_NAMES
            },
            "sensor_provider": "windows_builtin" if self._supported else None,
            "sensor_scope": "single_sample",
            "history_dependent_metrics": ["cpu.utilization", "system.thermal_zone.temperature"],
            "enhanced_monitoring": False,
        }

    def get_power_state(self):
        def result(status, reason, count=None, active=None, observed_at=None):
            return {
                "status": status, "reason": reason, "source": "windows.power_plans",
                "complete": status == "available", "plan_count": count,
                "active_plan_id": active, "observed_at_ms": observed_at,
                "rule_state": {"status": "unavailable", "reason": "desktop_session_not_connected"},
                "restore_strategy": None,
            }

        if not self._supported:
            return result("unavailable", "unsupported_platform")
        try:
            data = self._read_inventory()
            if not isinstance(data, PlanInventory) or type(data.complete) is not bool:
                return result("unavailable", "invalid_inventory")
            observed_at = self._clock()
            if not _timestamp(observed_at):
                return result("unavailable", "invalid_observation_time")
            if not data.complete:
                return result("partial", "incomplete_inventory", len(data.rows), observed_at=observed_at)
            ids = [resolve_guid(row["id"]) for row in data.rows]
            if any(type(row["active"]) is not bool for row in data.rows):
                return result("partial", "unverified_active_plan", len(ids), observed_at=observed_at)
            active = [identifier for identifier, row in zip(ids, data.rows) if row["active"]]
            if len(active) != 1 or len(set(ids)) != len(ids):
                return result("partial", "unverified_active_plan", len(ids), observed_at=observed_at)
            return result("available", None, len(ids), active[0], observed_at)
        except PermissionError:
            return result("unavailable", "permission_denied")
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            return result("unavailable", "read_failed")

    def _verify_base(self, plan_id):
        data = self._read_inventory()
        if not isinstance(data, PlanInventory) or data.complete is not True:
            return "incomplete_inventory"
        ids = [resolve_guid(row["id"]) for row in data.rows]
        if len(set(ids)) != len(ids):
            return "ambiguous_inventory"
        return None if plan_id in ids else "plan_not_found"

    def list_power_settings(self, base_plan_id=None):
        scope = "active_plan_allowlist" if base_plan_id is None else "selected_plan_allowlist"

        def result(status, reason, plan_id=None, observed_at=None, rows=(), omitted=0):
            return {"status": status, "reason": reason, "source": "windows.powercfg.query",
                    "scope": scope, "plan_id": plan_id,
                    "observed_at_ms": observed_at, "settings": list(rows), "omitted_count": omitted}

        try:
            plan_id = resolve_guid(base_plan_id) if base_plan_id is not None else None
        except ValueError:
            return result("unavailable", "invalid_plan_id")
        if not self._supported:
            return result("unavailable", "unsupported_platform")
        try:
            if base_plan_id is None:
                before = self.get_power_state()
                if not before["complete"]:
                    return result("unavailable", before["reason"])
                plan_id = before["active_plan_id"]
            else:
                problem = self._verify_base(plan_id)
                if problem:
                    return result("unavailable", problem)
            evidence = self._read_power_settings(plan_id)
            observed_at = self._clock()
            if not _timestamp(observed_at):
                return result("unavailable", "invalid_observation_time")
            if (not isinstance(evidence, Mapping) or evidence.get("PlanId") != plan_id
                    or evidence.get("SettingsError") != "" or not isinstance(evidence.get("Settings"), list)):
                return result("unavailable", "unverified_settings")
            projected = project(evidence["Settings"])
            if projected is None:
                return result("unavailable", "unverified_settings")
            if base_plan_id is None:
                after = self.get_power_state()
                if not after["complete"] or after["active_plan_id"] != plan_id:
                    return result("unavailable", "active_plan_changed_or_unverified")
            elif self._verify_base(plan_id):
                return result("unavailable", "selected_plan_disappeared_or_unverified")
        except PermissionError:
            return result("unavailable", "permission_denied")
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            return result("unavailable", "read_failed")
        rows, omitted = projected
        verified = sum(row["value_status"] == "available" for row in rows)
        status = "available" if verified and verified == len(rows) else "partial" if verified else "unavailable"
        reason = {"available": None, "partial": "some_values_unverified", "unavailable": "no_verified_values"}[status]
        return result(status, reason, plan_id, observed_at, rows, omitted)

    def review_plan(self, base_plan_id=None):
        return review_snapshot(self.list_power_settings(base_plan_id))

    def get_sensor_snapshot(self):
        def result(status, reason, observed_at=None, metrics=()):
            return {"status": status, "reason": reason, "observed_at_ms": observed_at,
                    "metrics": list(metrics)}

        if not self._supported:
            return result("unavailable", "unsupported_platform")
        try:
            data = self._read_sample()
            now = self._clock()
        except PermissionError:
            return result("unavailable", "permission_denied")
        except (AttributeError, OSError, RuntimeError, ValueError):
            return result("unavailable", "read_failed")
        if not isinstance(data, Mapping):
            return result("unavailable", "invalid_sample")
        observed_at = data.get("sampledAt")
        if not _timestamp(now) or not _timestamp(observed_at) or observed_at > now:
            return result("unavailable", "invalid_sample_time")
        if now - observed_at > _MAX_SAMPLE_AGE_MS:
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
        has_metrics = any(row["status"] == "available" for row in rows)
        return result("available" if has_metrics else "unavailable",
                      None if has_metrics else "no_valid_metrics", observed_at, rows)
