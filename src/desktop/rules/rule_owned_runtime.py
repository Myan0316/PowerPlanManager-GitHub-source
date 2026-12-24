"""Production composition for a locally approved v2 rule session.

No replay, raw bridge authority, v1 journal fallback, elevation, or resumed
monitoring after restart. Real Windows publication remains behind the release
gate until the ordinary interactive account acceptance has passed.
"""

from contextlib import contextmanager
from threading import Lock, get_ident
import time

from core.common.paths import data_directory
from core.platform import system
from core.power import power_plans
from core.rules.rule_activation_review import review_activation
from core.rules.rule_candidate_store import FILENAME as CANDIDATE, RuleCandidateStore
from core.rules.rule_v2_evidence import JournalState
from core.rules.rule_write_journal import PlanObservation
from desktop.rules.rule_local_session import LocalRuleSession
from desktop.rules.rule_native_anchor_write import NativeEnrollmentAnchor, OWNED_HEAD
from desktop.rules.rule_native_artifact_write import NativeGenesisFiles
from desktop.rules.rule_native_profile import _needed, hold_existing_profile
from desktop.rules.rule_owned_journal import OwnedV2Journal
from desktop.rules.rule_owner_anchor import Phase
from desktop.rules.rule_owner_enrollment import enroll_local_rule_owner, release_admitted
from desktop.rules.rule_runtime_ports import DesktopWriterLease, NativeRuleRuntimePorts


_FAILURE = (AttributeError, OSError, RuntimeError, TypeError, ValueError)
_CONFIRM_SECONDS = 90


def _current_plan(epoch):
    return PlanObservation.from_plans(power_plans.list_plans(), epoch)


@contextmanager
def _owned_journal(profile, before_publication):
    with (NativeGenesisFiles(profile).hold_verified() as genesis,
          NativeEnrollmentAnchor(profile).open_owned_values(before_publication) as (get, set_exact)):
        yield OwnedV2Journal(profile, genesis, get, set_exact)


class OwnedRuleRuntime:
    """Production runtime adapter. Only its guarded controller can write power."""

    def __init__(self, *, lease, app_guard, legacy, visibility, ready, mark_unknown):
        _needed(release_admitted() and type(lease) is DesktopWriterLease and lease.machine_wide)
        self._visibility, self._app_guard = visibility, app_guard
        self._ready, self._mark_unknown = ready, mark_unknown
        self._access = self._profile = self._pending = self._consent = self._publish_fence = None
        self._fault = False
        self._ports = NativeRuleRuntimePorts(
            lease=lease, app_guard=self._guard, legacy=legacy,
            read_candidate=lambda: RuleCandidateStore(data_directory() / CANDIDATE).read(),
            read_interlock=self._flags, begin=self._begin, submit=self._submit,
            confirmed=self._confirm, unknown=self._unknown, before_enable=self._arm,
        )
        self.controller = self._ports.controller

    def admitted(self):
        # Not an authorization sample; all writes acquire and maintain the
        # genuine profile, lease and owned history again inside _guard.
        return release_admitted() and not self._fault

    @contextmanager
    def _guard(self):
        with self._app_guard() as allowed:
            if allowed is not True or not self.admitted():
                yield False
                return
            epoch = self._visibility()
            if type(epoch) is not int:
                yield False
                return

            def fence():
                _needed(self._visibility() == epoch and self.admitted())
                if self._consent is not None:
                    thread, accepted_epoch, deadline = self._consent
                    _needed(thread == get_ident() and epoch == accepted_epoch and time.monotonic() < deadline)

            with hold_existing_profile() as profile, _owned_journal(profile, lambda _: fence()) as journal:
                fence()
                self._access, self._profile, self._publish_fence = journal, profile, fence
                try:
                    yield True
                finally:
                    self._access = self._profile = self._publish_fence = None

    def _journal(self):
        self._ports._assert_guard()
        _needed(self._access is not None)
        return self._access

    def _flags(self):
        current = self._journal().observe()
        _needed(current == self._ready and self._pending is None)
        return current.declaration.state is JournalState.PENDING, self._fault

    @contextmanager
    def confirmation_scope(self, epoch, deadline):
        _needed(self._consent is None)
        self._consent = get_ident(), epoch, deadline
        try:
            yield
        finally:
            self._consent = None

    def _arm(self, reviewed):
        _needed(self._consent is not None and not self._pending)
        journal = self._journal()
        try:
            if self._ready.phase is Phase.ENROLLED_UNARMED:
                self._ready = journal.arm(self._ready)
            else:
                _needed(journal.observe() == self._ready and self._ready.phase is Phase.EVER_ELIGIBLE)
            self._publish_fence()
            return True
        except _FAILURE:
            self._unknown(None)
            return False

    def _begin(self, target, expected):
        _needed(self._pending is None)
        self._pending = self._journal().begin(self._ready, target, expected)

    def _submit(self, target, expected):
        _needed(self._pending is not None and self._journal().observe() == self._pending
                and self._pending.declaration.target == target and self._pending.declaration.expected == expected)
        _needed(power_plans.get_active_plan_id() == expected)
        self._ports._verify_candidate_evidence()
        if self._ports._path_decision() is True:
            with self._ports._hold_final_path_evidence() as verify:
                _needed(power_plans.get_active_plan_id() == expected)
                _needed(self._profile.verify_caller() is True)
                verify()
                _needed(self._profile.verify_caller() is True)
                self._publish_fence()
                system.powercfg("/setactive", target)
                # Keep the native process/image leases through the actual
                # independent read-back. The driver's original read still
                # separately confirms the pending durable record.
                _needed(power_plans.get_active_plan_id() == target)
            return
        # The external plan query and candidate re-read can be slow; only fresh matching-process
        # evidence after it may authorize entry or restore. These sequential
        # Windows observations are not an atomic compare-and-swap.
        self._ports._verify_process_evidence()
        # The active-plan command can finish after a lock/disconnect that
        # has not reached the application visibility event yet. Recheck the
        # actual calling token and input desktop while the profile is held.
        _needed(self._profile.verify_caller() is True)
        self._publish_fence()
        # Automatically authorized native low-privilege operation, never an
        # administrator helper or unconditional start of the next write.
        system.powercfg("/setactive", target)

    def _confirm(self, observed):
        _needed(self._pending is not None)
        self._ready = self._journal().confirm(self._pending, observed)
        self._pending = None

    def _unknown(self, target):
        self._fault = True
        self._mark_unknown(target)


