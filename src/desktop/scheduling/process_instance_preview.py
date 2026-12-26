"""Read-only preview for explicit process-workbench instances.

The private receipt is a staleness witness, not a write permission, file
fingerprint, or held native handle. No setter, elevation, fallback, or process
placement claim is provided here.
"""
from dataclasses import dataclass, field
import ctypes as C
import ntpath
import re
from threading import Lock
from time import monotonic
from uuid import uuid4

from core.scheduling import cpu_set_map, cpu_topology, process_default_cpu_sets as defaults
from core.scheduling import process_hard_affinity as affinity
from core.scheduling.cpu_selection_preview import preview_cpu_coordinates
from core.scheduling.process_metrics import (
    InstanceObservation, ApplicationObservation, PROCESS_QUERY_AND_WAIT, _WindowsMetrics, FILETIME, _ft_to_int,
)
from core.scheduling.scheduling_presets import topology_key
from desktop.scheduling import local_manual_cpu_sets as sets
from desktop.scheduling.process_instance_observation import ProcessInstanceObserver

_MAX_TARGETS = 32
_TTL = 20
_MAX_RECEIPTS = 16
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


class _CleanupUnconfirmed(OSError):
    pass


@dataclass(frozen=True)
class OriginalSettings:
    topology: str
    mask: int
    mapping: tuple
    ids: tuple
    eligible: frozenset


@dataclass(frozen=True)
class _Target:
    index: int
    identity: InstanceObservation = field(repr=False)
    settings: OriginalSettings
    request: tuple


@dataclass(frozen=True)
class _Receipt:
    deadline: float
    topology: str
    revision: str | None
    mode: str
    targets: tuple
    target_count: int


class _Native:
    """Borrow only query/synchronize access; reuse existing native read checks."""

    def __init__(self):
        self._api = _WindowsMetrics()
        self._observer = ProcessInstanceObserver()
        self._affinity = affinity._Windows()
        self._read_ids = defaults._windows_reader()
        kernel = self._api.kernel
        read = kernel.GetSystemCpuSetInformation
        read.restype = C.c_int32
        read.argtypes = [C.c_void_p, C.c_uint32, C.POINTER(C.c_uint32), C.c_void_p, C.c_uint32]
        self._read_sets = read

    def _records(self, handle):
        def query(buffer):
            capacity = 0 if buffer is None else len(buffer)
            output = None if buffer is None else (C.c_ubyte * capacity).from_buffer(buffer)
            size = C.c_uint32()
            ok = self._read_sets(output, capacity, C.byref(size), handle, 0)
            return bool(ok), 0 if ok else C.get_last_error(), size.value
        return cpu_set_map._collect_records(query)

    def _creation(self, handle, pid):
        # _WindowsMetrics binds GetProcessTimes to its own FILETIME class;
        # ctypes pointer types cannot be interchanged with wintypes.FILETIME.
        if self._api.pid(handle) != pid or self._api.wait(handle, 0) != 0x102:
            return None
        times = [FILETIME() for _ in range(4)]
        if not self._api.times(handle, *(C.byref(value) for value in times)):
            return None
        created = _ft_to_int(times[0])
        return created if created > 0 and self._api.wait(handle, 0) == 0x102 else None

    def _same(self, handle, expected):
        return (self._observer.valid()
                and self._creation(handle, expected.pid) == expected.creation
                and self._observer.target(handle, expected.pid, ntpath.basename(expected.application.path))
                == expected.application
                and self._creation(handle, expected.pid) == expected.creation)

    def read(self, expected):
        handle = self._api.open(PROCESS_QUERY_AND_WAIT, False, expected.pid)
        if not handle:
            return None
        try:
            if not self._same(handle, expected):
                return None
            state, eligible = sets._snapshot(handle, self._affinity, cpu_topology.get_cpu_topology,
                                             self._read_ids, self._records)
            if not self._same(handle, expected):
                return None
            return OriginalSettings(topology_key(state.topology)[0], state.mask, state.mapping,
                                    state.ids, eligible)
        finally:
            try:
                closed = self._api.close(handle)
            except Exception:
                closed = False
            if not closed:
                raise _CleanupUnconfirmed("process handle closure unconfirmed")


