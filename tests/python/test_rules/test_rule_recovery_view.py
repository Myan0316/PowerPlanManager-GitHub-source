"""Local journal projection: no Windows operations and no recovery mutation."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import support
from core.rules.rule_write_journal import FILENAME, MAX_BYTES, PlanObservation, RuleWriteJournal
from desktop.rules.rule_recovery_view import PROVENANCE_FILENAME, review_rule_recovery


A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


class RuleRecoveryViewTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.marker = self.root / PROVENANCE_FILENAME
        self.journal = self.root / FILENAME

    def record(self, *, state="pending", expected=A, target=B, observed=None):
        self.journal.write_text(json.dumps({
            "version": 1, "instance": "a" * 32, "state": state,
            "expected": expected, "target": target, "observed": observed,
        }), encoding="utf-8")

    @staticmethod
    def observe(active):
        return PlanObservation.from_plans(
            [{"id": guid, "name": name, "active": guid == active}
             for guid, name in ((A, "Balanced"), (B, "游戏"), (C, "Quiet"))],
            generation=4,
        )

    def preview(self, observation=None):
        with (patch.object(RuleWriteJournal, "_lock", side_effect=AssertionError("read-only projection locked")),
              patch.object(RuleWriteJournal, "_write", side_effect=AssertionError("projection wrote")),
              patch.object(RuleWriteJournal, "reconcile", side_effect=AssertionError("projection reconciled"))):
            result = review_rule_recovery(observation, root=self.root)
        self.assertIs(result["read_only"], True)
        self.assertIs(result["acknowledgement_available"], False)
        self.assertIs(result["activation_available"], False)
        self.assertNotIn("token", result)
        return result

    def test_pending_current_expected_target_or_other_never_claims_success(self):
        self.record()
        self.marker.write_bytes(b"an unverified marker, not ownership evidence")
        exact = self.journal.read_bytes(), self.marker.read_bytes()
        for guid, name, comparison in ((A, "Balanced", "matches_expected"),
                                       (B, "游戏", "matches_target"),
                                       (C, "Quiet", "differs")):
            with self.subTest(guid=guid):
                view = self.preview(self.observe(guid))
                self.assertEqual(view["status"], "unverified_history")
                self.assertEqual(view["provenance"], "unverified")
                self.assertEqual(view["current_plan"], {"id": guid, "name": name})
                self.assertEqual(view["comparison"], comparison)
                self.assertEqual(view["historical_outcome"], "unverified")
                self.assertEqual(view["history"], {
                    "state": "pending", "expected_plan_id": A, "target_plan_id": B,
                    "recorded_observed_plan_id": None,
                })
        self.assertEqual((self.journal.read_bytes(), self.marker.read_bytes()), exact)
        self.assertEqual(set(self.root.iterdir()), {self.marker, self.journal})

    def test_current_snapshot_must_be_canonical_and_complete(self):
        self.record()
        for observation in (None, [{"id": B, "name": "Game", "active": True}],
                            PlanObservation(B, (), 0), PlanObservation(B, ((A, "A"),), 0),
                            PlanObservation(B, ((B, "A"), (B, "B")), 0),
                            PlanObservation(B, ((B, 1),), 0),
                            PlanObservation(B, ((B, "B"),), True)):
            with self.subTest(observation=observation):
                view = self.preview(observation)
                self.assertEqual(view["status"], "unverified_history")
                self.assertEqual(view["provenance"], "missing")
                self.assertIsNone(view["current_plan"])
                self.assertEqual(view["comparison"], "unavailable")

    def test_valid_historical_confirmed_and_baseline_are_observations_only(self):
        self.record(state="confirmed", observed=B)
        confirmed = self.preview(self.observe(B))
        self.assertEqual(confirmed["history"]["recorded_observed_plan_id"], B)
        self.assertEqual(confirmed["historical_outcome"], "unverified")
        self.record(state="reconciled", expected=None, target=None, observed=A)
        baseline = self.preview(self.observe(B))
        self.assertEqual(baseline["history"]["recorded_observed_plan_id"], A)
        self.assertEqual(baseline["comparison"], "no_attempt")
        self.assertEqual(baseline["historical_outcome"], "unverified")

    def test_absence_and_missing_history_are_distinct_and_never_create_files(self):
        empty = self.preview(self.observe(A))
        self.assertEqual((empty["status"], empty["provenance"]), ("no_history", "not_present"))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(review_rule_recovery(root=self.root / "absent")["status"], "no_history")
        self.assertFalse((self.root / "absent").exists())
        self.marker.write_bytes(b"present")
        missing = self.preview()
        self.assertEqual((missing["status"], missing["provenance"]), ("missing_journal", "unverified"))
        self.assertEqual(list(self.root.iterdir()), [self.marker])

    def test_empty_malformed_oversized_and_duplicate_fields_are_not_absence(self):
        for raw in (b"", b"not-json", b"x" * (MAX_BYTES + 1), b'{"version":1,"version":1}'):
            with self.subTest(length=len(raw)):
                self.journal.write_bytes(raw)
                view = self.preview(self.observe(A))
                self.assertEqual(view["status"], "invalid_journal")
                self.assertIsNone(view["history"])
                self.assertEqual(self.journal.read_bytes(), raw)

    def test_invalid_provenance_file_does_not_grant_authority(self):
        self.record()
        self.marker.write_bytes(b"")
        for kind in ("empty", "directory"):
            with self.subTest(kind=kind):
                view = self.preview(self.observe(B))
                self.assertEqual((view["status"], view["provenance"]), ("invalid_provenance", "invalid"))
                self.assertIsNone(view["history"])
            if kind == "empty":
                self.marker.unlink()
                self.marker.mkdir()

    def test_nonordinary_root_or_linked_journal_is_not_accepted(self):
        self.record()
        self.assertEqual(review_rule_recovery(root=self.journal)["status"], "history_unavailable")
        payload = self.root / "payload"
        self.journal.replace(payload)
        try:
            os.link(payload, self.journal)
        except OSError as error:
            self.skipTest(f"Hard-link fixture unavailable: {type(error).__name__}")
        view = self.preview()
        self.assertEqual(view["status"], "invalid_journal")
        self.assertIsNone(view["history"])

    def test_observed_marker_or_journal_change_invalidates_snapshot(self):
        startup = RuleWriteJournal.startup
        for file_under_test in (self.journal, self.marker):
            with self.subTest(file=file_under_test.name):
                self.record()
                self.marker.write_bytes(b"before")

                def changed(journal, **options):
                    result = startup(journal, **options)
                    file_under_test.write_bytes(b"changed during view")
                    return result

                with patch.object(RuleWriteJournal, "startup", autospec=True, side_effect=changed):
                    view = self.preview(self.observe(B))
                self.assertEqual(view["status"], "history_changed")
                self.assertIsNone(view["history"])
