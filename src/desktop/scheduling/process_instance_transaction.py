"""Release-gated transaction orchestration for the exact-instance workbench.

No renderer or production native factory is connected. An admitted native
adapter must hold the desktop writer lease and shared native round slot,
freeze process handles, and give local native confirmation. The existing
single-window writers' setter methods are reused; this module does not bind
any SetProcess* API or acquire write access independently.
"""
from dataclasses import dataclass, replace
from math import isfinite
from threading import Lock
from time import monotonic

from desktop.scheduling import local_manual_affinity as hard, local_manual_cpu_sets as soft
from desktop.scheduling import local_manual_priority as manual
from desktop.scheduling.process_instance_preview import _Receipt, OriginalSettings, _CleanupUnconfirmed, _numbers, _row
from core.scheduling.process_metrics import InstanceObservation
from core.scheduling.scheduling_presets import topology_key

_ENABLE_EXACT_INSTANCE_WRITE = False
_MAX_TARGETS = 32
_MAX_RECORDS = 512
_MAX_USED = 128


def _released(mode):
    return (_ENABLE_EXACT_INSTANCE_WRITE and not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
            and ((mode == "affinity" and hard._ENABLE_MANUAL_AFFINITY)
                 or (mode == "cpu_sets" and soft._ENABLE_MANUAL_CPU_SETS)))


@dataclass(frozen=True)
class ContextWitness:
    topology: str
    architecture: str
    revision: str
    session_revision: str
    members: tuple  # (instance key, group ID) pairs; not application basenames


@dataclass(frozen=True)
class WriteScope:
    token: str
    receipt: _Receipt
    context: ContextWitness
    purpose: str
    group_id: str | None
    instance_keys: tuple


@dataclass(frozen=True)
class _Record:
    identity: InstanceObservation
    mode: str
    architecture: str
    original: OriginalSettings
    last: OriginalSettings | None
    pending_requested: OriginalSettings | None = None
    unknown_reason: str | None = None


def _instance_key(identity):
    return f"{identity.pid}:{identity.creation}"


def _signature(settings):
    # Eligibility can change during normal CPU parking or after setting a
    # narrower mask. The actual restrictions, topology and mapping may not.
    return settings.topology, settings.mask, settings.mapping, settings.ids


def _logical(settings, mode):
    if settings is None:
        return None
    if mode == "affinity":
        return list(_numbers(settings.mask))
    return [number for number, set_id in settings.mapping if set_id in settings.ids]


def _active(settings):
    return tuple(number for number, _ in settings.mapping)


def _known(settings, topology):
    if type(settings) is not OriginalSettings or settings.topology != topology:
        return False
    active = _active(settings)
    if not active or tuple(sorted(set(active))) != active or any(type(n) is not int or not 0 <= n < 64 for n in active):
        return False
    try:
        _row(settings, "affinity", _numbers(settings.mask), active)
        return True
    except (TypeError, ValueError, KeyError):
        return False


def _desired(settings, mode, numbers):
    before, reason = _row(settings, mode, numbers, _active(settings))
    if reason is not None:
        return None, reason
    if tuple(before) == numbers:
        return settings, None
    if mode == "affinity":
        return replace(settings, mask=sum(1 << n for n in numbers)), None
    ids = dict(settings.mapping)
    return replace(settings, ids=tuple(sorted(ids[n] for n in numbers))), None


def _restore_desired(record, observed):
    original, last = record.original, record.last
    if (last is None or _signature(observed) != _signature(last)
            or observed.topology != original.topology or observed.mapping != original.mapping
            or not _known(original, observed.topology)):
        return None
    if record.mode == "affinity":
        if observed.ids or original.ids:
            return None
        return replace(observed, mask=original.mask)
    if observed.mask != original.mask or not set(original.ids) <= observed.eligible:
        return None
    return replace(observed, ids=original.ids)


