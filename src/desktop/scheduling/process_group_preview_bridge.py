"""Local workbench view and revision-bound, exact-target preview adapter."""
from dataclasses import dataclass, field
import re
from threading import Lock
from time import monotonic
from uuid import uuid4

from core.scheduling.cpu_architecture import _get_cpu_architecture_with_topology
from core.scheduling.scheduling_presets import topology_key
from desktop.scheduling.process_instance_preview import ProcessInstancePreview

_GROUP = re.compile(r"[A-Za-z0-9_-]{1,64}")
_REF = re.compile(r"[0-9a-f]{32}")
_HASH = re.compile(r"[0-9a-f]{64}")
_INSTANCE = re.compile(r"[1-9][0-9]{0,9}:[1-9][0-9]{0,19}")
_MAX_TARGETS = 32
_MAX_VISIBLE = 8192
_VIEW_TTL = 60
_RECEIPT_LIMIT = 16
_FIELDS = {"purpose", "group_id", "targets", "mode", "cores", "snapshot_id",
           "revision", "session_revision", "visible_instance_keys"}


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _blocked(reason):
    return {"status": "blocked", "reason": reason, "preview_token": None, "targets": [],
            "write_available": False}


def _validate(request):
    if type(request) is not dict or set(request) != _FIELDS:
        return False
    group = request["group_id"]
    targets, visible, cores = request["targets"], request["visible_instance_keys"], request["cores"]
    if (request["purpose"] not in ("selected", "whole_group")
            or (group is not None and (not _matches(group, _GROUP) or group.casefold() == "all"))
            or (request["purpose"] == "whole_group" and group is None)
            or request["mode"] not in ("affinity", "cpuset")
            or not _matches(request["snapshot_id"], _HASH)
            or (request["revision"] != "missing" and not _matches(request["revision"], _HASH))
            or not _matches(request["session_revision"], _REF)
            or type(cores) is not list or not 1 <= len(cores) <= 64
            or any(type(n) is not int or not 0 <= n < 64 for n in cores)
            or len(set(cores)) != len(cores)
            or type(targets) is not list or not 1 <= len(targets) <= _MAX_TARGETS
            or type(visible) is not list or len(visible) > _MAX_VISIBLE
            or any(not _matches(key, _INSTANCE) for key in visible)
            or len(set(visible)) != len(visible)):
        return False
    fields = {"operation_token", "snapshot_version", "instance_key"}
    if any(type(row) is not dict or set(row) != fields
           or not _matches(row["operation_token"], _REF)
           or not _matches(row["snapshot_version"], _REF)
           or not _matches(row["instance_key"], _INSTANCE) for row in targets):
        return False
    return len({row["instance_key"] for row in targets}) == len(targets)


@dataclass(frozen=True)
class _View:
    token: str
    service: ProcessInstancePreview
    sampler: object
    deadline: float
    receipts: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class _BridgeReceipt:
    # Bound to scope + exact requested keys, including unavailable targets.
    # A witness is not permission; a future native writer must revalidate.
    purpose: str
    group_id: str | None
    revision: str
    session_revision: str
    snapshot_id: str
    keys: tuple
    hidden_count: int
    core: object = field(repr=False)