def _numbers(mask):
    return tuple(n for n in range(64) if mask & (1 << n))


def _selected(value):
    if (type(value) is not list or not 1 <= len(value) <= 64
            or any(type(n) is not int or not 0 <= n < 64 for n in value)
            or len(set(value)) != len(value)):
        raise ValueError("invalid selection")
    return tuple(sorted(value))


def _valid_target(value):
    return (type(value) is dict and set(value) == {"operation_token", "snapshot_version"}
            and all(type(value[key]) is str and _HEX32.fullmatch(value[key]) for key in value))


def _valid_identity(value):
    return (type(value) is InstanceObservation and type(value.pid) is int and value.pid > 4
            and type(value.creation) is int and value.creation > 0
            and type(value.application) is ApplicationObservation)


def _row(settings, mode, requested, active):
    """Return original logical coordinates and reason, never native IDs or path."""
    if (type(settings) is not OriginalSettings or type(settings.mask) is not int
            or settings.mask <= 0 or settings.mask & ~sum(1 << n for n in active)):
        raise ValueError("invalid mask")
    by_number = dict(settings.mapping)
    if (len(settings.mapping) != len(active) or set(by_number) != set(active)
            or len(set(by_number.values())) != len(active)
            or any(type(key) is not int or not 0 <= key <= 0xFFFFFFFF for key in by_number.values())
            or not set(settings.ids) <= settings.eligible <= set(by_number.values())):
        raise ValueError("invalid mapping")
    current_mask = _numbers(settings.mask)
    current_defaults = tuple(n for n in active if by_number[n] in settings.ids)
    original = current_mask if mode == "affinity" else current_defaults
    if mode == "affinity":
        reason = ("other_mode_restriction" if current_defaults else
                  "outside_current_affinity" if not set(requested) <= set(current_mask) else None)
    else:
        reason = ("other_mode_restriction" if set(current_mask) != set(active) else
                  "cpu_set_unavailable" if not all(by_number[n] in settings.eligible for n in requested) else None)
    return original, reason