class ExistingHeldWriter:
    """Bridge a future admitted existing held mode port into this coordinator.

    The factory must supply a combined, same-handle read of both modes and
    instance evidence (and must prove exact ordinary identity before handing
    over). Never use this wrapper to obtain a handle or authorize a write.
    """
    def __init__(self, port, identity, mode, read_full):
        wanted_type = hard._HeldAffinity if mode == "affinity" else soft._HeldSets if mode == "cpu_sets" else None
        if wanted_type is None or not isinstance(port, wanted_type):
            raise ValueError("wrong held mode")
        if getattr(port, "_identity", None) != (identity.pid, identity.creation):
            raise ValueError("wrong held instance")
        self.port, self.identity, self.mode, self.read_full = port, identity, mode, read_full
        self._closed = None

    def observe(self):
        before = self.port.observe()
        if before is None:
            return None
        read = self.read_full(self.port._handle, self.identity)
        after = self.port.observe()
        if after is None or before != after or type(read) is not OriginalSettings:
            return None
        if self.mode == "affinity" and (before[0] != read.mask or topology_key(before[2])[0] != read.topology):
            return None
        if self.mode == "cpu_sets" and (before.ids != read.ids or before.mask != read.mask
                                        or before.mapping != read.mapping
                                        or topology_key(before.topology)[0] != read.topology):
            return None
        return read

    def still_same(self):
        # Short native held-handle identity/caller fence, after the shared
        # source check. This supplements rather than replaces observe().
        return self.port.still_same() is True

    def _matches(self, value, requested):
        if self.mode == "affinity":
            return (value[0] == requested.mask and topology_key(value[2])[0] == requested.topology
                    and value[1] == sum(1 << n for n, _ in requested.mapping))
        return (value.ids == requested.ids and value.mask == requested.mask
                and value.mapping == requested.mapping and topology_key(value.topology)[0] == requested.topology)

    def dispatch(self, requested):
        # Ordinary apply is restriction-only (hard) or nonempty soft choice.
        # The first original can be dispatched only through restoration below.
        if not _released(self.mode):
            return False
        original, applied = self.port.original, self.port.applied
        if self.mode == "affinity" and not (0 < applied[0] < original[0] and not applied[0] & ~original[0]):
            return False
        if self.mode == "cpu_sets" and not applied.ids:
            return False
        return self._matches(applied, requested) and self.port.set_value(applied) is True

    def close(self):
        if self._closed is None:
            try:
                self._closed = self.port.close() is True
            except Exception:
                self._closed = False
        return self._closed


class ExistingHeldRestorer(ExistingHeldWriter):
    """Dedicated held-mode undo; may widen hard mask or clear original CPU Sets.

    A future factory must obtain a fresh exact-instance ordinary held port
    using the coordinator's private record, prove current == last and
    reconstruct the original/applied pair. Do not loosen _open_one/_request
    to accommodate restoration or accept a renderer-provided original.
    """

    def __init__(self, port, record, read_full):
        if type(record) is not _Record or record.last is None:
            raise ValueError("unverified restore record")
        super().__init__(port, record.identity, record.mode, read_full)
        if not self._matches(port.original, record.original) or not self._matches(port.applied, record.last):
            raise ValueError("wrong restoration evidence")
        self.record = record

    def dispatch(self, requested):
        if not _released(self.mode) or _signature(requested) != _signature(self.record.original):
            return False
        return (self._matches(self.port.original, requested)
                and self.port.set_value(self.port.original) is True)


