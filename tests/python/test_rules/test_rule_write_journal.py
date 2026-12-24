"""File-backed journal tests. No power-plan commands are executed."""
from copy import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import support
from core.rules import rule_write_journal as journal

A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / journal.FILENAME
        self.record = journal.RuleWriteJournal(self.path)
        self.active, self.generation, self.label = A, 3, "Balanced"

    def observe(self):
        plans = [dict(id=guid, name=label, active=guid == self.active)
                 for guid, label in ((A, self.label), (B, "Game"), (C, "Quiet"))]
        return journal.PlanObservation.from_plans(plans, self.generation)

    def initialize(self):
        self.record.initialize(self.observe, known_active=False,
                               choice=journal.LocalJournalChoice.INITIALIZE_NEW)

    def acknowledge(self, store, review):
        store.reconcile(review, self.observe, choice=journal.LocalJournalChoice.ACKNOWLEDGE_CURRENT)

    def test_virgin_missing_versus_disappeared_history_requires_explicit_choice(self):
        self.assertEqual(self.record.startup(known_active=False).status, "uninitialized")
        self.assertEqual(self.record.startup(known_active=True).status, "missing_active_journal")
        self.assertEqual(self.record.startup(known_active=None).status, "invalid_provenance")
        self.assertEqual(list(self.path.parent.iterdir()), [])
        with self.assertRaises(ValueError):
            self.record.initialize(self.observe, known_active=False)
        with self.assertRaises(ValueError):
            self.record.initialize(self.observe, known_active=True,
                                   choice=journal.LocalJournalChoice.INITIALIZE_NEW)
        self.initialize()
        self.path.unlink()
        with self.assertRaises(ValueError):
            self.record.begin(B, A)
        self.assertEqual(self.record.startup(known_active=True).status, "missing_active_journal")

    def test_pending_is_complete_before_submission_then_confirm_uses_live_identity(self):
        self.initialize()
        receipt = self.record.begin(B, A)
        observed = self.record.startup(known_active=True)
        self.assertEqual(observed.revision, receipt.revision)
        self.assertEqual((observed.record.state, observed.record.target, observed.record.observed),
                         ("pending", B, None))
        with self.assertRaises(ValueError):
            self.record.confirm(copy(receipt), B)
        self.record.confirm(receipt, B)
        self.assertEqual(self.record.startup(known_active=True).record.state, "confirmed")
        with self.assertRaises(ValueError):
            self.record.confirm(receipt, B)

    def test_restart_before_or_after_os_write_never_infers_pending_authority(self):
        for active in (A, B, C):
            with self.subTest(active=active):
                if self.path.exists():
                    self.path.unlink()
                self.record = journal.RuleWriteJournal(self.path)
                self.initialize()
                old = self.record.begin(B, A)
                self.active = active
                reopened = journal.RuleWriteJournal(self.path)
                startup = reopened.startup(known_active=True)
                self.assertEqual(startup.status, "reconciliation_required")
                self.assertEqual(startup.record.state, "pending")
                with self.assertRaises(ValueError):
                    reopened.begin(B, A)
                with self.assertRaises(ValueError):
                    reopened.confirm(old, B)
                prior = self.path.read_bytes()
                review = reopened.review_reconciliation(self.observe)
                self.assertEqual(prior, self.path.read_bytes())
                self.acknowledge(reopened, review)
                record = reopened.startup(known_active=True).record
                self.assertEqual((record.state, record.observed), ("reconciled", active))
                with self.assertRaises(ValueError):
                    self.record.confirm(old, B)

    def test_even_confirmed_restart_does_not_rearm(self):
        self.initialize()
        self.record.confirm(self.record.begin(B, A), B)
        reopened = journal.RuleWriteJournal(self.path)
        self.assertEqual(reopened.startup(known_active=True).status, "reconciliation_required")
        with self.assertRaises(ValueError):
            reopened.begin(A, B)

    def test_unknown_readback_preserves_marker_and_blocks_replay(self):
        self.initialize()
        pending = self.record.begin(B, A)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.record.confirm(pending, A)
        with self.assertRaises(ValueError):
            self.record.confirm(pending, B)
        with self.assertRaises(ValueError):
            self.record.begin(B, A)
        self.assertEqual(self.path.read_bytes(), before)

    def test_changed_generation_name_plan_or_exact_journal_bytes_requires_new_review(self):
        for changed in ("generation", "label", "active", "bytes"):
            with self.subTest(changed=changed):
                if self.path.exists():
                    self.path.unlink()
                self.record = journal.RuleWriteJournal(self.path)
                self.initialize()
                self.record.begin(B, A)
                reopened = journal.RuleWriteJournal(self.path)
                reviewed = reopened.review_reconciliation(self.observe)
                if changed == "generation":
                    self.generation += 1
                elif changed == "label":
                    self.label += " new"
                elif changed == "active":
                    self.active = B
                else:
                    self.path.write_bytes(self.path.read_bytes() + b" ")
                before = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    self.acknowledge(reopened, reviewed)
                self.assertEqual(self.path.read_bytes(), before)
                with self.assertRaises(ValueError):
                    reopened.begin(A, B)
                self.acknowledge(reopened, reopened.review_reconciliation(self.observe))

    def test_before_and_after_publish_faults_do_not_get_replayed(self):
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                if self.path.exists():
                    self.path.unlink()
                self.record = journal.RuleWriteJournal(self.path)
                self.initialize()
                publish = journal._publish

                def interrupted(source, target, *, create):
                    if phase == "after":
                        publish(source, target, create=create)
                    raise OSError("crash at publication boundary")

                with patch.object(journal, "_publish", side_effect=interrupted):
                    with self.assertRaises(OSError):
                        self.record.begin(B, A)
                state = journal.RuleWriteJournal(self.path).startup(known_active=True)
                self.assertEqual(state.record.state, "pending" if phase == "after" else "reconciled")
                with self.assertRaises(ValueError):
                    self.record.begin(B, A)
                self.assertFalse(list(self.path.parent.glob("*.tmp")))

    def test_failed_confirmation_is_pending_or_confirmed_but_restart_blocks_both(self):
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                if self.path.exists():
                    self.path.unlink()
                self.record = journal.RuleWriteJournal(self.path)
                self.initialize()
                intent = self.record.begin(B, A)
                publish = journal._publish

                def interrupted(source, target, *, create):
                    if phase == "after":
                        publish(source, target, create=create)
                    raise OSError("post-write journal failure")

                with patch.object(journal, "_publish", side_effect=interrupted):
                    with self.assertRaises(OSError):
                        self.record.confirm(intent, B)
                state = journal.RuleWriteJournal(self.path).startup(known_active=True)
                self.assertEqual(state.status, "reconciliation_required")
                self.assertEqual(state.record.state, "confirmed" if phase == "after" else "pending")
                with self.assertRaises(ValueError):
                    self.record.confirm(intent, B)

    def test_malformed_unknown_oversized_and_forged_fields_are_not_absence(self):
        self.initialize()
        good = json.loads(self.path.read_bytes())
        for raw in (b"broken", b"x" * (journal.MAX_BYTES + 1),
                    b'{"version":1,"version":1}', json.dumps(dict(good, version=2)).encode(),
                    json.dumps(dict(good, state="confirmed", expected=A, target=B)).encode(),
                    json.dumps(dict(good, instance=False)).encode()):
            with self.subTest(raw=raw[:50]):
                self.path.write_bytes(raw)
                self.assertEqual(self.record.startup(known_active=False).status, "invalid_journal")
                with self.assertRaises(ValueError):
                    self.record.review_reconciliation(self.observe)
                self.assertEqual(self.path.read_bytes(), raw)

    def test_initialization_cannot_replace_existing_or_uncooperative_created_journal(self):
        self.initialize()
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.initialize()
        self.assertEqual(self.path.read_bytes(), before)
        self.path.unlink()

        def raced_observe():
            self.path.write_bytes(b"do not overwrite")
            return self.observe()

        with self.assertRaises(OSError):
            self.record.initialize(raced_observe, known_active=False,
                                   choice=journal.LocalJournalChoice.INITIALIZE_NEW)
        self.assertEqual(self.path.read_bytes(), b"do not overwrite")
        with self.assertRaises(ValueError):
            self.record.begin(B, A)

    def test_cooperating_store_cannot_race_or_use_guessed_reconciliation(self):
        self.initialize()
        second = journal.RuleWriteJournal(self.path)
        review = second.review_reconciliation(self.observe)
        with self.assertRaises(ValueError):
            self.acknowledge(second, copy(review))
        with self.assertRaises(ValueError):
            self.acknowledge(second, review)
        review = second.review_reconciliation(self.observe)
        with self.record._lock():
            with self.assertRaises(ValueError):
                self.acknowledge(second, review)
        self.acknowledge(second, review)
        with self.assertRaises(ValueError):
            self.record.begin(B, A)
        self.assertEqual(second.begin(B, A).expected, A)

    def test_incomplete_observation_is_not_recovery(self):
        self.initialize()
        self.record.begin(B, A)
        with self.assertRaises(ValueError):
            self.record.review_reconciliation(lambda: journal.PlanObservation(A, (), 4))
        self.assertEqual(self.record.startup(known_active=True).record.state, "pending")


if __name__ == "__main__":
    unittest.main()
