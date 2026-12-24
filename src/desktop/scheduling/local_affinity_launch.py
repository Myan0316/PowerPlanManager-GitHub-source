"""Detached controller for an explicitly confirmed local startup affinity.

There is no Windows adapter, route, launcher, elevation or CLI here. Only a
future trusted desktop adapter can supply a live, protected executable lease
and native consent. Matching supplied snapshots do not make CreateProcessW
atomic with file identity or prove that the target/adapter is trustworthy.
"""
from dataclasses import dataclass
import math
import re
from threading import Lock, Timer, get_ident
from time import monotonic
from typing import Protocol
from uuid import uuid4


_GUID_PATH = re.compile(r"\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\(.+)", re.I | re.ASCII)
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I | re.ASCII)
_U64_MAX = 0xFFFF_FFFF_FFFF_FFFF
_TTL = 45.0
_NOT_STARTED = "not_started"
_UNCONFIRMED = "launch_unconfirmed"
_VERIFIED = "started_initial_affinity_verified"


@dataclass(frozen=True)
class _Coordinate:
    group_id: int
    processor_number: int


@dataclass(frozen=True, repr=False)
class _TargetIdentity:
    # Supplied by the trusted adapter observing already-held native objects.
    canonical_path: str
    volume_serial: int
    file_id: bytes
    ancestor_ids: tuple[bytes, ...]


@dataclass(frozen=True, repr=False)
class _Lease:
    identity: _TargetIdentity
    held: object


@dataclass(frozen=True, repr=False)
class _Topology:
    # Complete active group-zero coordinates; a subset is not evidence.
    group_zero_processors: tuple[int, ...]


@dataclass(frozen=True, repr=False)
class _InitialProcessEvidence:
    pid: int
    creation_time: int
    group_id: int
    process_mask: int


class _Ports(Protocol):
    """Internal only. Never expose these methods as bridge/CLI operations."""

    def choose_protected_executable_natively(self) -> _Lease | None: ...
    def inspect_live_lease(self, lease: _Lease) -> _TargetIdentity | None: ...
    def active_single_group(self) -> _Topology | None: ...
    def native_consent(self, lease: _Lease, coordinate: _Coordinate) -> bool: ...
    def release(self, lease: _Lease) -> bool: ...

    def start_confirmed(self, lease: _Lease, coordinate: _Coordinate,
                        claim) -> _InitialProcessEvidence | None:
        """Before letting the target start, call claim() synchronously exactly once.

        If claim() is denied, do not dispatch. After a successful claim either
        return evidence from the held newly-created process or report unknown.
        Do not retry, reopen by PID, elevate, or terminate a user's application.
        """
        ...


@dataclass(frozen=True, repr=False)
class _Preview:
    token: str
    epoch: int
    deadline: float
    coordinate: _Coordinate
    topology: _Topology
    lease: _Lease
    name: str


@dataclass(repr=False)
class _Attempt:
    epoch: int
    preview: _Preview | None = None
    cancelled: bool = False
    claimed: bool = False
    timer: object = None


def _coordinate(raw):
    if type(raw) is not dict or set(raw) != {"group_id", "processor_number"}:
        return None
    group, number = raw["group_id"], raw["processor_number"]
    if type(group) is not int or group != 0 or type(number) is not int or not 0 <= number < 64:
        return None
    return _Coordinate(group, number)


def _name(identity):
    if (type(identity) is not _TargetIdentity or type(identity.canonical_path) is not str
            or not 0 < len(identity.canonical_path) < 4096
            or type(identity.volume_serial) is not int or not 0 < identity.volume_serial <= _U64_MAX
            or type(identity.ancestor_ids) is not tuple):
        return None
    # The source is still necessarily trusted; this only rejects malformed
    # observations and ensures that no raw target path becomes a UI field.
    match = _GUID_PATH.fullmatch(identity.canonical_path)
    if match is None:
        return None
    parts = match[1].split("\\")
    ids = identity.ancestor_ids + (identity.file_id,)
    if (not 2 <= len(parts) <= 24 or len(identity.ancestor_ids) != len(parts) or any(
            type(item) is not bytes or len(item) != 16 or not any(item) for item in ids)
            or len(set(ids)) != len(ids)):
        return None
    for part in parts:
        if (not 0 < len(part) <= 255 or part.endswith((" ", ".")) or any(
                not char.isprintable() or char in '<>:"/|?*' for char in part)
                or _RESERVED.fullmatch(part.split(".", 1)[0].rstrip(" "))):
            return None
    leaf = parts[-1]
    if len(leaf) > 128 or len(leaf) <= 4 or not leaf.lower().endswith(".exe"):
        return None
    return leaf


def _supports(topology, coordinate):
    if type(topology) is not _Topology or type(topology.group_zero_processors) is not tuple:
        return False
    values = topology.group_zero_processors
    return (1 <= len(values) <= 64
            and all(type(item) is int and 0 <= item < 64 for item in values)
            and tuple(sorted(set(values))) == values
            and coordinate.processor_number in values)


