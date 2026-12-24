"""Controller tests: no real OS priority, affinity or protected-process writes."""

from pathlib import Path
import subprocess
import sys
from threading import Barrier, Thread
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from core.scheduling.process_priority import (ApplyConfirmation, Observation, Observed, Priority, ProcessIdentity,
                                   ProcessPriorityController, RestoreConfirmation, WriteOutcome)


OWNED = ProcessIdentity(42, 101)


class Port:
    def __init__(self, identity=OWNED, *, child=None):
        self.identity = identity
        self.priority = Priority.NORMAL
        self.state = Observed.LIVE
        self.before_write = None
        self.after_write = None
        self.reads = 0
        self.attempts = []
        self.writes = []
        self.child = child

    def snapshot(self):
        state = Observed.EXITED if self.child is not None and self.child.poll() is not None else self.state
        return Observation(state, self.identity, self.priority)

    def observe(self):
        self.reads += 1
        return self.snapshot()

    def write_if_current(self, expected, wanted):
        self.attempts.append((expected, wanted))
        if self.before_write is not None:
            verdict = self.before_write()
            if verdict is not None:
                return verdict
        now = self.snapshot()
        if now.state in (Observed.PROTECTED, Observed.DENIED):
            return WriteOutcome.DENIED
        if now != expected or now.state is not Observed.LIVE:
            return WriteOutcome.CHANGED
        self.writes.append((self.identity, self.priority, wanted))
        self.priority = wanted
        if self.after_write is not None:
            self.after_write()
        return WriteOutcome.WRITTEN


def apply_consent(controller):
    review = controller.preview_apply().review
    return ApplyConfirmation(review.revision, review.confirmation_text)


def restore_consent(controller):
    review = controller.preview_restore().review
    return RestoreConfirmation(review.revision, review.confirmation_text)


