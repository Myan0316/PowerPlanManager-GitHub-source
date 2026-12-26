"""False-gated local workbench transaction route; no external Agent entry."""
from threading import Lock

from core.scheduling.cpu_architecture import _get_cpu_architecture_with_topology
from core.scheduling.scheduling_presets import topology_key
from desktop.scheduling.process_instance_native_provider import NativeProcessInstanceProvider, MAX_NATIVE_TARGETS
from desktop.scheduling.process_instance_preview import _Native as ReadNative
from desktop.rules.rule_runtime_ports import DesktopWriterLease
from desktop.scheduling.process_instance_transaction import (
    ContextWitness, WriteScope, ProcessInstanceTransactions, _released,
)


def _blocked(reason):
    return ProcessInstanceTransactions._blocked(reason)


def any_mode_released():
    return _released("affinity") or _released("cpu_sets")


def mode_available(api, mode):
    # Positive availability only after independent mode admission. The final
    # provider must still acquire all leases and obtain native confirmation.
    if not _released(mode):
        return False
    try:
        lease = api._session_writer_lease
        return (type(lease) is DesktopWriterLease and lease.machine_wide is True
                and api._ready is True and api._closing is False and api._unknown_state is False
                and api._pending_recovery is None and not api._config_issue
                and not api._scheduling_policy_blocks_handoff() and not api._local_rule_requires_stop()
                and api._process_preview_visible() is True)
    except (AttributeError, OSError, RuntimeError, ValueError):
        return False


