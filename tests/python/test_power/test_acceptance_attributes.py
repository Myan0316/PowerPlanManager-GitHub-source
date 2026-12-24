"""Acceptance-gate regressions using pure snapshots; no Windows system writes.

These prove rejection/stop behavior of the harness. Actual native import
side-effects and restoration still require the Windows acceptance report.
"""

import copy
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

WINDOWS_TESTS = Path(__file__).resolve().parents[2] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    from power_cases import power_acceptance as acceptance


class AttributeGateTests(unittest.TestCase):
    def setUp(self):
        self.baseline = {"": {"present": False}, "group": {"present": False},
                         "group\\setting": {"present": True, "kind": 4, "value": 1}}
        self.current = {**copy.deepcopy(self.baseline), "StagingImport": {"present": False}}
        self.empty = {"status": "OBSERVED", "path_sha256": acceptance.digest(b"StagingImport"),
                      "subkey_count": 0, "value_count": 0, "empty_key": True, "values": [],
                      "value_details_truncated": False, "symbolic_link_marker_observed": False,
                      "key_metadata_stable_during_read": True, "new_node_link_target_followed": False,
                      "registry_writes": False, "root_node_added_since_comparison": True}
        self.proof = {"status": "CONFIRMED", "kind": "direct_trusted_powercfg_import",
                      "command_returncode": 0, "input_backup_sha256_verified": True,
                      "new_guid_registered_before_write": True, "imported_plan_values_verified": True,
                      "original_plan_state_verified": True, "original_active_preserved": True,
                      "empty_staging_container_observed": True,
                      "baseline_registry_sha256": acceptance.digest(acceptance.canonical(self.baseline)),
                      "post_import_registry_sha256": acceptance.digest(acceptance.canonical(self.current))}

    def gate(self, current=None, proof=None, diagnostic=None):
        return acceptance.attribute_gate(self.baseline, self.current if current is None else current,
                                         self.proof if proof is None else proof,
                                         self.empty if diagnostic is None else diagnostic)

    def test_exact_state_needs_no_exception_and_explained_state_retains_raw_difference(self):
        exact = acceptance.attribute_gate(self.baseline, self.baseline)
        self.assertEqual("PASS", exact["status"])
        explained = self.gate()
        self.assertEqual("PASS", explained["status"])
        self.assertFalse(explained["registry_structure_exactly_unchanged"])
        self.assertTrue(explained["original_nodes_and_attributes_exactly_unchanged"])
        diff = acceptance.attribute_difference(self.baseline, self.current)
        self.assertFalse(diff["exactly_unchanged"])
        self.assertEqual(1, diff["added_nodes"])
        self.assertEqual("node_added_without_attributes", diff["differences"][0]["category"])

    def test_name_and_empty_state_without_native_proof_are_rejected(self):
        self.assertEqual("FAILED", acceptance.attribute_gate(self.baseline, self.current, None, self.empty)["status"])
        for field, bad_value in [("status", "UNCONFIRMED"), ("kind", "product_import"),
                                 ("command_returncode", 1), ("baseline_registry_sha256", "different"),
                                 ("post_import_registry_sha256", "different")]:
            with self.subTest(field=field):
                self.assertEqual("FAILED", self.gate(proof={**self.proof, field: bad_value})["status"])
        for field, value in self.proof.items():
            if value is True:
                with self.subTest(missing_confirmation=field):
                    self.assertEqual("FAILED", self.gate(proof={**self.proof, field: False})["status"])

    def test_unknown_added_removed_or_changed_nodes_never_use_the_exception(self):
        variants = []
        variants.append({**self.current, "UnknownEmptyNode": {"present": False}})
        variants.append({**self.current, "StagingImport\\child": {"present": False}})
        removed = copy.deepcopy(self.current)
        del removed["group"]
        variants.append(removed)
        for state in ({"present": False}, {"present": True, "kind": 11, "value": 1},
                      {"present": True, "kind": 4, "value": 0}):
            variants.append({**self.current, "group\\setting": state})
        variants.append({**self.current, "group": {"present": True, "kind": 4, "value": 0}})
        variants.append({**self.current, "StagingImport": {"present": True, "kind": 4, "value": 0}})
        renamed = copy.deepcopy(self.current)
        renamed["GROUP"] = renamed.pop("group")
        variants.append(renamed)
        for index, current in enumerate(variants):
            with self.subTest(variant=index):
                self.assertEqual("FAILED", self.gate(current=current)["status"])

    def test_windows_removing_its_empty_container_may_return_to_the_exact_original_baseline(self):
        result = self.gate(current=self.baseline)
        self.assertEqual("PASS", result["status"])
        self.assertTrue(result["registry_structure_exactly_unchanged"])
        self.assertFalse(result["native_import_metadata_difference_explained"])

    def test_nonempty_unstable_linked_or_unreadable_container_is_rejected(self):
        self.assertEqual("FAILED", acceptance.attribute_gate(self.baseline, self.current, self.proof, None)["status"])
        for field, bad in [("value_count", 1), ("subkey_count", 1), ("empty_key", False),
                           ("values", [{"kind": 4}]), ("symbolic_link_marker_observed", True),
                           ("value_details_truncated", True), ("key_metadata_stable_during_read", False),
                           ("new_node_link_target_followed", True), ("status", "READ_ERROR"),
                           ("path_sha256", "a_different_key")]:
            with self.subTest(field=field):
                self.assertEqual("FAILED", self.gate(diagnostic={**self.empty, field: bad})["status"])

    def test_preexisting_container_needs_a_fresh_empty_read_and_gets_no_addition_exception(self):
        result = acceptance.attribute_gate(self.current, self.current, self.proof, self.empty)
        self.assertEqual("PASS", result["status"])
        self.assertFalse(result["native_import_metadata_difference_explained"])
        self.assertEqual("FAILED", acceptance.attribute_gate(self.current, self.current, None,
            {**self.empty, "value_count": 1, "empty_key": False})["status"])

    def harness(self, directory):
        # Bypass the Win32 constructor; only pure gate/checkpoint code is exercised.
        runner = object.__new__(acceptance.Acceptance)
        runner.report = {"checks": {}, "timeline": [], "hidden_attribute_observations": []}
        runner.directory = Path(directory)
        runner.initial_attributes = copy.deepcopy(self.baseline)
        runner.last_attributes = copy.deepcopy(self.current)
        runner.native_import_evidence = self.proof
        runner.owned = {}
        runner.started = time.monotonic()
        runner.timeline_lock = threading.Lock()
        return runner

    def test_fresh_container_contents_stop_action_even_when_attribute_snapshot_is_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = self.harness(directory)
            action = Mock()
            with patch.object(acceptance, "hidden_attributes", return_value=self.current), \
                 patch.object(acceptance, "imported_root_diagnostic", return_value={**self.empty, "value_count": 1}):
                self.assertFalse(runner.check("must_not_write", action))
            action.assert_not_called()
            entry = runner.report["checks"]["must_not_write"]
            self.assertEqual("NOT_RUN", entry["action_status"])
            self.assertEqual("FAILED", entry["status"])
            self.assertTrue(runner.report["hidden_attribute_observations"][0]["exactly_unchanged"])
            self.assertEqual("FAILED", runner.report["hidden_attribute_observations"][0]["validation"]["status"])

    def test_existing_nonempty_container_blocks_read_only_preparation_without_restore_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = self.harness(directory)
            runner.original = {}
            runner.last_attributes = None
            runner.preparation_complete = False
            runner.native_import_evidence = None
            runner.power, runner.plans, runner.privileged = Mock(), Mock(), Mock()
            runner.power.list_plans.return_value = [{"id": "original", "name": "private"}]
            runner.power.get_active_plan_id.return_value = "original"
            runner.original_open = Mock()
            runner.api, runner.switchers, runner.children = None, [], []
            with patch.object(acceptance, "hidden_attributes", return_value=self.current), \
                 patch.object(acceptance, "imported_root_diagnostic", return_value={**self.empty, "subkey_count": 1}):
                with self.assertRaises(acceptance.Blocked):
                    runner.prepare()
            runner.plans.export_plan.assert_not_called()
            runner.restore_active = Mock()
            runner.cleanup()
            runner.restore_active.assert_not_called()
            self.assertTrue(runner.report["restoration"]["no_test_writes_started"])
            self.assertEqual("PASS", runner.report["restoration"]["status"])


if __name__ == "__main__":
    unittest.main()