class ProcessPriorityTests(unittest.TestCase):
    def setUp(self):
        self.port = Port()
        self.now = 10_000
        self.control = ProcessPriorityController(self.port, OWNED, clock_ns=lambda: self.now)

    def test_exact_owned_read_apply_readback_and_restore_only_once(self):
        self.assertEqual(self.control.preview_restore().reason, "round_not_available")
        review = self.control.preview_apply().review
        self.assertEqual((review.identity, review.current, review.wanted),
                         (OWNED, Priority.NORMAL, Priority.BELOW_NORMAL))
        self.assertEqual(self.port.writes, [])
        yes = ApplyConfirmation(review.revision, "APPLY BELOW_NORMAL")
        result = self.control.apply(yes)
        self.assertEqual((result.status, result.observed), ("applied", Priority.BELOW_NORMAL))
        self.assertEqual(self.port.reads, 3)
        self.assertEqual(self.control.apply(yes).reason, "round_not_available")
        restore = restore_consent(self.control)
        self.assertEqual(restore.typed_text, "RESTORE NORMAL")
        self.assertEqual(len(self.port.writes), 1)
        result = self.control.restore(restore)
        self.assertEqual((result.status, result.observed), ("restored", Priority.NORMAL))
        self.assertEqual(self.control.restore(restore).reason, "round_not_available")
        self.assertEqual(self.port.reads, 6)
        self.assertEqual(self.port.writes, [(OWNED, Priority.NORMAL, Priority.BELOW_NORMAL),
                                           (OWNED, Priority.BELOW_NORMAL, Priority.NORMAL)])
        self.assertEqual([snap.identity for snap, _ in self.port.attempts], [OWNED, OWNED])

    def test_only_normal_can_start_and_protected_denied_unknown_or_replaced_are_not_written(self):
        cases = (
            (Observed.EXITED, OWNED, Priority.NORMAL, "exited"),
            (Observed.DENIED, OWNED, Priority.NORMAL, "denied"),
            (Observed.PROTECTED, OWNED, Priority.NORMAL, "protected"),
            (Observed.UNKNOWN, OWNED, Priority.NORMAL, "unknown"),
            (Observed.LIVE, ProcessIdentity(42, 102), Priority.NORMAL, "identity_changed"),
            (Observed.LIVE, OWNED, "high", "unknown"),
            (Observed.LIVE, OWNED, Priority.BELOW_NORMAL, "priority_changed"),
        )
        for state, identity, value, reason in cases:
            with self.subTest(reason=reason):
                port = Port(identity)
                port.state, port.priority = state, value
                control = ProcessPriorityController(port, OWNED)
                self.assertEqual(control.preview_apply().reason, reason)
                self.assertEqual(port.attempts, [])

    def test_current_revision_exact_typed_text_and_consent_class_required_for_each_action(self):
        self.assertEqual(self.control.apply(ApplyConfirmation("invented", "APPLY BELOW_NORMAL")).reason,
                         "review_required")
        older = apply_consent(self.control)
        apply_consent(self.control)
        self.assertEqual(self.control.apply(older).reason, "confirmation_mismatch")
        for make in (lambda consent: True, lambda consent: vars(consent),
                     lambda consent: RestoreConfirmation(consent.revision, consent.typed_text),
                     lambda consent: ApplyConfirmation(consent.revision, "apply below_normal")):
            valid = apply_consent(self.control)
            self.assertEqual(self.control.apply(make(valid)).reason, "confirmation_mismatch")
            self.assertEqual(self.control.apply(valid).reason, "review_required")
            self.assertEqual(self.port.attempts, [])
        yes = apply_consent(self.control)
        self.assertEqual(self.control.apply(yes).status, "applied")
        back = restore_consent(self.control)
        self.assertEqual(self.control.restore(ApplyConfirmation(back.revision, back.typed_text)).reason,
                         "confirmation_mismatch")
        self.assertEqual(self.port.writes, [(OWNED, Priority.NORMAL, Priority.BELOW_NORMAL)])

    def test_review_expiry_clock_rollback_and_clock_during_final_read(self):
        consent = apply_consent(self.control)
        self.now -= 1
        self.assertEqual(self.control.apply(consent).reason, "review_expired")
        consent = apply_consent(self.control)
        self.now += 15_000_000_000
        self.assertEqual(self.control.apply(consent).reason, "review_expired")
        consent = apply_consent(self.control)
        original = self.port.observe

        def slow_read():
            self.now += 15_000_000_000
            return original()

        self.port.observe = slow_read
        self.assertEqual(self.control.apply(consent).reason, "review_expired")
        self.assertEqual(self.port.attempts, [])

    def test_apply_rechecks_live_identity_and_value_before_entering_writer(self):
        consent = apply_consent(self.control)
        self.port.identity = ProcessIdentity(OWNED.pid, OWNED.creation_marker + 1)
        self.assertEqual(self.control.apply(consent).reason, "identity_changed")
        self.assertEqual(self.port.attempts, [])

    def test_restore_refuses_reused_pid_exited_protected_unknown_and_external_change(self):
        for state, pid, observed, reason in ((Observed.EXITED, OWNED, Priority.BELOW_NORMAL, "exited"),
                                             (Observed.LIVE, ProcessIdentity(42, 102), Priority.BELOW_NORMAL, "identity_changed"),
                                             (Observed.PROTECTED, OWNED, Priority.BELOW_NORMAL, "protected"),
                                             (Observed.DENIED, OWNED, Priority.BELOW_NORMAL, "denied"),
                                             (Observed.LIVE, OWNED, None, "unknown"),
                                             (Observed.LIVE, OWNED, Priority.NORMAL, "priority_changed")):
            with self.subTest(reason=reason):
                port = Port()
                control = ProcessPriorityController(port, OWNED)
                self.assertEqual(control.apply(apply_consent(control)).status, "applied")
                consent = restore_consent(control)
                port.state, port.identity, port.priority = state, pid, observed
                self.assertEqual(control.restore(consent).reason, reason)
                self.assertEqual(len(port.attempts), 1)
                port.state, port.identity, port.priority = Observed.LIVE, OWNED, Priority.BELOW_NORMAL
                self.assertEqual(control.preview_restore().reason, "round_not_available")

    def test_race_at_conditional_restore_boundary_cannot_overwrite_external_value(self):
        self.assertEqual(self.control.apply(apply_consent(self.control)).status, "applied")
        consent = restore_consent(self.control)

        def external_change():
            self.port.priority = Priority.NORMAL

        self.port.before_write = external_change
        self.assertEqual(self.control.restore(consent).reason, "not_written_changed")
        self.assertEqual(len(self.port.attempts), 2)
        self.assertEqual(len(self.port.writes), 1)

    def test_conditional_denial_is_no_write_but_unknown_status_is_not_proof(self):
        for verdict, status, reason in ((WriteOutcome.DENIED, "blocked", "not_written_denied"),
                                        (WriteOutcome.UNKNOWN, "unknown", "write_unverified"),
                                        (True, "unknown", "write_unverified")):
            with self.subTest(verdict=verdict):
                port = Port()
                control = ProcessPriorityController(port, OWNED)
                consent = apply_consent(control)
                port.before_write = lambda: verdict
                result = control.apply(consent)
                self.assertEqual((result.status, result.reason), (status, reason))
                self.assertEqual(len(port.attempts), 1)
                self.assertEqual(port.writes, [])
                self.assertEqual(control.preview_restore().reason, "round_not_available")

    def test_unknown_write_or_readback_stops_the_round_without_blind_restore(self):
        def ambiguous_write():
            raise TypeError("private exception after mutation")

        for after, reason in ((ambiguous_write, "write_unverified"),
                              (lambda: setattr(self.port, "priority", Priority.NORMAL), "readback_mismatch"),
                              (lambda: setattr(self.port, "identity", ProcessIdentity(42, 102)), "identity_changed"),
                              (lambda: setattr(self.port, "state", Observed.DENIED), "denied")):
            with self.subTest(reason=reason):
                self.setUp()
                consent = apply_consent(self.control)
                self.port.after_write = after
                result = self.control.apply(consent)
                self.assertEqual((result.status, result.reason), ("unknown", reason))
                self.assertEqual(self.control.preview_apply().reason, "round_not_available")
                self.assertEqual(self.control.preview_restore().reason, "round_not_available")
                self.assertEqual(len(self.port.writes), 1)

    def test_concurrent_confirmation_cannot_write_twice_in_one_controller(self):
        consent = apply_consent(self.control)
        together = Barrier(2)
        results = []

        def apply():
            together.wait(timeout=5)
            results.append(self.control.apply(consent).status)

        threads = [Thread(target=apply) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sorted(results), ["applied", "blocked"])
        self.assertEqual(len(self.port.writes), 1)

    def test_owned_real_child_exit_after_review_never_enters_writer(self):
        # The retained Popen object supplies actual liveness. The marker and
        # priority values are fixtures, not a native Windows priority test.
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        try:
            identity = ProcessIdentity(child.pid, 101)
            port = Port(identity, child=child)
            control = ProcessPriorityController(port, identity)
            self.assertEqual(control.apply(apply_consent(control)).status, "applied")
            consent = restore_consent(control)
            child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0)
            self.assertEqual(control.restore(consent).reason, "exited")
            self.assertEqual(port.attempts, [(Observation(Observed.LIVE, identity, Priority.NORMAL), Priority.BELOW_NORMAL)])
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)


if __name__ == "__main__":
    unittest.main()
