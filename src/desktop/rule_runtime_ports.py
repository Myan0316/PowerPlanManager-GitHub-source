"""Opt-in native ports for the session rule controller; no startup/UI wiring.

Every participating desktop instance must claim the same Windows session
lease at startup, before constructing any writer, and hold it through complete
shutdown. This cannot identify uncooperative/older executables or external
tools, and compare-before-write is not Windows CAS. A restart starts legacy
only if persisted recovery is known; never re-arm multi-rule from staging.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from threading import Lock, get_ident
import time

from core import power_plans, processes, system
from core.rule_activation_review import _inventory
from core.rule_driver import WriteRejectedBeforeEffect
from core.rule_mode_change import LegacyRound, LiveEvidence
from core.rule_write_journal import LocalJournalChoice, PlanObservation, RuleWriteJournal
from desktop.autoswitch import activate_unprivileged
from desktop.rule_mode_controller import RuleModeController, SessionSnapshot

_LEASE_NAME = r"Local\PowerPlanManager.DesktopWriter.v1"
_ALREADY_EXISTS = 183


def _kernel32():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateEventW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


class DesktopWriterLease:
    """Exclusive cooperative claim via a lifetime-only named kernel event.

    No mutex thread ownership or abandoned event replay. Contenders close
    their own handle, never signal/reset anything. Windows releases handles on
    process exit; this is not a write journal or a cross-session claim.
    """
    def __init__(self, api, handle):
        self._api, self._handle = api, handle
        self._lock = Lock()
        self._bound = False

    @classmethod
    def acquire(cls):
        api = _kernel32()
        ctypes.set_last_error(0)
        handle = api.CreateEventW(None, False, False, _LEASE_NAME)
        error = ctypes.get_last_error()
        if not handle:
            raise OSError(error, "Cannot verify the desktop writer lease.")
        if error != 0:
            api.CloseHandle(handle)
            if error == _ALREADY_EXISTS:
                return None
            raise OSError(error, "Cannot verify exclusive desktop ownership.")
        return cls(api, handle)

    def bind(self):
        # One controller for this startup claim; not reset/rearm authority.
        with self._lock:
            if not self._handle or self._bound:
                raise RuntimeError("Desktop writer lease unavailable or already bound.")
            self._bound = True

    @contextmanager
    def operation(self):
        acquired = self._lock.acquire(blocking=False)
        try:
            yield acquired and bool(self._handle)
        finally:
            if acquired:
                self._lock.release()

    def close_after_shutdown(self):
        # No waiting/deadlock if shutdown is requested inside an operation.
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Desktop writer operation still running.")
        try:
            if self._handle:
                if not self._api.CloseHandle(self._handle):
                    raise OSError("Desktop writer lease closure failed.")
                self._handle = None
        finally:
            self._lock.release()


class NativeRuleRuntimePorts:
    """Construct native ports only behind an already-held desktop lease.

    Internal caller contracts (not shipped UI): app_guard serializes all app
    power writes/staging and rejects closing/unknown. read_interlock returns
    (pending, unknown) using exact booleans, including persisted recovery.
    read_candidate returns the exact archived-or-staged store snapshot; writers
    use the same app gate or store transaction. Journal callbacks run under the
    app guard: begin durably records intent and returns None; confirmed clears
    it only after independent read-back, and unknown latches shared recovery.
    An unfinished intent must be found on restart before allowing any writer.
    """
    def __init__(self, *, lease, app_guard, legacy, read_candidate, read_interlock,
                 begin, confirmed, unknown, clock=time.monotonic, submit=None):
        lease.bind()
        self._lease, self._app_guard, self._legacy = lease, app_guard, legacy
        self._candidate, self._interlock, self._clock = read_candidate, read_interlock, clock
        self._begin, self._confirmed, self._unknown = begin, confirmed, unknown
        self._submit = submit or (lambda target, expected: activate_unprivileged(target, expected))
        self._operation_owner = None
        self._readback_target = None
        self._fault = False
        self._fingerprint = None
        self._inventory_generation = 0
        self._legacy_generation = 0
        self._legacy_revision = None
        self.controller = RuleModeController(
            guard=self._guard, source=self._source, stop_legacy=self._stop_legacy,
            legacy_is_quiescent=legacy.handoff_quiescent, read_active=self._read_active,
            write_active=self._write_active,
        )

    @contextmanager
    def _guard(self):
        with self._lease.operation() as owned:
            if not owned or self._fault:
                yield False
                return
            with self._app_guard() as allowed:
                if allowed is not True:
                    yield False
                    return
                self._operation_owner = get_ident()
                try:
                    yield True
                finally:
                    self._operation_owner = None

    def _assert_guard(self):
        if self._operation_owner != get_ident():
            raise RuntimeError("The shared desktop operation guard is required.")

    def _flags(self):
        pending, unknown = self._interlock()
        if type(pending) is not bool or type(unknown) is not bool:
            raise ValueError("Shared power recovery status is unavailable.")
        return pending, unknown

    def _plans(self):
        try:
            rows = power_plans.list_plans()
            observed = _inventory(rows)
            if observed[0] is None:
                raise ValueError("Complete Windows inventory unavailable.")
            return rows, observed
        except Exception:
            # A gap in evidence makes a previously reviewed inventory stale.
            self._fingerprint = None
            raise

    def _source(self):
        self._assert_guard()
        pending, unknown = self._flags()
        revision, book = self._candidate()
        cfg, seq, engaged, target, restore, overridden = self._legacy.handoff_evidence()
        legacy_revision = cfg, seq
        if self._legacy_revision != legacy_revision:
            self._legacy_revision = legacy_revision
            self._legacy_generation += 1
        legacy_round = LegacyRound(seq, target, restore, overridden) if engaged else None
        _, before = self._plans()
        try:
            names = processes.process_names()
            running = tuple({"name": n} for n in sorted(names)) if (
                type(names) is set and all(type(n) is str and n for n in names)) else None
        except (OSError, ValueError, RuntimeError):
            running = None
        rows, after = self._plans()
        final_pending, final_unknown = self._flags()
        if before != after or (pending, unknown) != (final_pending, final_unknown):
            # An observed movement invalidates even a later away/back review.
            self._fingerprint = None
            raise RuntimeError("Windows plan evidence changed during capture.")
        fingerprint = tuple(sorted(after[0].items())), after[1]
        if self._fingerprint != fingerprint:
            self._fingerprint = fingerprint
            self._inventory_generation += 1
        return SessionSnapshot(revision, book, rows, LiveEvidence(
            "legacy", self._legacy_generation, self._inventory_generation, unknown, legacy_round,
        ), running, self._clock(), pending)

    def _stop_legacy(self):
        self._assert_guard()
        self._legacy.fence_idle_handoff()

    def _fail_unknown(self, target):
        self._fault = True
        self._unknown(target)

    def _write_active(self, target, expected_active):
        self._assert_guard()
        if not self._legacy.handoff_quiescent() or any(self._flags()):
            raise WriteRejectedBeforeEffect("The desktop writer is not safely exclusive.")
        # Finish all verifiable inventory checks before creating an intent.
        # After publication, any command-launch or read-back ambiguity can
        # only be reconciled locally; never delete the marker to retry.
        try:
            _, (labels, current) = self._plans()
        except (OSError, ValueError, RuntimeError) as error:
            raise WriteRejectedBeforeEffect("Cannot verify latest plan inventory.") from error
        if current != expected_active or target not in labels or current == target:
            raise WriteRejectedBeforeEffect("Active or target plan changed before submission.")
        try:
            if self._begin(target, expected_active) is not None:
                raise ValueError("Write intent was not acknowledged.")
        except BaseException:
            # A partially written recovery marker cannot be force-cleared.
            self._fail_unknown(target)
            raise
        self._readback_target = target
        try:
            self._submit(target, expected_active)
        except BaseException:
            self._fail_unknown(target)
            raise

    def _read_active(self):
        self._assert_guard()
        target = self._readback_target
        try:
            observed = power_plans.get_active_plan_id()
            if target is not None:
                if observed != target or self._confirmed(target) is not None:
                    raise ValueError("Write read-back or acknowledgement unconfirmed.")
                self._readback_target = None
            return observed
        except BaseException:
            if target is not None:
                self._fail_unknown(target)
            raise



def _submit_journaled(target, expected_active):
    # The port checked the full inventory before publishing the intent. A
    # durable flush can take time: compare active again immediately before
    # the command. At this boundary never discard an already-persisted
    # intent on failure. No fallback helper/UAC and no native Windows CAS.
    if power_plans.get_active_plan_id() != expected_active:
        raise ValueError("Active plan changed during journal publication.")
    system.powercfg("/setactive", target)


class JournaledRuleRuntime:
    """Internal assembly owned by one desktop session, not a UI/API entry.

    read_ever_armed/persist_ever_armed refer to independent durable provenance,
    not inference from the journal's presence. The latter must durably record
    True and return None before controller operations are allowed. All app
    writers must share app_guard and honor startup_status before starting.
    Recovery can prepare a fresh controller only, with explicit subsequent
    selection/enable still required. It never rearms a failed controller.
    """
    def __init__(self, *, journal_path, lease, app_guard, legacy, read_candidate,
                 read_interlock, read_ever_armed, persist_ever_armed, mark_unknown,
                 clock=time.monotonic):
        self._journal = RuleWriteJournal(journal_path)
        self._ever_armed, self._persist_armed = read_ever_armed, persist_ever_armed
        self._interlock = read_interlock
        self._mark_unknown = mark_unknown
        self._ready_revision = None
        self._receipt = None
        self._ports = NativeRuleRuntimePorts(
            lease=lease, app_guard=app_guard, legacy=legacy, read_candidate=read_candidate,
            read_interlock=self._flags, begin=self._begin, confirmed=self._confirm,
            unknown=self._unknown, clock=clock, submit=_submit_journaled,
        )
        self.controller = self._ports.controller

    def startup_status(self):
        """Read-only status for a future startup interlock/diagnostic screen."""
        return self._journal.startup(known_active=self._ever_armed())

    def _flags(self):
        pending, unknown = self._interlock()
        if type(pending) is not bool or type(unknown) is not bool:
            raise ValueError("Shared power recovery status is unavailable.")
        history = self._ever_armed()
        state = self._journal.startup(known_active=history)
        ready = (history is True and self._ready_revision is not None and self._ready_revision == state.revision
                 and state.record is not None and state.record.state in ("confirmed", "reconciled"))
        return pending or not ready, unknown

    def _observe(self):
        self._ports._assert_guard()
        rows, (names, active) = self._ports._plans()
        generation = self._ports._inventory_generation
        fingerprint = tuple(sorted(names.items())), active
        if fingerprint != self._ports._fingerprint:
            generation += 1
            self._ports._fingerprint = fingerprint
            self._ports._inventory_generation = generation
        return PlanObservation.from_plans(rows, generation)

    @contextmanager
    def _prepare(self):
        with self._ports._guard() as allowed:
            if allowed is not True or self.controller.phase != "legacy" or self._receipt is not None:
                raise RuntimeError("Journal preparation needs an unused, guarded desktop controller.")
            pending, unknown = self._interlock()
            if pending is not False or unknown is not False:
                raise RuntimeError("Another desktop power operation needs reconciliation.")
            yield

    def review_reconciliation(self):
        with self._prepare():
            return self._journal.review_reconciliation(self._observe)

    def prepare(self, *, choice=None, reviewed=None):
        """Prepare this session from verified virgin or explicitly acknowledged evidence."""
        with self._prepare():
            self._ready_revision = None
            history = self._ever_armed()
            if type(history) is not bool:
                raise ValueError("Independent journal provenance is unavailable.")
            if choice is LocalJournalChoice.INITIALIZE_NEW:
                self._journal.initialize(self._observe, known_active=history, choice=choice)
            else:
                self._journal.reconcile(reviewed, self._observe, choice=choice)
            if not history and (self._persist_armed() is not None or self._ever_armed() is not True):
                raise RuntimeError("Could not durably confirm the startup interlock.")
            self._admit_ready("reconciled")
            self._ports._legacy_revision = None

    def _admit_ready(self, expected_state):
        history = self._ever_armed()
        state = self._journal.startup(known_active=history)
        if history is not True or state.record is None or state.record.state != expected_state:
            raise ValueError("Journal publication could not be verified.")
        self._ready_revision = state.revision

    def _begin(self, target, expected):
        self._ports._assert_guard()
        self._ready_revision = None
        if self._receipt is not None:
            raise RuntimeError("Prior submission has not been confirmed.")
        self._receipt = self._journal.begin(target, expected)

    def _confirm(self, observed):
        self._ports._assert_guard()
        self._journal.confirm(self._receipt, observed)
        self._receipt = None
        self._admit_ready("confirmed")

    def _unknown(self, target):
        self._ready_revision = None
        self._mark_unknown(target)
