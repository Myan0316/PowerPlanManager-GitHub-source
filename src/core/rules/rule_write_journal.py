"""Crash marker for desktop auto writes; no plan operations or replay.

Call behind the desktop instance lease and common operation guard. Use the
app-owned local data directory, not a shared/network folder. The file lock
serializes cooperating journal users, not external editors or OS plan changes.
The caller must independently know whether this installation ever armed
multi-rule writes; a missing marker is never recovery evidence for those users.
"""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from core.rules.rule_activation_review import _inventory
from core.rules.rule_book import _writer_lock
from core.rules.rule_candidate_store import _ordinary_file, _unique
from core.common.validation import resolve_guid

FILENAME = "rule-write-journal.json"
MAX_BYTES = 4096
_FIELDS = {"version", "instance", "state", "expected", "target", "observed"}
_STATES = {"pending", "confirmed", "reconciled"}


class LocalJournalChoice(Enum):
    INITIALIZE_NEW = "initialize_new"
    ACKNOWLEDGE_CURRENT = "acknowledge_current"


@dataclass(frozen=True)
class WriteRecord:
    instance: str
    state: str
    expected: str | None
    target: str | None
    observed: str | None


@dataclass(frozen=True)
class JournalStatus:
    status: str
    revision: str | None = None
    record: WriteRecord | None = None


@dataclass(frozen=True)
class PlanObservation:
    active: str
    inventory: tuple[tuple[str, str], ...]
    generation: int

    @classmethod
    def from_plans(cls, plans, generation):
        labels, active = _inventory(plans)
        if labels is None or type(generation) is not int or generation < 0:
            raise ValueError("Plan inventory or generation is not verified.")
        return cls(active, tuple(sorted(labels.items())), generation)


@dataclass(frozen=True)
class ReconciliationReview:
    revision: str
    observation: PlanObservation


@dataclass(frozen=True)
class PendingIntent:
    revision: str
    target: str
    expected: str


def _id(value):
    if type(value) is not str or resolve_guid(value) != value:
        raise ValueError("Expected a canonical plan GUID.")
    return value


def _decode(raw):
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if (type(data) is not dict or set(data) != _FIELDS or type(data["version"]) is not int
            or data["version"] != 1 or type(data["instance"]) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", data["instance"])
            or type(data["state"]) is not str or data["state"] not in _STATES):
        raise ValueError("Invalid rule write journal.")
    instance, state = data["instance"], data["state"]
    expected, target, observed = (data[key] for key in ("expected", "target", "observed"))
    if expected is not None or target is not None or state != "reconciled":
        if _id(expected) == _id(target):
            raise ValueError("Journal cannot represent a no-op as a write.")
    if state == "pending" and observed is not None:
        raise ValueError("Pending intent cannot have a confirmed result.")
    if state != "pending":
        _id(observed)
    if state == "confirmed" and observed != target:
        raise ValueError("Confirmed record does not match the target.")
    return WriteRecord(instance, state, expected, target, observed)


def _observe(source):
    observation = source()
    if type(observation) is not PlanObservation:
        raise ValueError("Fresh, complete Windows plan evidence is required.")
    rows = [{"id": guid, "name": name, "active": guid == observation.active}
            for guid, name in observation.inventory]
    if PlanObservation.from_plans(rows, observation.generation) != observation:
        raise ValueError("Plan observation is not canonical and complete.")
    return observation


