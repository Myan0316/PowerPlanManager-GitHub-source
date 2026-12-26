"""Read-only evidence projections. No desktop controller or client transport."""

from collections.abc import Mapping
from dataclasses import dataclass
import os
import threading
import time

from core.monitoring.gpu_observations import NVML, PDH_GPU_ENGINE
from core.monitoring.monitor_metrics import project_sample
from core.power.plan_review import review_snapshot
from core.power.read_power_settings import project
from core.common.validation import resolve_guid


QUERY_NAMES = ("get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings",
               "review_plan", "explain_setting", "preview_preset", "propose_preset", "get_cpu_topology",
               "preview_app_rules", "preview_cpu_policy")
_STATIC_QUERIES = ("get_capabilities", "explain_setting")


@dataclass(frozen=True)
class PlanInventory:
    rows: tuple
    complete: bool


def _local_inventory():
    # Import the Windows-specific modules only when doing an actual local read.
    from core.power import power_plans

    try:
        return PlanInventory(tuple(power_plans.list_plans()), True)
    except power_plans.PlanListError as error:
        return PlanInventory(tuple(error.plans), False)


def _local_power_settings(plan_id):
    from core.power.settings import snapshot

    return snapshot(plan_id)


# Long-lived stdio clients can perform multiple independent one-shot reads.
# Retain the only Monitor owner across requests if native close fails; never
# instantiate another provider while this previous release is unconfirmed.
_local_sample_lock = threading.Lock()
_pending_local_monitor = None


class _LocalSampleUnavailable(RuntimeError):
    """Only fixed reasons are emitted; do not expose native provider errors."""


def _close_local_monitor():
    global _pending_local_monitor
    if _pending_local_monitor is not None:
        try:
            # Monitor.close returns None only on acknowledged release; an
            # unresolved native provider is retained by Monitor on failure.
            if _pending_local_monitor.close() is not None:
                raise RuntimeError("Unexpected monitor close result")
        except Exception:
            raise _LocalSampleUnavailable("provider_release_pending") from None
        _pending_local_monitor = None


def _local_sample():
    global _pending_local_monitor
    if not _local_sample_lock.acquire(blocking=False):
        raise _LocalSampleUnavailable("sensor_sample_busy")
    try:
        # Retry only the exact previous Monitor's cleanup, under the same
        # process-local lock; a failed retry aborts before any new sample.
        _close_local_monitor()
        from core.monitoring.hardware import Monitor

        _pending_local_monitor = Monitor()
        try:
            return _pending_local_monitor.sample()
        finally:
            # Do not emit even a successful sample unless cleanup succeeded.
            _close_local_monitor()
    finally:
        _local_sample_lock.release()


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
            "gpu_sensor_source_candidates": [PDH_GPU_ENGINE, NVML] if self._supported else [],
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

    def read_rule_preview_inventory(self):
        """Read one complete plan inventory; strip everything but ID and flag."""
        if not self._supported:
            return None
        try:
            data = self._read_inventory()
            if not isinstance(data, PlanInventory) or data.complete is not True:
                return None
            rows = tuple({"id": resolve_guid(row["id"]), "active": row["active"]} for row in data.rows)
            if (len({row["id"] for row in rows}) != len(rows)
                    or any(type(row["active"]) is not bool for row in rows)
                    or sum(row["active"] for row in rows) != 1):
                return None
            return rows
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            return None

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

    def get_cpu_topology(self):
        # One on-demand OS read. The collector validates the complete snapshot
        # and owns platform/architecture checks and unavailable result shapes.
        from core.scheduling.cpu_topology import get_cpu_topology

        return get_cpu_topology()

    def get_sensor_snapshot(self):
        def result(status, reason, observed_at=None, metrics=()):
            return {"status": status, "reason": reason, "observed_at_ms": observed_at,
                    "metrics": list(metrics)}

        if not self._supported:
            return result("unavailable", "unsupported_platform")
        try:
            data = self._read_sample()
            now = self._clock()
        except _LocalSampleUnavailable as error:
            reason = str(error)
            return result("unavailable", reason if reason in ("provider_release_pending", "sensor_sample_busy")
                          else "read_failed")
        except PermissionError:
            return result("unavailable", "permission_denied")
        except (AttributeError, OSError, RuntimeError, ValueError):
            return result("unavailable", "read_failed")
        return project_sample(data, now)