class ProcessInstanceWriteBridge:
    """Retain runtime undo records and bind each call to one visible preview view."""

    def __init__(self, api):
        self.api = api
        self._lock = Lock()
        self._active = None
        self._service = ProcessInstanceTransactions(provider=NativeProcessInstanceProvider(api, allowed=self._allowed),
                                                    current=self._current, allowed=self._allowed)

    def _allowed(self):
        active = self._active
        if active is None or not any_mode_released():
            return False
        view, token, witness = active
        preview = self.api._process_preview_bridge
        if self.api._process_preview_visible() is not True:
            return False
        if token is not None:
            return preview._receipt(view, token) is witness
        return preview._view_current(view) is True

    def _current(self):
        if not self._allowed():
            return None
        sampler = getattr(self.api, "_process_metrics_sampler", None)
        if sampler is None:
            return None
        arch, raw = _get_cpu_architecture_with_topology()
        if (arch.get("status") != "available" or arch.get("selection_scope") != "group0"
                or not isinstance(arch.get("snapshot_id"), str)):
            return None
        topology, _ = topology_key(raw)
        store = self.api._process_group_store()
        store.refresh_members(sampler._current_observed_instances())
        config = store.load()
        if config.get("status") not in ("missing", "ready") or not self._allowed():
            return None
        return ContextWitness(topology, arch["snapshot_id"], config["revision"], config["session_revision"],
                              tuple(sorted(config["members"].items())))

    def apply(self, view, preview_token):
        # A release-denied endpoint must not open a handle, read config,
        # consume a preview or request native confirmation.
        if not any_mode_released():
            return _blocked("read_only")
        if not self._lock.acquire(blocking=False):
            return _blocked("busy")
        try:
            witness = self.api._process_preview_bridge._receipt(view, preview_token)
            if witness is None:
                return _blocked("preview_changed_or_expired")
            if not mode_available(self.api, witness.core.mode):
                return _blocked("read_only")
            if not 1 <= witness.core.target_count <= MAX_NATIVE_TARGETS:
                return _blocked("target_limit")
            if len(witness.core.targets) != witness.core.target_count:
                return _blocked("preview_unverified_targets")
            self._active = view, preview_token, witness
            context = self._current()
            if (context is None or context.topology != witness.core.topology
                    or context.architecture != witness.snapshot_id or context.revision != witness.revision
                    or context.session_revision != witness.session_revision):
                return _blocked("preview_changed_or_expired")
            return self._service.apply(WriteScope(preview_token, witness.core, context, witness.purpose,
                                                  witness.group_id, witness.keys))
        except (AttributeError, OSError, RuntimeError, ValueError, TypeError, KeyError):
            return _blocked("local_scope_unavailable")
        finally:
            self._active = None
            self._lock.release()

    def read_restore_candidate(self, view, target):
        if not any_mode_released():
            return {"status": "blocked", "reason": "read_only", "write_available": False}
        if not self._lock.acquire(blocking=False):
            return {"status": "blocked", "reason": "busy", "write_available": False}
        try:
            if (type(target) is not dict or set(target) != {"operation_token", "snapshot_version"}
                    or self.api._process_preview_bridge._view_current(view) is not True):
                return {"status": "blocked", "reason": "invalid_instance", "write_available": False}
            sampler = getattr(self.api, "_process_metrics_sampler", None)
            expected = (sampler._observed_instance(target["operation_token"], target["snapshot_version"])
                        if sampler is not None else None)
            if expected is None:
                return {"status": "blocked", "reason": "instance_changed", "write_available": False}
            self._active = view, None, expected
            result = self._service.restore_candidate(expected, lambda identity: ReadNative().read(identity))
            if result.get("write_available") is True and not mode_available(self.api, result["mode"]):
                result.update(status="blocked", reason="read_only", write_available=False)
            return result
        except (AttributeError, OSError, RuntimeError, ValueError, TypeError, KeyError):
            return {"status": "blocked", "reason": "local_scope_unavailable", "write_available": False}
        finally:
            self._active = None
            self._lock.release()

    def recheck_unknown(self, view, target):
        """Read-only unresolved result; no write gate or retry authority granted."""
        blocked = {"status": "blocked", "reason": "unconfirmed_record_unavailable",
                   "write_available": False, "restore_available": False}
        if not self._lock.acquire(blocking=False):
            return {**blocked, "reason": "busy"}
        try:
            preview = self.api._process_preview_bridge
            if (type(target) is not dict or set(target) != {"operation_token", "snapshot_version"}
                    or preview._view_current(view) is not True
                    or self.api._process_preview_visible() is not True):
                return {**blocked, "reason": "local_scope_unavailable"}
            sampler = getattr(self.api, "_process_metrics_sampler", None)
            ref = target["operation_token"], target["snapshot_version"]
            expected = sampler._observed_instance(*ref) if sampler is not None else None
            if expected is None:
                return {**blocked, "reason": "instance_changed"}

            def visible():
                return (preview._view_current(view) is True and self.api._process_preview_visible() is True
                        and sampler._observed_instance(*ref) == expected)

            return self._service.recheck_unknown(expected, lambda identity: ReadNative().read(identity), visible)
        except (AttributeError, OSError, RuntimeError, ValueError, TypeError, KeyError):
            return {**blocked, "reason": "local_scope_unavailable"}
        finally:
            self._lock.release()

    def restore(self, view, target):
        if not any_mode_released():
            return _blocked("read_only")
        if not self._lock.acquire(blocking=False):
            return _blocked("busy")
        try:
            if (type(target) is not dict or set(target) != {"operation_token", "snapshot_version"}
                    or self.api._process_preview_bridge._view_current(view) is not True):
                return _blocked("invalid_instance")
            sampler = getattr(self.api, "_process_metrics_sampler", None)
            expected = (sampler._observed_instance(target["operation_token"], target["snapshot_version"])
                        if sampler is not None else None)
            if expected is None:
                return _blocked("instance_changed")
            self._active = view, None, expected
            if not self._allowed():
                return _blocked("local_scope_unavailable")
            return self._service.restore(expected)
        except (AttributeError, OSError, RuntimeError, ValueError, TypeError, KeyError):
            return _blocked("local_scope_unavailable")
        finally:
            self._active = None
            self._lock.release()