class ProcessInstancePreview:
    """A bounded local read service; no method invokes or admits a native write."""

    def __init__(self, *, lookup, read_topology=cpu_topology.get_cpu_topology,
                 group_revision=lambda: None, native=_Native, clock=monotonic):
        self._lookup = lookup
        self._read_topology = read_topology
        self._group_revision = group_revision
        self._native = native
        self._clock = clock
        self._lock = Lock()
        self._receipts = {}
        self._cleanup_unknown = False

    def _fresh_topology(self, expected, requested):
        fresh = self._read_topology()
        key, active = topology_key(fresh)
        if key != expected:
            raise ValueError("topology changed")
        checked = preview_cpu_coordinates(fresh, [[0, n] for n in requested], read=self._read_topology)
        if checked["status"] != "verified":
            raise ValueError("selection unavailable")
        return tuple(active)

    def _revision_matches(self, expected):
        return expected is None or self._group_revision() == expected

    @staticmethod
    def _blocked(reason):
        return {"status": "blocked", "reason": reason, "preview_token": None, "targets": [],
                "write_available": False}

    def preview(self, targets, mode, selected, topology, *, revision=None, allowed=lambda: False):
        """Read an explicit frozen list; scope admission belongs to the local caller."""
        with self._lock:
            return self._preview(targets, mode, selected, topology, revision, allowed)

    def _preview(self, targets, mode, selected, topology, revision, allowed):
        now = self._clock()
        self._receipts = {key: receipt for key, receipt in self._receipts.items() if receipt.deadline > now}
        if self._cleanup_unknown:
            return self._blocked("cleanup_unconfirmed")
        if (type(mode) is not str or mode not in ("affinity", "cpu_sets")
                or type(topology) is not str or not _HEX64.fullmatch(topology)
                or (revision is not None and (type(revision) is not str
                     or revision != "missing" and not _HEX64.fullmatch(revision)))
                or type(targets) is not list or not 1 <= len(targets) <= _MAX_TARGETS
                or not all(_valid_target(target) for target in targets)):
            return self._blocked("invalid_request")
        try:
            try:
                requested = _selected(selected)
            except ValueError:
                return self._blocked("invalid_request")
            refs = tuple((row["operation_token"], row["snapshot_version"]) for row in targets)
            if len(set(refs)) != len(refs):
                return self._blocked("duplicate_target")
            if allowed() is not True:
                return self._blocked("local_scope_required")
            if not self._revision_matches(revision):
                return self._blocked("group_changed")
            try:
                active = self._fresh_topology(topology, requested)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                return self._blocked("topology_changed_or_unavailable")
            identities = tuple(self._lookup(*ref) for ref in refs)
            exact = tuple(i for i in identities if _valid_identity(i))
            if len({(i.pid, i.creation) for i in exact}) != len(exact):
                return self._blocked("duplicate_target")
            try:
                port = self._native()
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                return self._blocked("native_read_unavailable")

            rows, ready = [], []
            for ref, identity in zip(refs, identities):
                if allowed() is not True:
                    return self._blocked("local_scope_required")
                row = {"index": len(rows), "pid": None, "creation_time": None, "name": None,
                       "status": "skipped", "reason": "instance_unavailable", "original": None,
                       "requested": list(requested)}
                rows.append(row)
                if not _valid_identity(identity):
                    continue
                row.update(pid=identity.pid, creation_time=str(identity.creation),
                           name=ntpath.basename(identity.application.path))
                try:
                    settings = port.read(identity)
                    if settings is None or self._lookup(*ref) != identity:
                        continue
                    if settings.topology != topology:
                        return self._blocked("topology_changed_or_unavailable")
                    original, reason = _row(settings, mode, requested, active)
                except _CleanupUnconfirmed:
                    raise
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError, C.ArgumentError):
                    row["reason"] = "original_unavailable"
                    continue
                row.update(original=list(original), reason=reason)
                if reason is not None:
                    continue
                row["status"] = "unchanged" if original == requested else "previewed"
                ready.append(_Target(row["index"], identity, settings, requested))

            if allowed() is not True:
                return self._blocked("local_scope_required")
            if not self._revision_matches(revision):
                return self._blocked("group_changed")
            try:
                self._fresh_topology(topology, requested)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                return self._blocked("topology_changed_or_unavailable")
            # A later process exit or PID reuse discovered during this read
            # invalidates only that row. Refresh of unchanged identity leaves
            # the sampler's still-live short-lived observation intact.
            retained = []
            for target in ready:
                if self._lookup(*refs[target.index]) != target.identity:
                    rows[target.index].update(status="skipped", reason="instance_unavailable", original=None)
                else:
                    retained.append(target)
            ready = retained
            if self._clock() >= now + _TTL:
                return self._blocked("preview_expired")
            if not ready:
                return {"status": "unverified", "reason": "no_verified_targets", "mode": mode,
                        "preview_token": None, "targets": rows, "write_available": False}
            if len(self._receipts) >= _MAX_RECEIPTS:
                return self._blocked("preview_limit")
            token = uuid4().hex
            self._receipts[token] = _Receipt(now + _TTL, topology, revision, mode, tuple(ready), len(rows))
            return {"status": "ready" if len(ready) == len(rows) else "partial",
                    "reason": None, "mode": mode, "preview_token": token, "targets": rows,
                    "write_available": False}
        except _CleanupUnconfirmed:
            self._cleanup_unknown = True
            self._receipts.clear()
            return self._blocked("cleanup_unconfirmed")
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError, C.ArgumentError):
            return self._blocked("preview_unavailable")

    def _receipt(self, token):
        """Private witness only. A writer still needs local confirmation and fresh held proof."""
        with self._lock:
            receipt = self._receipts.get(token) if type(token) is str else None
            if receipt is not None and receipt.deadline > self._clock() and not self._cleanup_unknown:
                return receipt
            return None

    def clear(self):
        with self._lock:
            self._receipts.clear()