class DesktopOwnedRuleSetup:
    """Factory owned by the actual desktop lifecycle and its original lease."""

    def __init__(self, *, lease, app_guard, legacy, visibility, confirm, mark_unknown):
        _needed(release_admitted() and type(lease) is DesktopWriterLease and lease.machine_wide)
        self.lease, self.guard, self.legacy = lease, app_guard, legacy
        self.visibility, self.confirm, self.mark_unknown = visibility, confirm, mark_unknown
        self._lock, self._used = Lock(), False

    @contextmanager
    def _admit(self):
        with self.lease.operation() as owned:
            _needed(owned is True and self.lease.machine_wide and self.lease._bound is False)
            with self.guard() as allowed:
                _needed(allowed is True and not self.legacy.handoff_evidence()[2])
                yield

    @staticmethod
    def _key(profile):
        return profile.snapshot, profile.binding, profile.caller, profile.security

    def prepare(self):
        """Initiate/review owner history; never selects or starts monitoring."""
        if not release_admitted() or not self._lock.acquire(blocking=False):
            return "blocked", None
        publishing_recovery = False
        try:
            epoch = self.visibility()
            _needed(type(epoch) is int and not self._used)

            def check_visible():
                _needed(self.visibility() == epoch)

            with self._admit(), hold_existing_profile() as profile:
                check_visible()
                key = self._key(profile)
                new = NativeEnrollmentAnchor(profile).absent()
                if new:
                    # Before burning the new-owner history, the genuine
                    # disabled candidate must exist and be valid on this PC.
                    # Stage after enrollment is guarded against legacy writes.
                    candidate_store = RuleCandidateStore(data_directory() / CANDIDATE)
                    revision, candidate = candidate_store.read()
                    _needed(revision is not None and candidate is not None and
                            review_activation(candidate, power_plans.list_plans())["status"] == "review_ready")
                    _needed(candidate_store.read() == (revision, candidate))
            if new:
                @contextmanager
                def enrolling():
                    with self.guard() as allowed:
                        # Re-open, including after the native prompt, under
                        # the same real application writer exclusion.
                        yield (allowed is True and not self.legacy.handoff_evidence()[2]
                               and candidate_store.read() == (revision, candidate))

                status = enroll_local_rule_owner(writer_lease=self.lease, app_guard=enrolling,
                                                 visible_epoch=self.visibility, confirm_in_native_window=self.confirm)
                if status != "enrolled_unarmed":
                    return status, None

            expires = time.monotonic() + _CONFIRM_SECONDS

            def still_consented():
                check_visible()
                _needed(time.monotonic() < expires)

            with (self._admit(), hold_existing_profile() as profile,
                  _owned_journal(profile, lambda _: still_consented()) as journal):
                _needed(self._key(profile) == key)
                position = journal.observe()
                if not new:
                    observation = _current_plan(epoch)
                else:
                    _needed(position.phase is Phase.ENROLLED_UNARMED)
                still_consented()

            if not new:
                name = " ".join(dict(observation.inventory)[observation.active].split())[:100]
                if self.confirm("核对多规则历史", f"当前电源计划：{name}。仅保留并确认当前计划，"
                                "不会重放先前请求、恢复旧计划或启用多规则。") is not True:
                    return "cancelled", None
                with self._admit(), hold_existing_profile() as profile:
                    def before_reconciliation_publication(field):
                        still_consented()
                        if field == OWNED_HEAD:
                            # A staged inactive-slot flush may take long enough
                            # for another actor to change what the user saw.
                            _needed(_current_plan(epoch) == observation)
                            _needed(profile.verify_caller() is True)
                        still_consented()

                    with _owned_journal(profile, before_reconciliation_publication) as journal:
                        _needed(self._key(profile) == key and journal.observe() == position
                                and observation == _current_plan(epoch))
                        profile.verify()
                        still_consented()
                        if position.phase is Phase.EVER_ELIGIBLE:
                            publishing_recovery = not position.declaration.genesis
                            position = journal.acknowledge_current(position, observation)
                            still_consented()

            still_consented()
            # No app lock/lease is re-entered here. bind() atomically rejects
            # another controller; its first live guard rechecks the exact
            # stored position before review or any side effect.
            runtime = OwnedRuleRuntime(lease=self.lease, app_guard=self.guard, legacy=self.legacy,
                                       visibility=self.visibility, ready=position, mark_unknown=self.mark_unknown)
            self._used = True
            return "prepared", LocalRuleSession(runtime, admitted=runtime.admitted,
                                                visible=lambda: self.visibility() is not None,
                                                native_confirm=self.confirm, visibility_epoch=self.visibility)
        except _FAILURE:
            return ("enrollment_unconfirmed" if publishing_recovery else "blocked"), None
        finally:
            self._lock.release()
