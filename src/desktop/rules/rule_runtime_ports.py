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

from core.power import power_plans
from core.scheduling import processes
from core.platform import system
from core.rules.rule_activation_review import _inventory
from core.rules.rule_driver import WriteRejectedBeforeEffect
from core.rules.rule_mode_change import LegacyRound, LiveEvidence
from core.rules.rule_preview import _observations
from core.rules.rule_write_journal import LocalJournalChoice, PlanObservation, RuleWriteJournal
from desktop.rules.autoswitch import activate_unprivileged
from desktop.rules.rule_mode_controller import RuleModeController, SessionSnapshot
from desktop.rules.rule_observations import RuleConditionReader, process_rows

_LEASE_NAME = r"Local\PowerPlanManager.DesktopWriter.v1"
_MACHINE_LEASE_NAME = r"Global\PowerPlanManager.DesktopWriter.v2"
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
        self._machine = None

    @staticmethod
    def _acquire_one(api, name):
        ctypes.set_last_error(0)
        handle = api.CreateEventW(None, False, False, name)
        error = ctypes.get_last_error()
        if not handle:
            raise OSError(error, "Cannot verify the desktop writer lease.")
        if error != 0:
            if not api.CloseHandle(handle):
                raise OSError("Cannot verify contested writer handle closure.")
            if error == _ALREADY_EXISTS:
                return None
            raise OSError(error, "Cannot verify exclusive desktop ownership.")
        return handle

    @classmethod
    def acquire(cls, *, machine_wide=False):
        api = _kernel32()
        # Machine claim first, then original local claim, with no wait.
        # The original claim also excludes older cooperating clients in
        # this Windows session; neither excludes external tools/older work
        # in other sessions. The OS applies the ordinary creator default ACL.
        machine = cls._acquire_one(api, _MACHINE_LEASE_NAME) if machine_wide is True else None
        if machine_wide is True and machine is None:
            return None
        try:
            handle = cls._acquire_one(api, _LEASE_NAME)
            if handle is None:
                return None
            result = cls(api, handle)
            result._machine = machine
            machine = None
            return result
        finally:
            if machine is not None and not api.CloseHandle(machine):
                raise OSError("Cannot confirm provisional machine writer handle closure.")

    @property
    def machine_wide(self):
        return self._machine is not None and self._handle is not None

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
            if self._machine is not None:
                if not self._api.CloseHandle(self._machine):
                    raise OSError("Machine writer lease closure failed.")
                self._machine = None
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
                 begin, confirmed, unknown, clock=time.monotonic, submit=None, before_enable=None):
        lease.bind()
        self._lease, self._app_guard, self._legacy = lease, app_guard, legacy
        self._candidate, self._interlock, self._clock = read_candidate, read_interlock, clock
        self._begin, self._confirmed, self._unknown = begin, confirmed, unknown
        self._submit = submit or self._submit_unprivileged
        self._operation_owner = None
        self._readback_target = None
        self._process_evidence = self._candidate_evidence = None
        self._rule_observer = RuleConditionReader()
        self._fault = False
        self._fingerprint = None
        self._inventory_generation = 0
        self._legacy_generation = 0
        self._legacy_revision = None
        self.controller = RuleModeController(
            guard=self._guard, source=self._source, stop_legacy=self._stop_legacy,
            legacy_is_quiescent=legacy.handoff_quiescent, read_active=self._read_active,
            write_active=self._write_active, before_enable=before_enable,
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
                    self._process_evidence = self._candidate_evidence = None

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

    @staticmethod
    def _process_rows():
        return process_rows(processes.process_names())

    def _observe_rule_inputs(self, book):
        return self._rule_observer.read(book.rules if book is not None else (), scan=self._process_rows)

    def _verify_process_evidence(self):
        self._assert_guard()
        if self._process_evidence is None:
            raise ValueError("Process membership for this decision is unavailable.")
        fresh = self._observe_rule_inputs(self._candidate_evidence[1])
        self._check_process_evidence(fresh)

    def _check_process_evidence(self, fresh):
        watched, matched, condition, instance, signature = self._process_evidence
        if fresh.rows is None or watched.intersection(_observations(fresh.rows)) != matched:
            raise ValueError("Relevant process membership changed after the rule decision.")
        if (fresh.conditions != condition or fresh.focused_instance != instance
                or fresh.path_signature != signature):
            raise ValueError("Relevant rule conditions changed after the rule decision.")

    def _path_decision(self):
        return self._process_evidence is not None and self._process_evidence[4] is not None

    @contextmanager
    def _hold_final_path_evidence(self):
        self._assert_guard()
        self._verify_candidate_evidence()
        with self._rule_observer.hold_paths(self._candidate_evidence[1].rules) as (fresh, still_valid):
            self._check_process_evidence(fresh)

            def verify():
                self._verify_candidate_evidence()
                if still_valid() is not True:
                    raise ValueError("Exact executable evidence changed.")

            yield verify

    def _verify_conditional_decision(self):
        # Ordinary focus changes should not typically produce pending recovery.
        # The post-publication check remains necessary because durability may
        # take longer than a single foreground or power transition.
        if self._process_evidence is not None and (self._process_evidence[2] is not None or self._path_decision()):
            self._verify_candidate_evidence()
            self._verify_process_evidence()

    def _submit_unprivileged(self, target, expected):
        if self._path_decision():
            with self._hold_final_path_evidence() as verify:
                return activate_unprivileged(target, expected, before_submit=verify)
        if self._process_evidence is not None and self._process_evidence[2] is not None:
            return activate_unprivileged(target, expected, before_submit=self._verify_conditional_decision)
        return activate_unprivileged(target, expected)

    def _verify_candidate_evidence(self):
        self._assert_guard()
        if self._candidate_evidence is None or self._candidate() != self._candidate_evidence:
            raise ValueError("Selected staged rule revision changed after the rule decision.")

    def _source(self):
        self._assert_guard()
        pending, unknown = self._flags()
        revision, book = self._candidate()
        self._candidate_evidence = (revision, book)
        cfg, seq, engaged, target, restore, overridden = self._legacy.handoff_evidence()
        legacy_revision = cfg, seq
        if self._legacy_revision != legacy_revision:
            self._legacy_revision = legacy_revision
            self._legacy_generation += 1
        legacy_round = LegacyRound(seq, target, restore, overridden) if engaged else None
        _, before = self._plans()
        inputs = self._observe_rule_inputs(book)
        running = inputs.rows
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
        # These are the exact decision rows, not a neighboring scan. The
        # controller only accepts canonical disabled drafts and turns all
        # their rules on in-memory; path evidence must come from native reads.
        self._process_evidence = None
        if running is not None and book is not None:
            patterns = tuple(match for rule in book.rules for match in rule.matches)
            if patterns and (all(match.path is None for match in patterns) or inputs.path_signature is not None):
                watched = frozenset(match.name for match in patterns)
                self._process_evidence = (watched, watched.intersection(_observations(running)),
                                          inputs.conditions, inputs.focused_instance, inputs.path_signature)
        return SessionSnapshot(revision, book, rows, LiveEvidence(
            "legacy", self._legacy_generation, self._inventory_generation, unknown, legacy_round,
        ), running, self._clock(), pending, inputs.conditions)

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
            self._verify_conditional_decision()
        except (OSError, ValueError, RuntimeError) as error:
            raise WriteRejectedBeforeEffect("Rule conditions changed before publication.") from error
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
            unknown=self._unknown, clock=clock, submit=self._submit_journaled,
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

    def _submit_journaled(self, target, expected_active):
        # The durable flush can take time. Recheck active GUID and the exact
        # names relevant to the rule decision just before submission. These
        # independent external reads do not constitute a Windows-wide CAS.
        # Failure here leaves the already-published intent for reconciliation.
        if power_plans.get_active_plan_id() != expected_active:
            raise ValueError("Active plan changed during journal publication.")
        self._ports._verify_candidate_evidence()
        if self._ports._path_decision():
            with self._ports._hold_final_path_evidence() as verify:
                if power_plans.get_active_plan_id() != expected_active:
                    raise ValueError("Active plan changed before exact rule submission.")
                verify()
                system.powercfg("/setactive", target)
                if power_plans.get_active_plan_id() != target:
                    raise ValueError("Exact rule submission read-back did not match.")
            return
        self._ports._verify_process_evidence()
        system.powercfg("/setactive", target)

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
