"""Private local composition for initial unarmed v2 automatic-rule history.

Enrollment does not enable a rule or change a plan. It must remain unreachable
until startup understands the owned v2 record and ordinary Windows admission
is independently proven. No user-controlled flag, elevation or legacy escape.
"""

from contextlib import contextmanager
import json
import time
from uuid import uuid4

from core.power import power_plans
from core.rules.rule_v2_evidence import parse_journal_bytes, parse_marker_bytes
from core.rules.rule_write_journal import PlanObservation
from desktop.rules.rule_native_anchor_write import NativeEnrollmentAnchor
from desktop.rules.rule_native_artifact_write import JOURNAL, MARKER, NativeGenesisFiles
from desktop.rules.rule_native_profile import hold_existing_profile, _needed
from desktop.rules.rule_owner_anchor import ArtifactStatus, Disposition, JournalEvidence, MarkerEvidence, Phase
from desktop.rules.rule_owner_anchor import classify_ownership, read_anchor
from desktop.rules.rule_runtime_ports import DesktopWriterLease


_RELEASE_ADMITTED = False
_MAX_CONFIRMATION_AGE = 90


def release_admitted():
    return _RELEASE_ADMITTED is True


def _wire(**fields):
    return (json.dumps({"version": 2, **fields}, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _publish_genesis(profile, anchor, files, observation, verify, still_consented):
    owner_id = uuid4().hex
    marker = _wire(owner_id=owner_id, profile_binding=profile.binding)
    journal = _wire(owner_id=owner_id, instance=uuid4().hex, state="reconciled",
                    expected=None, target=None, observed=observation.active)
    m, j = parse_marker_bytes(marker), parse_journal_bytes(journal)

    def owner_data(phase, genesis=None):
        return _wire(phase=phase.value, owner_id=owner_id, profile_binding=profile.binding,
                     genesis_revision=genesis)

    def disposition():
        return classify_ownership(read_anchor(anchor), trusted_profile_binding=profile.binding,
                                  marker=MarkerEvidence(ArtifactStatus.BOUND, m.owner_id, m.profile_binding),
                                  journal=JournalEvidence(ArtifactStatus.BOUND, j.owner_id, j.revision, j.genesis))

    # First persist the independent key, so even missing or invalid files are
    # never misclassified as a virgin installation after power loss.
    verify()
    with anchor.create_new(still_consented) as put:
        verify()
        put(owner_data(Phase.PROVISIONING_UNARMED))
        leaves = (files.create(MARKER, marker, verify, still_consented),
                  files.create(JOURNAL, journal, verify, still_consented))
        # Load both the actual independent record and both retained exact
        # files. The latter stay share-locked until after anchor publication.
        with files.hold_verified(leaves) as opened:
            _needed((opened.marker, opened.journal) == (marker, journal)
                    and disposition() is Disposition.PROVISIONING_INCOMPLETE)
            verify()
            put(owner_data(Phase.ENROLLED_UNARMED, j.revision))
            _needed(disposition() is Disposition.OWNED_UNARMED_GENESIS)
            verify()


@contextmanager
def _admit(lease, guard):
    with lease.operation() as owned:
        _needed(owned is True and lease._bound is False)
        with guard() as allowed:
            _needed(allowed is True)
            yield


def enroll_local_rule_owner(*, writer_lease, app_guard, visible_epoch, confirm_in_native_window):
    """Private desktop entry with trusted guard and native-visible consent.

    The guard must serialize all power/candidate writes and verify legacy
    stopped, no pending/unknown recovery, and the trusted desktop lifecycle.
    The visibility callback is process-owned (not JSON): None or a monotonically
    increasing visible epoch that changes on every hide/show/close.
    Future composition must recognize v2 at startup before enabling this route.
    """
    if _RELEASE_ADMITTED is not True or type(writer_lease) is not DesktopWriterLease:
        return "blocked"

    attempted = False
    try:
        epoch = visible_epoch()
        _needed(type(epoch) is int and epoch >= 0)

        def check_window():
            current = visible_epoch()
            _needed(type(current) is int and current == epoch)

        def profile_key(profile):
            return profile.snapshot, profile.binding, profile.caller, profile.security

        with _admit(writer_lease, app_guard), hold_existing_profile() as profile:
            check_window()
            identity = profile_key(profile)
            _needed(NativeEnrollmentAnchor(profile).absent() and NativeGenesisFiles(profile).absent())
            observation = PlanObservation.from_plans(power_plans.list_plans(), epoch)
            profile.verify()
            check_window()
        expires = time.monotonic() + _MAX_CONFIRMATION_AGE
        check_window()
        if confirm_in_native_window("准备本机多条自动切换规则",
                                    "仅为当前 Windows 用户创建初始恢复记录。不会启用任何规则，也不会改变当前电源计划。") is not True:
            return "cancelled"

        def still_consented():
            check_window()
            _needed(time.monotonic() < expires)

        with _admit(writer_lease, app_guard), hold_existing_profile() as profile:
            def verify():
                still_consented()
                profile.verify()
                _needed(power_plans.get_active_plan_id() == observation.active)
                profile.verify()
                still_consented()

            _needed(profile_key(profile) == identity
                    and PlanObservation.from_plans(power_plans.list_plans(), epoch) == observation)
            anchor, files = NativeEnrollmentAnchor(profile), NativeGenesisFiles(profile)
            _needed(anchor.absent() and files.absent())
            verify()
            attempted = True
            _publish_genesis(profile, anchor, files, observation, verify, still_consented)
        return "enrolled_unarmed"
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        # A write or close can fail after a state has reached persistent
        # storage. Never retry, repair, remove or claim verified enrollment.
        return "enrollment_unconfirmed" if attempted else "blocked"