def _verified(evidence, coordinate):
    return (type(evidence) is _InitialProcessEvidence
            and type(evidence.pid) is int and 0 < evidence.pid <= 0xFFFF_FFFF
            and type(evidence.creation_time) is int and 0 < evidence.creation_time <= _U64_MAX
            and type(evidence.group_id) is int and evidence.group_id == coordinate.group_id
            and type(evidence.process_mask) is int and evidence.process_mask == 1 << coordinate.processor_number)


def _public(status, reason=None, preview=None):
    result = {"status": status}
    if reason is not None:
        result["reason"] = reason
    if preview is not None:
        result["name"] = preview.name
        result["coordinate"] = {"group_id": preview.coordinate.group_id,
                                "processor_number": preview.coordinate.processor_number}
    return result


class LocalAffinityLaunch:
    """One local, visible, professional transaction, with a session-only unknown fence."""

    def __init__(self, *, ports: _Ports | None = None, clock=monotonic, make_timer=Timer):
        self._ports, self._clock, self._make_timer = ports, clock, make_timer
        self._lock = Lock()
        self._active, self._epoch = False, 0
        self._preview = self._timer = self._busy = self._latest = None
        self._closing = 0
        self._cleanup_uncertain = self._launch_unknown = False

    def _detach(self):
        # Call under lock. Closing the lease itself must happen outside it.
        preview, self._preview = self._preview, None
        timer, self._timer = self._timer, None
        if preview is not None:
            self._closing += 1
        return (preview, timer) if preview is not None else None

    def _release(self, lease):
        try:
            closed = self._ports.release(lease) is True
        except Exception:
            closed = False
        except BaseException:
            with self._lock:
                self._cleanup_uncertain = True
            raise
        if not closed:
            with self._lock:
                self._cleanup_uncertain = True
        return closed

    @staticmethod
    def _cancel_timer(timer):
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass  # Even a late wake can only revoke its own token.

    def _release_detached(self, detached):
        if detached is not None:
            preview, timer = detached
            try:
                try:
                    self._cancel_timer(timer)
                finally:
                    self._release(preview.lease)
            finally:
                with self._lock:
                    self._closing -= 1

    def set_local_context(self, active: bool):
        """Python owner only: call on visible/hidden, workspace, or closing changes.

        Any invalidation must linearize here before it may reject a pending
        dispatch. Once a dispatch is claimed, revocation does not cancel it.
        """
        with self._lock:
            active = active is True
            if self._active == active:
                return
            self._active = active
            self._epoch += 1
            retired = self._detach()
        self._release_detached(retired)

    def _eligible(self, attempt):
        return (self._busy is attempt and self._active and self._epoch == attempt.epoch
                and not attempt.cancelled and not self._launch_unknown and not self._cleanup_uncertain)

    def _current(self, attempt):
        if not self._eligible(attempt):
            return False
        if attempt.preview is None:
            return True
        now = self._clock()
        return math.isfinite(now) and now < attempt.preview.deadline

    def prepare(self, coordinate):
        """The only bridge input is one explicit group-zero logical coordinate."""
        if self._ports is None:
            return _public("unavailable", "unsupported")
        coordinate = _coordinate(coordinate)
        if coordinate is None:
            return _public("unavailable", "unsupported_coordinate")
        with self._lock:
            if self._launch_unknown:
                return _public("unavailable", "prior_launch_unconfirmed")
            if not self._active or self._busy is not None or self._closing or self._cleanup_uncertain:
                return _public("unavailable", "not_available")
            attempt = self._busy = _Attempt(self._epoch)
            retired = self._detach()
        lease, preview = None, None
        try:
            self._release_detached(retired)
            with self._lock:
                active = self._current(attempt)
            if not active:
                return _public("unavailable", "not_available")
            chosen = self._ports.choose_protected_executable_natively()
            if chosen is None:
                return _public("cancelled")
            if type(chosen) is not _Lease:
                return _public("unavailable", "target_not_verified")
            lease = chosen
            name = _name(lease.identity)
            with self._lock:
                active = self._current(attempt)
            if not active:
                return _public("unavailable", "not_available")
            if lease.held is None or name is None or not self._same_target(lease):
                return _public("unavailable", "target_not_verified")
            topology = self._ports.active_single_group()
            if not _supports(topology, coordinate):
                return _public("unavailable", "unsupported_coordinate")
            token = uuid4().hex
            timer = self._make_timer(_TTL, self.cancel, args=(token,))
            timer.daemon = True
            with self._lock:
                now = self._clock()
                if not self._current(attempt) or not math.isfinite(now):
                    return _public("unavailable", "not_available")
                preview = _Preview(token, self._epoch, now + _TTL, coordinate, topology, lease, name)
                self._preview, self._timer = preview, timer
            timer.start()
            with self._lock:
                if self._preview is not preview or not self._current(attempt):
                    return _public("unavailable", "not_available")
            return {**_public("preview", preview=preview), "token": token}
        except Exception:
            with self._lock:
                failed = self._detach() if preview is not None and self._preview is preview else None
            self._release_detached(failed)
            return _public("unavailable", "preparation_failed")
        finally:
            try:
                if lease is not None and preview is None:
                    self._release(lease)
            finally:
                with self._lock:
                    if self._busy is attempt:
                        self._busy = None

    def cancel(self, token):
        if type(token) is not str:
            return
        with self._lock:
            attempt = self._busy
            if (attempt is not None and attempt.preview is not None
                    and attempt.preview.token == token and not attempt.claimed):
                attempt.cancelled = True
            retired = self._detach() if self._preview is not None and self._preview.token == token else None
        self._release_detached(retired)

    def _same_target(self, lease):
        current = self._ports.inspect_live_lease(lease)
        return _name(current) is not None and current == lease.identity

    @staticmethod
    def _outcome(outcome):
        status, reason, _, name, coordinate = outcome
        return {**_public(status, reason), "name": name,
                "coordinate": {"group_id": coordinate.group_id, "processor_number": coordinate.processor_number}}

    def _admit_confirmation(self, token):
        if self._ports is None or type(token) is not str:
            return None, _public("unavailable", "no_valid_preview")
        with self._lock:
            if self._busy is not None and self._busy.preview is not None and self._busy.preview.token == token:
                return None, _public("confirmation_in_progress")
            if self._latest is not None and self._active and self._latest[2] == token:
                return None, self._outcome(self._latest)
            preview = self._preview
            if (preview is None or preview.token != token or self._busy is not None or self._closing):
                return None, _public("unavailable", "no_valid_preview")
            attempt = self._busy = _Attempt(preview.epoch, preview, timer=self._timer)
            self._preview = self._timer = None
            return attempt, None

    def confirm(self, token):
        """Single-use preview; native confirmation is requested outside the lock."""
        attempt, prior = self._admit_confirmation(token)
        if attempt is None:
            return prior
        preview = attempt.preview
        caller = get_ident()

        def claim():
            # Reject an async/late callback and any second claim. The trusted
            # adapter must invoke this immediately before it permits creation.
            with self._lock:
                if (get_ident() != caller or attempt.claimed or not self._current(attempt)):
                    return False
                # Record the conservative outcome *before* allowing any
                # irreversible native dispatch. An interrupted in-flight
                # request must never reopen admission or look not started.
                self._latest = (_UNCONFIRMED, "initial_mask_unconfirmed", preview.token,
                                preview.name, preview.coordinate)
                self._launch_unknown = True
                attempt.claimed = True
                return True

        status, reason = _NOT_STARTED, "not_available"
        try:
            with self._lock:
                eligible = self._current(attempt)
            if eligible and self._ports.native_consent(preview.lease, preview.coordinate) is True:
                with self._lock:
                    eligible = self._current(attempt)
                if not eligible:
                    reason = "not_available"
                else:
                    same_target = self._same_target(preview.lease)
                    topology = self._ports.active_single_group() if same_target else None
                    if not same_target or not _supports(topology, preview.coordinate) or topology != preview.topology:
                        reason = "observations_changed"
                    else:
                        with self._lock:
                            eligible = self._current(attempt)
                        if eligible:
                            evidence = self._ports.start_confirmed(preview.lease, preview.coordinate, claim)
                            if attempt.claimed and _verified(evidence, preview.coordinate):
                                status, reason = _VERIFIED, None
                            elif attempt.claimed or evidence is not None:
                                status, reason = _UNCONFIRMED, "initial_mask_unconfirmed"
                            else:
                                reason = "dispatch_not_authorized"
            elif eligible:
                reason = "consent_not_granted"
        except Exception:
            if attempt.claimed:
                status, reason = _UNCONFIRMED, "initial_mask_unconfirmed"
            else:
                reason = "confirmation_failed"
        except BaseException:
            if attempt.claimed:
                status, reason = _UNCONFIRMED, "initial_mask_unconfirmed"
            raise
        finally:
            timer_done = released = False
            try:
                try:
                    self._cancel_timer(attempt.timer)
                    timer_done = True
                finally:
                    released = self._release(preview.lease)
            finally:
                if attempt.claimed and (status != _VERIFIED or not timer_done or not released):
                    status = _UNCONFIRMED
                    reason = "initial_mask_unconfirmed" if timer_done and released else "cleanup_unconfirmed"
                with self._lock:
                    if status == _UNCONFIRMED:
                        self._launch_unknown = True
                    if status != _NOT_STARTED:
                        self._latest = (status, reason, preview.token, preview.name, preview.coordinate)
                    if attempt.claimed and status == _VERIFIED:
                        # The sole clear path: same attempt, affirmative
                        # evidence, and cleanup completed without ambiguity.
                        self._launch_unknown = False
                    self._busy = None
        return _public(status, reason, preview)

    def latest(self):
        """UI may show a session-only outcome after reopening the local view."""
        with self._lock:
            outcome = self._latest if self._active else None
        if outcome is None:
            return _public("no_history")
        return self._outcome(outcome)