class ProcessInstanceTransactions:
    """Private staged batch service. By default every operation is read-only.

    provider.lease() must hold the existing desktop writer lease AND shared
    native slot; provider.coordinate_lease() must hold the cooperating
    configuration/session mutation fence. Both remain held through handle
    acquisition, local confirmation, dispatch/readback and cleanup. Neither
    promises a Windows or external-application CAS.
    provider.open(identity, mode, observed, requested) returns an exact held
    apply port with observe/still_same/dispatch/close; no arbitrary PID from
    a renderer. provider.open_restore(record) returns a separate restore-only
    port from the private confirmed first-original/last pair.
    provider.confirm(mode, phase, rows) is explicit native confirmation of
    all frozen targets, showing PID and requested/original logical values.
    """
    def __init__(self, *, provider=None, current=None, allowed=lambda: False,
                 clock=monotonic, release=_released):
        self._provider, self._current, self._allowed = provider, current, allowed
        self._clock, self._release = clock, release
        self._lock = Lock()
        self._records, self._used = {}, {}
        self._cleanup_unknown = False

    def _live(self, mode, deadline):
        if self._allowed() is not True or self._release(mode) is not True:
            return False
        now = self._clock()
        return isfinite(now) and now < deadline

    def _guard(self, scope):
        if not self._live(scope.receipt.mode, scope.receipt.deadline):
            return False
        actual = self._current()
        if (type(actual) is not ContextWitness or actual != scope.context
                or not self._live(scope.receipt.mode, scope.receipt.deadline)):
            return False
        member_keys = {k for k, g in actual.members if g == scope.group_id}
        if scope.purpose == "whole_group":
            return scope.group_id is not None and set(scope.instance_keys) == member_keys
        return (scope.purpose == "selected"
                and (scope.group_id is None or set(scope.instance_keys) <= member_keys))

    def _restore_guard(self, record, deadline):
        if not self._live(record.mode, deadline):
            return False
        actual = self._current()
        # Deleting a saved group does not revoke undo for a confirmed exact
        # process. Hardware/topology and native local authority still must match.
        return (type(actual) is ContextWitness and actual.topology == record.original.topology
                and actual.architecture == record.architecture and self._live(record.mode, deadline))

    def _final_fence(self, port, mode, deadline):
        if port.still_same() is not True:
            return False
        # Held native identity is not the host's current visible authority.
        return self._live(mode, deadline)

    @staticmethod
    def _blocked(reason):
        return {"status": "blocked", "reason": reason, "targets": [],
                "counts": {"verified": 0, "unchanged": 0, "skipped": 0, "failed": 0, "unknown": 0}}

    @staticmethod
    def _result(rows):
        counts = {key: sum(row["status"] == key for row in rows)
                  for key in ("verified", "unchanged", "skipped", "failed", "unknown")}
        fulfilled = counts["verified"] + counts["unchanged"]
        status = ("verified" if rows and fulfilled == len(rows) else "partial" if fulfilled
                  else "unknown" if counts["unknown"] else "not_applied")
        return {"status": status, "reason": None if fulfilled else "no_verified_targets",
                "targets": rows, "counts": counts}

    def _available(self, mode):
        return (self._provider is not None and self._current is not None and not self._cleanup_unknown
                and self._release(mode) is True)

    def _cleanup(self, held, rows):
        for index, port in reversed(held):
            try:
                closed = port.close() is True
            except Exception:
                closed = False
            if not closed:
                self._cleanup_unknown = True
                # The setter may have completed, but authority/cleanup proof
                # is incomplete. Do not promise that this operation is safe.
                rows[index].update(status="unknown", reason="cleanup_unconfirmed")
                key = rows[index].get("instance_key")
                self._mark_record_unknown(key, "cleanup_unconfirmed")

    def _mark_record_unknown(self, key, reason):
        record = self._records.get(key)
        if record is not None:
            self._records[key] = replace(record, last=None, unknown_reason=reason,
                                         pending_requested=record.pending_requested or record.last)

    def apply(self, scope):
        if not self._lock.acquire(blocking=False):
            return self._blocked("busy")
        try:
            return self._apply(scope)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return self._blocked("preview_unavailable")
        finally:
            self._lock.release()

    def _apply(self, scope):
        if type(scope) is not WriteScope or type(scope.receipt) is not _Receipt:
            return self._blocked("invalid_preview")
        receipt = scope.receipt
        if not self._available(receipt.mode):
            return self._blocked("cleanup_unconfirmed" if self._cleanup_unknown else "read_only")
        now = self._clock()
        self._used = {token: deadline for token, deadline in self._used.items() if deadline > now}
        if (type(scope.token) is not str or scope.token in self._used or len(self._used) >= _MAX_USED
                or type(scope.context) is not ContextWitness or scope.context.topology != receipt.topology
                or scope.context.revision != receipt.revision or not self._guard(scope)
                or not 1 <= receipt.target_count <= _MAX_TARGETS
                or not 1 <= len(receipt.targets) <= receipt.target_count
                or len(scope.instance_keys) != receipt.target_count
                or len(set(scope.instance_keys)) != receipt.target_count
                or len({item.index for item in receipt.targets}) != len(receipt.targets)
                or any(type(item.index) is not int or not 0 <= item.index < receipt.target_count
                       or _instance_key(item.identity) != scope.instance_keys[item.index]
                       for item in receipt.targets)):
            return self._blocked("preview_changed_or_expired")
        # One private preview can never dispatch twice, including a cancelled
        # confirmation or an unknown write. Obtain a fresh preview instead.
        self._used[scope.token] = receipt.deadline
        rows = [{"index": i, "instance_key": key, "mode": receipt.mode, "status": "skipped",
                 "reason": "preview_unverified", "requested": list(receipt.targets[0].request),
                 "original": None, "readback": None}
                for i, key in enumerate(scope.instance_keys)]
        held, work, unchanged = [], [], []
        entered = False
        try:
            with self._provider.lease(), self._provider.coordinate_lease():
                entered = True
                try:
                    for target in receipt.targets:
                        row = rows[target.index]
                        key = _instance_key(target.identity)
                        row.update(pid=target.identity.pid, creation_time=str(target.identity.creation),
                                   requested=list(target.request), original=_logical(target.settings, receipt.mode))
                        if not self._guard(scope):
                            row["reason"] = "shared_context_changed"
                            continue
                        record = self._records.get(key)
                        if (record is not None and (record.identity != target.identity or record.mode != receipt.mode
                                                   or record.last is None)):
                            row["reason"] = "prior_result_unknown_or_mode_conflict"
                            continue
                        if record is None and len(self._records) + len(work) >= _MAX_RECORDS:
                            row["reason"] = "restore_record_limit"
                            continue
                        # A provisional port may only be opened for the exact
                        # reviewed settings, and must re-read both modes.
                        wanted, reason = _desired(target.settings, receipt.mode, target.request)
                        if wanted is None:
                            row["reason"] = reason
                            continue
                        if not _known(target.settings, receipt.topology):
                            row["reason"] = "original_unavailable"
                            continue
                        port = self._provider.open(target.identity, receipt.mode, target.settings, wanted)
                        if port is None:
                            row["reason"] = "instance_unavailable"
                            continue
                        held.append((target.index, port))
                        observed = port.observe()
                        if (port.identity != target.identity or not _known(observed, receipt.topology)
                                or _signature(observed) != _signature(target.settings)
                                or (record is not None and _signature(record.last) != _signature(observed))):
                            row["reason"] = "instance_or_original_changed"
                            continue
                        wanted, reason = _desired(observed, receipt.mode, target.request)
                        if wanted is None:
                            row["reason"] = reason
                            continue
                        if _signature(observed) == _signature(wanted):
                            row.update(status="unchanged", reason=None, readback=_logical(observed, receipt.mode))
                            unchanged.append((target, port, observed))
                            continue
                        row.update(status="skipped", reason="confirmation_required")
                        work.append((target, port, observed, wanted, record))
                    if work and self._guard(scope):
                        prompt = tuple({"pid": t.identity.pid, "creation_time": str(t.identity.creation),
                                        "name": t.identity.application.path, "original": _logical(before, receipt.mode),
                                        "requested": _logical(wanted, receipt.mode)}
                                       for t, _, before, wanted, _ in work)
                        decision = self._provider.confirm(receipt.mode, "apply", prompt)
                        if decision is True:
                            for target, port, before, wanted, record in work:
                                row = rows[target.index]
                                if not self._guard(scope):
                                    row["reason"] = "shared_context_changed"
                                    continue
                                live = port.observe()
                                if (not _known(live, receipt.topology) or _signature(live) != _signature(before)
                                        or _desired(live, receipt.mode, target.request)[0] is None):
                                    row["reason"] = "instance_or_original_changed"
                                    continue
                                if not self._guard(scope):
                                    row["reason"] = "shared_context_changed"
                                    continue
                                final = port.observe()
                                if (not _known(final, receipt.topology) or _signature(final) != _signature(before)
                                        or _desired(final, receipt.mode, target.request)[0] is None):
                                    row["reason"] = "instance_or_original_changed"
                                    continue
                                if not self._guard(scope):
                                    row["reason"] = "shared_context_changed"
                                    continue
                                if not self._final_fence(port, receipt.mode, receipt.deadline):
                                    row["reason"] = "instance_or_original_changed"
                                    continue
                                self._dispatch(row, target.identity, receipt.mode, scope.context.architecture,
                                               port, final, wanted, record)
                        else:
                            for target, *_ in work:
                                rows[target.index]["reason"] = "cancelled" if decision is False else "confirmation_unavailable"
                    for target, port, before in unchanged:
                        row = rows[target.index]
                        live = port.observe() if self._guard(scope) else None
                        if (not _known(live, receipt.topology) or _signature(live) != _signature(before)
                                or not self._guard(scope) or not self._final_fence(port, receipt.mode, receipt.deadline)):
                            row.update(status="skipped", reason="instance_or_original_changed", readback=None)
                finally:
                    self._cleanup(held, rows)
        except Exception:
            self._round_failed(rows, entered)
        return self._result(rows)

    def _round_failed(self, rows, entered):
        if entered:
            # A provider round/lease error after entering is not an orderly
            # release acknowledgement. Block any future native round.
            self._cleanup_unknown = True
        for row in rows:
            if entered and row["status"] in ("verified", "unknown"):
                row.update(status="unknown", reason="round_unconfirmed")
                key = row["instance_key"]
                self._mark_record_unknown(key, "round_unconfirmed")
            elif row["status"] in ("skipped", "unchanged"):
                row.update(status="skipped", reason="native_round_unavailable")

    def _dispatch(self, row, identity, mode, architecture, port, before, wanted, record, restoring=False):
        key = _instance_key(identity)
        first = before if record is None else record.original
        # Unknown is registered before the call: an exception could follow a
        # successful native mutation. No retry or restore is then authorized.
        self._records[key] = _Record(identity, mode, architecture, first, None, wanted, "write_unconfirmed")
        row.update(status="unknown", reason="write_unconfirmed")
        try:
            acknowledged = port.dispatch(wanted) is True
        except Exception:
            acknowledged = False
        try:
            observed = port.observe()
            if _known(observed, wanted.topology):
                row["readback"] = _logical(observed, mode)
                if acknowledged and _signature(observed) == _signature(wanted):
                    # Even a successful restoration keeps its record until
                    # the held handle and cooperating leases confirm cleanup.
                    self._records[key] = _Record(identity, mode, architecture, first, observed)
                    row.update(status="verified", reason=None)
        except Exception:
            pass

    def restore_candidate(self, identity, observe):
        """Read current exact instance and compare private first/last evidence."""
        fallback = {"status": "blocked", "reason": "restore_unavailable", "write_available": False}
        if type(identity) is not InstanceObservation or not self._lock.acquire(blocking=False):
            return fallback
        try:
            key = _instance_key(identity)
            record = self._records.get(key)
            if record is None or record.identity != identity or not self._available(record.mode):
                return fallback
            deadline = self._clock() + 10
            if not self._restore_guard(record, deadline):
                return fallback
            current = observe(identity)
            if not self._restore_guard(record, deadline):
                return fallback
            result = {**fallback, "mode": record.mode, "instance_key": key, "pid": identity.pid,
                      "creation_time": str(identity.creation), "first_original": _logical(record.original, record.mode),
                      "last_verified": _logical(record.last, record.mode),
                      "current": _logical(current, record.mode) if _known(current, record.original.topology) else None}
            if record.last is None:
                result.update(status="unknown", reason=record.unknown_reason or "write_unconfirmed")
            elif _known(current, record.original.topology) and _restore_desired(record, current) is not None:
                result.update(status="ready", reason=None, write_available=True)
            else:
                result.update(reason="instance_or_original_changed")
            return result
        except _CleanupUnconfirmed:
            self._cleanup_unknown = True
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
            return {**fallback, "reason": "cleanup_unconfirmed"}
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return fallback
        finally:
            self._lock.release()

    def recheck_unknown(self, identity, observe, visible):
        """Observe an unresolved exact instance without admitting or attributing a mutation.

        A coincident current value never proves that this tool caused it.
        Retain the first original and attempted value privately, leave last
        unset, and never authorize a retry or restore from this read.
        """
        fallback = {"status": "blocked", "reason": "unconfirmed_record_unavailable",
                    "write_available": False, "restore_available": False}
        if type(identity) is not InstanceObservation or not self._lock.acquire(blocking=False):
            return fallback
        try:
            if visible() is not True:
                return {**fallback, "reason": "local_scope_unavailable"}
            record = self._records.get(_instance_key(identity))
            if record is None or record.identity != identity or record.last is not None:
                return fallback
            result = {**fallback, "status": "unknown", "reason": record.unknown_reason or "write_unconfirmed",
                      "mode": record.mode, "instance_key": _instance_key(identity), "pid": identity.pid,
                      "creation_time": str(identity.creation), "first_original": _logical(record.original, record.mode),
                      "requested": _logical(record.pending_requested, record.mode),
                      "current": None, "current_status": "unavailable"}
            if self._cleanup_unknown or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
                # An uncertain handle/lease release must never be followed
                # by a new acquisition, even for a read-only query.
                return {**result, "current_status": "cleanup_unconfirmed"} if visible() is True else fallback
            deadline = self._clock() + 10
            try:
                current = observe(identity)
            except _CleanupUnconfirmed:
                self._cleanup_unknown = True
                manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                current = None
                result["current_status"] = "cleanup_unconfirmed"
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
                current = None
            if visible() is not True or self._clock() >= deadline:
                return {**fallback, "reason": "local_scope_unavailable"}
            if type(current) is OriginalSettings and current.topology != record.original.topology:
                result["current_status"] = "topology_changed"
            elif _known(current, record.original.topology):
                result.update(current=_logical(current, record.mode), current_status="available")
            return result
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return fallback
        finally:
            self._lock.release()

    def restore(self, identity):
        if not self._lock.acquire(blocking=False):
            return self._blocked("busy")
        try:
            return self._restore(identity)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return self._blocked("restore_unavailable")
        finally:
            self._lock.release()

    def _restore(self, identity):
        if type(identity) is not InstanceObservation:
            return self._blocked("invalid_instance")
        key = _instance_key(identity)
        record = self._records.get(key)
        if record is None or record.identity != identity or record.last is None:
            return self._blocked("restore_unavailable")
        if not self._available(record.mode):
            return self._blocked("read_only")
        rows = [{"index": 0, "instance_key": key, "pid": identity.pid, "creation_time": str(identity.creation),
                 "mode": record.mode, "status": "skipped", "reason": "restore_conflict",
                 "original": _logical(record.last, record.mode),
                 "requested": _logical(record.original, record.mode), "readback": None}]
        held = []
        deadline = self._clock() + 30
        entered = False
        try:
            with self._provider.lease(), self._provider.coordinate_lease():
                entered = True
                try:
                    self._restore_held(identity, record, rows, held, deadline)
                finally:
                    self._cleanup(held, rows)
        except Exception:
            self._round_failed(rows, entered)
        result = self._result(rows)
        if result["status"] == "verified":
            self._records.pop(key, None)
        return result

    def _restore_held(self, identity, record, rows, held, deadline):
        if not self._restore_guard(record, deadline):
            return
        port = self._provider.open_restore(record)
        if port is None:
            return
        held.append((0, port))
        observed = port.observe()
        wanted = (_restore_desired(record, observed) if port.identity == identity
                  and _known(observed, record.original.topology) else None)
        if wanted is None:
            return
        prompt = ({"pid": identity.pid, "creation_time": str(identity.creation),
                   "name": identity.application.path, "original": _logical(observed, record.mode),
                   "requested": _logical(wanted, record.mode)},)
        decision = self._provider.confirm(record.mode, "restore", prompt)
        if decision is not True:
            rows[0]["reason"] = "cancelled" if decision is False else "confirmation_unavailable"
            return
        if not self._restore_guard(record, deadline):
            return
        live = port.observe()
        desired = (_restore_desired(record, live) if _known(live, record.original.topology) else None)
        if desired is None or not self._restore_guard(record, deadline):
            return
        final = port.observe()
        desired = (_restore_desired(record, final) if _known(final, record.original.topology) else None)
        if (desired is not None and self._restore_guard(record, deadline)
                and self._final_fence(port, record.mode, deadline)):
            self._dispatch(rows[0], identity, record.mode, record.architecture, port,
                           final, desired, record, restoring=True)
