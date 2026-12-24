"""One explicitly confirmed priority round for an already owned process.

There is no process discovery, native writer, or PID-based reopening here.
The retained process handle and verified writer boundary are required by this contract.
"""

from dataclasses import dataclass
from enum import Enum
from threading import Lock
import time
from typing import Protocol
from uuid import uuid4


_REVIEW_LIFETIME_NS = 15_000_000_000


class Priority(Enum):
    NORMAL = "normal"
    BELOW_NORMAL = "below_normal"


class Observed(Enum):
    LIVE = "live"
    EXITED = "exited"
    DENIED = "denied"
    PROTECTED = "protected"
    UNKNOWN = "unknown"


class WriteOutcome(Enum):
    WRITTEN = "written"
    CHANGED = "not_written_changed"
    DENIED = "not_written_denied"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    creation_marker: int

    def __post_init__(self):
        if (type(self.pid) is not int or not 0 < self.pid <= 0xFFFFFFFF
                or type(self.creation_marker) is not int or self.creation_marker <= 0):
            raise ValueError("invalid process identity")


@dataclass(frozen=True)
class Observation:
    state: Observed
    identity: ProcessIdentity | None = None
    priority: Priority | None = None


class RetainedPriorityPort(Protocol):
    """Borrowed port for one owned process; no raw PID selection or reopening.

    A writer must enforce the live owned identity and expected value at the
    mutation boundary, not implement this as a racy unrestricted read/set pair.
    It must refuse an unverifiable trigger rather than invent a guarantee.
    """

    def observe(self) -> Observation: ...

    def write_if_current(self, expected: Observation, wanted: Priority) -> WriteOutcome: ...


@dataclass(frozen=True)
class Review:
    identity: ProcessIdentity
    current: Priority
    wanted: Priority
    revision: str
    confirmation_text: str


@dataclass(frozen=True)
class ApplyConfirmation:
    revision: str
    typed_text: str


@dataclass(frozen=True)
class RestoreConfirmation:
    revision: str
    typed_text: str


@dataclass(frozen=True)
class Result:
    status: str
    reason: str | None = None
    review: Review | None = None
    observed: Priority | None = None


class ProcessPriorityController:
    """Borrow one retained port for Normal -> BelowNormal -> Normal, at most once.

    The trusted local owner supplies the expected identity and owns the handle
    lifetime. No untrusted frontend may construct a port or send confirmations.
    Closing the handle or dropping this controller never implicitly restores.
    """

    def __init__(self, port: RetainedPriorityPort, identity: ProcessIdentity, *, clock_ns=time.monotonic_ns):
        if type(identity) is not ProcessIdentity:
            raise ValueError("retained process identity required")
        self._identity = identity
        self._port = port
        self._clock = clock_ns
        self._lock = Lock()
        self._applied = False
        self._closed = False
        self._pending: tuple[Review, int] | None = None

    def _now(self):
        try:
            now = self._clock()
        except Exception:
            return None
        return now if type(now) is int and now >= 0 else None

    def _read(self):
        try:
            snapshot = self._port.observe()
        except PermissionError:
            return None, "denied"
        except ProcessLookupError:
            return None, "exited"
        except Exception:
            return None, "unknown"
        if type(snapshot) is not Observation or type(snapshot.state) is not Observed:
            return None, "unknown"
        if snapshot.state is not Observed.LIVE:
            return None, snapshot.state.value
        if type(snapshot.identity) is not ProcessIdentity:
            return None, "unknown"
        if snapshot.identity != self._identity:
            return None, "identity_changed"
        if type(snapshot.priority) is not Priority:
            return None, "unknown"
        return snapshot, None

    def _is_open(self, restore):
        return not self._closed and self._applied is restore

    def _preview(self, restore):
        with self._lock:
            if not self._is_open(restore):
                return Result("blocked", "round_not_available")
            self._pending = None
            snapshot, reason = self._read()
            expected = Priority.BELOW_NORMAL if restore else Priority.NORMAL
            wanted = Priority.NORMAL if restore else Priority.BELOW_NORMAL
            if reason or snapshot.priority is not expected:
                self._closed = True
                return Result("blocked", reason or "priority_changed", observed=snapshot.priority if snapshot else None)
            now = self._now()
            if now is None:
                return Result("blocked", "invalid_clock")
            review = Review(self._identity, expected, wanted, uuid4().hex,
                            "RESTORE NORMAL" if restore else "APPLY BELOW_NORMAL")
            self._pending = (review, now)
            return Result("review_ready", review=review, observed=expected)

    def preview_apply(self) -> Result:
        return self._preview(False)

    def preview_restore(self) -> Result:
        return self._preview(True)

    def _confirm(self, consent, restore):
        with self._lock:
            if not self._is_open(restore):
                return Result("blocked", "round_not_available")
            pending, self._pending = self._pending, None
            if pending is None:
                return Result("blocked", "review_required")
            review, issued = pending
            if (type(consent) is not (RestoreConfirmation if restore else ApplyConfirmation)
                    or type(consent.revision) is not str or consent.revision != review.revision
                    or type(consent.typed_text) is not str or consent.typed_text != review.confirmation_text):
                return Result("blocked", "confirmation_mismatch")
            now = self._now()
            if now is None or not issued <= now < issued + _REVIEW_LIFETIME_NS:
                return Result("blocked", "review_expired")
            snapshot, reason = self._read()
            if reason or snapshot.priority is not review.current:
                self._closed = True
                return Result("blocked", reason or "priority_changed", observed=snapshot.priority if snapshot else None)
            now = self._now()
            if now is None or not issued <= now < issued + _REVIEW_LIFETIME_NS:
                return Result("blocked", "review_expired")
            self._closed = True
            try:
                verdict = self._port.write_if_current(snapshot, review.wanted)
            except Exception:
                # An exception after dispatch is not proof that no write happened.
                verdict = WriteOutcome.UNKNOWN
            if verdict is WriteOutcome.CHANGED or verdict is WriteOutcome.DENIED:
                return Result("blocked", verdict.value)
            if verdict is not WriteOutcome.WRITTEN:
                return Result("unknown", "write_unverified")
            after, reason = self._read()
            if reason or after.priority is not review.wanted:
                return Result("unknown", reason or "readback_mismatch", observed=after.priority if after else None)
            if not restore:
                self._applied = True
                self._closed = False
            return Result("restored" if restore else "applied", observed=after.priority)

    def apply(self, consent: ApplyConfirmation) -> Result:
        return self._confirm(consent, False)

    def restore(self, consent: RestoreConfirmation) -> Result:
        return self._confirm(consent, True)