def _publish(source, target, *, create):
    """Atomically publish flushed data; Windows rename requests write-through."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        move.restype = wintypes.BOOL
        if not move(str(source), str(target), 0x8 | (0 if create else 0x1)):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        if create:
            os.link(source, target)
        else:
            os.replace(source, target)
        descriptor = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class RuleWriteJournal:
    def __init__(self, path):
        self.path = Path(path)
        if self.path.name != FILENAME:
            raise ValueError("Only the dedicated rule write journal is allowed.")
        self._enabled = self._pending = self._review = None

    def _lock(self):
        return _writer_lock(self.path.with_name(f".{FILENAME}.lock"))

    def _read(self):
        try:
            before = self.path.lstat()
        except FileNotFoundError:
            return None, None
        if not _ordinary_file(before) or not 0 < before.st_size <= MAX_BYTES:
            raise ValueError("Journal is not a bounded ordinary file.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(self.path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not _ordinary_file(opened) or not os.path.samestat(before, opened):
                raise ValueError("Journal changed while opening.")
            raw = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = self.path.lstat()
        if (len(raw) != opened.st_size or len(raw) > MAX_BYTES or not _ordinary_file(current)
                or not os.path.samestat(after, current)
                or any((s.st_size, s.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns)
                       for s in (before, after, current))):
            raise ValueError("Journal changed during the read.")
        return sha256(raw).hexdigest(), _decode(raw)

    def startup(self, *, known_active):
        """No read outcome alone authorizes automatic writes in a new process."""
        if type(known_active) is not bool:
            return JournalStatus("invalid_provenance")
        try:
            revision, record = self._read()
        except (OSError, ValueError, RecursionError):
            return JournalStatus("invalid_journal")
        if record is None:
            return JournalStatus("missing_active_journal" if known_active else "uninitialized")
        return JournalStatus("reconciliation_required", revision, record)

    def _write(self, state, expected, target, observed, *, create=False):
        raw = (json.dumps({"version": 1, "instance": uuid4().hex, "state": state,
                           "expected": expected, "target": target, "observed": observed},
                          separators=(",", ":")) + "\n").encode("utf-8")
        _decode(raw)
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{FILENAME}.", suffix=".tmp",
                                         dir=self.path.parent, delete=False) as stream:
            scratch = Path(stream.name)
            try:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                _publish(scratch, self.path, create=create)
            finally:
                # A terminated process may leave scratch; it is never authority.
                stream.close()
                scratch.unlink(missing_ok=True)
        return sha256(raw).hexdigest()

    def initialize(self, observe, *, known_active, choice=None):
        """Explicit new installation only; never recreate lost active history."""
        if known_active is not False or choice is not LocalJournalChoice.INITIALIZE_NEW:
            raise ValueError("Explicit verified initialization of a new journal is required.")
        # The app must durably create/provision its own directory first.
        with self._lock():
            if self._read() != (None, None):
                raise ValueError("Existing journal requires reconciliation.")
            observed = _observe(observe)
            self._enabled = self._write("reconciled", None, None, observed.active, create=True)

    def review_reconciliation(self, observe):
        """Read only; retained in this process and consumed on any submission."""
        with self._lock():
            self._review = None
            revision, record = self._read()
            if record is None:
                raise ValueError("There is no verifiable journal to reconcile.")
            self._review = ReconciliationReview(revision, _observe(observe))
            return self._review

    def reconcile(self, reviewed, observe, *, choice=None):
        """Acknowledge current state; do not claim an old writer's plan or act."""
        with self._lock():
            shown, self._review = self._review, None
            if choice is not LocalJournalChoice.ACKNOWLEDGE_CURRENT or shown is None or reviewed is not shown:
                raise ValueError("Explicit current-state acknowledgement is required.")
            self._enabled = self._pending = None
            revision, record = self._read()
            observed = _observe(observe)
            if record is None or reviewed != ReconciliationReview(revision, observed):
                raise ValueError("The journal or Windows inventory changed; review again.")
            self._enabled = self._write("reconciled", record.expected, record.target, observed.active)

    def begin(self, target, expected_active):
        """Publish pending first; only then may the caller make one submission."""
        target, expected = _id(target), _id(expected_active)
        if target == expected:
            raise ValueError("A no-op does not require a write intent.")
        with self._lock():
            armed, self._enabled = self._enabled, None
            revision, record = self._read()
            if armed is None or revision != armed or record is None or record.state == "pending":
                raise ValueError("Journal not ready; reconcile current state before writing.")
            revision = self._write("pending", expected, target, None)
            self._pending = PendingIntent(revision, target, expected)
            return self._pending

    def confirm(self, receipt, observed):
        """Complete a same-process attempt using its independently read result."""
        with self._lock():
            if self._pending is None or receipt is not self._pending:
                raise ValueError("No matching pending attempt from this session.")
            self._pending = None
            revision, record = self._read()
            if (revision != receipt.revision or record is None or record.state != "pending"
                    or _id(observed) != receipt.target):
                raise ValueError("Write outcome unconfirmed; do not retry.")
            self._enabled = self._write("confirmed", receipt.expected, receipt.target, observed)