class ProcessGroupPreviewBridge:
    """The server owns route tokens and fences reads at native scope changes.

    A native visibility event revokes the view without blocking behind reads.
    The route-close hook is mandatory for renderer navigation. No method
    invokes a writer or uses preview receipts as an authorization.
    """

    def __init__(self, *, visible, sampler, store,
                 read_architecture=_get_cpu_architecture_with_topology,
                 make_preview=ProcessInstancePreview, clock=monotonic):
        self._visible = visible
        self._sampler = sampler
        self._store = store
        self._read_architecture = read_architecture
        self._make_preview = make_preview
        self._clock = clock
        self._lock = Lock()
        self._view = None

    def open(self):
        with self._lock:
            self._view = None
            if self._visible() is not True:
                return _blocked("local_scope_required")
            sampler = self._sampler()
            if sampler is None:
                return _blocked("instance_snapshot_unavailable")
            view = _View(uuid4().hex, self._make_preview(
                lookup=sampler._observed_instance,
                group_revision=lambda: self._store().current_revision()), sampler, self._clock() + _VIEW_TTL)
            self._view = view
            return {"status": "ready", "view": view.token}

    def close(self, token=None):
        with self._lock:
            if token is None or (self._view is not None and type(token) is str and token == self._view.token):
                self._view = None
        return {"status": "closed"}

    def _allowed(self, view):
        with self._lock:
            return self._view is view and self._clock() < view.deadline and self._visible() is True

    def _membership(self, request, sampler):
        store = self._store()
        live = sampler._current_observed_instances()
        store.refresh_members(live)
        current = store.load()
        if (current.get("status") not in ("ready", "missing")
                or current.get("revision") != request["revision"]
                or current.get("session_revision") != request["session_revision"]):
            return None, "configuration_or_members_changed"
        group = request["group_id"]
        keys = {row["instance_key"] for row in request["targets"]}
        if group is not None:
            if group not in {row["id"] for row in current["groups"]}:
                return None, "unknown_group"
            members = {key for key, group_id in current["members"].items() if group_id == group}
            if (request["purpose"] == "whole_group" and keys != members
                    or request["purpose"] == "selected" and not keys <= members):
                return None, "target_scope_changed"
        return keys, None

    def _topology(self, request):
        arch, raw = self._read_architecture()
        if (arch.get("status") != "available" or arch.get("selection_scope") != "group0"
                or arch.get("snapshot_id") != request["snapshot_id"]):
            return None
        key, active = topology_key(raw)
        return key if set(request["cores"]) <= set(active) else None

    def preview(self, token, request):
        with self._lock:
            view = self._view
        if view is None or type(token) is not str or token != view.token or not self._allowed(view):
            return _blocked("local_scope_required")
        if not _validate(request):
            return _blocked("invalid_request")
        try:
            keys, reason = self._membership(request, view.sampler)
            if reason:
                return _blocked(reason)
            # A renderer key is a display assertion, not authority. A stale
            # opaque token is passed to the service as an unavailable row; a
            # token resolving to a *different* instance is a malformed scope.
            explicit = []
            for row in request["targets"]:
                identity = view.sampler._observed_instance(row["operation_token"], row["snapshot_version"])
                if identity is not None and row["instance_key"] != f"{identity.pid}:{identity.creation}":
                    return _blocked("target_scope_changed")
                explicit.append({key: row[key] for key in ("operation_token", "snapshot_version")})
            topology = self._topology(request)
            if topology is None:
                return _blocked("topology_changed_or_unavailable")
            mode = "cpu_sets" if request["mode"] == "cpuset" else "affinity"
            result = view.service.preview(explicit, mode, request["cores"], topology,
                                          revision=request["revision"], allowed=lambda: self._allowed(view))
            if not self._allowed(view):
                return _blocked("local_scope_required")
            if self._topology(request) != topology:
                # Keep this view's prior receipts out of future consideration.
                self.close(token)
                return _blocked("topology_changed_or_unavailable")
            # Native/catalog topology can be a slow read. Recheck shared
            # group revision and all transient membership *after* it, then
            # verify native scope again before exposing any receipt.
            _, reason = self._membership(request, view.sampler)
            if reason:
                self.close(token)
                return _blocked(reason)
            if not self._allowed(view):
                return _blocked("local_scope_required")
            # Visibility keys are renderer filter evidence only. Counts never
            # limit the server-frozen whole-group list or expand selected rows.
            hidden = len(keys - set(request["visible_instance_keys"]))
            result.update(purpose=request["purpose"], group_id=request["group_id"],
                          target_count=len(keys), hidden_count=hidden)
            preview_token = result.get("preview_token")
            if preview_token is not None:
                core = view.service._receipt(preview_token)
                if core is None:
                    return _blocked("preview_expired")
                witness = _BridgeReceipt(request["purpose"], request["group_id"], request["revision"],
                    request["session_revision"], request["snapshot_id"],
                    tuple(row["instance_key"] for row in request["targets"]), hidden, core)
                with self._lock:
                    if self._view is not view or self._clock() >= view.deadline or self._visible() is not True:
                        return _blocked("local_scope_required")
                    now = self._clock()
                    expired = [key for key, value in view.receipts.items() if value.core.deadline <= now]
                    for key in expired:
                        view.receipts.pop(key, None)
                    if len(view.receipts) >= _RECEIPT_LIMIT:
                        return _blocked("preview_limit")
                    view.receipts[preview_token] = witness
            return result
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return _blocked("preview_unavailable")

    def _view_current(self, token):
        with self._lock:
            view = self._view
            return (view is not None and type(token) is str and token == view.token
                    and self._clock() < view.deadline and self._visible() is True)

    def _receipt(self, view_token, preview_token):
        """Private frozen preview evidence, not an authorization or write entry."""
        with self._lock:
            view = self._view
            if (view is None or type(view_token) is not str or view_token != view.token
                    or not _matches(preview_token, _REF)
                    or self._clock() >= view.deadline or self._visible() is not True):
                return None
            witness = view.receipts.get(preview_token)
            if witness is None or self._clock() >= witness.core.deadline:
                return None
            return witness
