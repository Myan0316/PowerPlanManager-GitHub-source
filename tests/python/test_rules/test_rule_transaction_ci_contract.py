"""Fail-closed ownership and opt-in for the hosted native rule transaction."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import support

NATIVE = support.ROOT / "tests" / "windows"
sys.path.insert(0, str(NATIVE))
from power_cases import rule_transaction_acceptance as fixture


class NativeRuleTransactionContractTests(unittest.TestCase):
    def test_only_explicit_hosted_windows_runner_can_run(self):
        flags = {"GITHUB_ACTIONS": "true", "CI": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                 "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", fixture._FLAG: "1"}
        self.assertTrue(fixture.permitted(flags, "nt", [fixture._ENTRY]))
        self.assertFalse(fixture.permitted(flags, "posix", [fixture._ENTRY]))
        self.assertFalse(fixture.permitted(flags, "nt", []))
        self.assertFalse(fixture.permitted(flags, "nt", [fixture._ENTRY, "unowned"]))
        for key in flags:
            with self.subTest(key=key):
                self.assertFalse(fixture.permitted({**flags, key: ""}, "nt", [fixture._ENTRY]))

    def test_real_entry_refuses_to_write_without_opt_in(self):
        outcome = subprocess.run([sys.executable, "-E", "-B", str(NATIVE / "power_cases" / "rule_transaction_acceptance.py"),
                                  fixture._ENTRY], env=dict(os.environ, **{fixture._FLAG: "0"}),
                                 capture_output=True, timeout=10, check=False)
        self.assertEqual((outcome.returncode, outcome.stdout, outcome.stderr), (3, b"", b""))

    def plans(self):
        directory = self.enterContext(TemporaryDirectory())
        with patch.object(fixture, "inventory", return_value=({"original": "Baseline"}, "original")), \
             patch.object(fixture, "NativeValues"), patch.object(fixture, "verified_values", return_value={"fixture": [1, 2]}):
            result = fixture.OwnedPlans({"restoration": {"deleted_copies": []}}, Path("powercfg.exe"), Path(directory))
        result.owned = {result.copies["A"]: "A"}
        return result

    def test_cleanup_does_not_touch_unknown_inventory_or_unowned_active(self):
        plans = self.plans()
        for extra, active in (({"foreign": "Unknown"}, plans.copies["A"]), ({}, "not-owned")):
            with self.subTest(extra=extra, active=active), patch.object(
                    fixture, "inventory", return_value=(plans.original | plans.owned | extra, active)), patch.object(
                    fixture.system, "powercfg") as power, patch.object(fixture.subprocess, "run") as command, \
                    patch.object(plans, "verify_original_values"):
                with self.assertRaises(AssertionError):
                    plans.restore_and_delete()
                power.assert_not_called()
                command.assert_not_called()

    def test_scope_refuses_nonowned_activation_before_native_dispatch(self):
        plans = self.plans()
        with patch.object(plans, "expect"), patch.object(fixture.subprocess, "run") as run:
            for target, restoring in (("foreign", False), ("original", False), ("foreign", True)):
                with self.assertRaises(AssertionError):
                    plans.outside(plans.copies["A"], target, restoring=restoring)
            run.assert_not_called()

    def test_unknown_runtime_even_when_drained_never_restores_or_deletes(self):
        for trial_unknown, reported_unknown, receipt in (
                (True, False, {"native_readback": True, "journal_confirmed": True}),
                (False, True, {"native_readback": True, "journal_confirmed": True}),
                (False, False, {"native_readback": True, "journal_confirmed": False}),
                (False, False, {"native_readback": False, "journal_confirmed": False})):
            with self.subTest(trial_unknown=trial_unknown, reported_unknown=reported_unknown, receipt=receipt):
                plans = self.plans()
                report = plans.report
                report.update(workers_and_children_drained=True, writes=[receipt], runtime_write_unknown=reported_unknown)
                trial = SimpleNamespace(drain_attempted=True, unknown=trial_unknown, runtime=None)
                lease = Mock()
                with patch.object(plans, "restore_and_delete") as cleanup, patch.object(
                        fixture.system, "powercfg") as power, patch.object(fixture.subprocess, "run") as command:
                    fixture.finish_fixture(plans, trial, lease, report, transaction_completed=True)
                cleanup.assert_not_called()
                power.assert_not_called()
                command.assert_not_called()
                lease.close_after_shutdown.assert_called_once_with()
                self.assertEqual(report["restoration"]["reason"], "runtime_write_or_readback_unconfirmed")
                self.assertTrue(plans.ledger.is_file())
                self.assertIn("runtime_write_or_readback_unconfirmed", plans.ledger.read_text("ascii"))

    def test_unknown_setup_write_and_undrained_worker_preserve_fixture_without_cleanup(self):
        for drained in (True, False):
            with self.subTest(drained=drained):
                plans = self.plans()
                plans.begin("duplicate", plans.copies["B"])
                report = plans.report
                report.update(workers_and_children_drained=drained, writes=[])
                lease = Mock()
                worker = (None if drained else SimpleNamespace(drain_attempted=True, unknown=False, runtime=None))
                with patch.object(plans, "restore_and_delete") as cleanup:
                    fixture.finish_fixture(plans, worker, lease, report, transaction_completed=False)
                cleanup.assert_not_called()
                self.assertEqual(lease.close_after_shutdown.call_count, int(drained))
                self.assertEqual(report["restoration"]["pending_fixture_action"], "duplicate")
                self.assertEqual(report["restoration"]["status"], "BLOCKED_UNCERTAIN")

    def test_setup_readback_gap_after_a_known_copy_does_not_delete_it(self):
        plans = self.plans()
        report = plans.report
        report.update(workers_and_children_drained=False, writes=[])
        lease = Mock()
        with patch.object(plans, "restore_and_delete") as cleanup:
            fixture.finish_fixture(plans, None, lease, report, transaction_completed=False)
        cleanup.assert_not_called()
        self.assertIsNone(plans.pending)
        self.assertEqual(report["restoration"]["reason"], "fixture_setup_end_unconfirmed")
        self.assertIn(plans.copies["A"], plans.ledger.read_text("ascii"))
        lease.close_after_shutdown.assert_called_once_with()

    def test_run_keeps_journal_when_transaction_returns_but_outcome_is_unknown(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        native = root / "powercfg.exe"
        native.touch()
        mock_plans = Mock(pending=None)
        mock_trial = SimpleNamespace(unknown=True, drain_attempted=True, runtime=None, exercise=Mock())
        report = {"restoration": {"status": "NOT_STARTED", "deleted_copies": []},
                  "workers_and_children_drained": True, "writes": [], "created": []}
        with patch.object(fixture, "mkdtemp", return_value=str(root)), \
             patch.object(fixture, "trusted_native_powercfg", return_value=native), \
             patch.object(fixture.system, "powercfg_path", return_value=native), \
             patch.object(fixture.process_job, "contain_current_process"), \
             patch.object(fixture.DesktopWriterLease, "acquire"), \
             patch.object(fixture, "OwnedPlans", return_value=mock_plans), \
             patch.object(fixture, "Trial", return_value=mock_trial), \
             patch.object(fixture.shutil, "rmtree") as erase:
            fixture.run(report)
        mock_plans.retain.assert_called_once_with("runtime_write_or_readback_unconfirmed")
        mock_plans.restore_and_delete.assert_not_called()
        erase.assert_not_called()

    def test_invalid_original_settings_deny_recovery_even_with_known_owned_active(self):
        plans = self.plans()
        with patch.object(fixture, "inventory", return_value=(
                plans.original | plans.owned, plans.copies["A"])), patch.object(
                fixture, "verified_values", side_effect=ValueError("missing native evidence")), patch.object(
                fixture.subprocess, "run") as command, patch.object(fixture.system, "powercfg") as power:
            with self.assertRaises(ValueError):
                plans.restore_and_delete()
        self.assertEqual(plans.report["restoration"]["stage"], "verify_baseline_before_cleanup")
        power.assert_not_called()
        command.assert_not_called()

    def test_last_observed_fixture_cannot_be_replaced_by_another_owned_active_during_cleanup(self):
        plans = self.plans()
        plans.owned[plans.copies["B"]] = "B"
        with patch.object(fixture, "inventory", return_value=(
                plans.original | plans.owned, plans.copies["B"])), patch.object(
                fixture.subprocess, "run") as command, patch.object(fixture.system, "powercfg") as power:
            with self.assertRaises(AssertionError):
                plans.restore_and_delete(expected_active=plans.copies["A"])
        power.assert_not_called()
        command.assert_not_called()

    def test_at_least_one_real_guid_pair_and_independent_ac_dc_values_are_required(self):
        plan = support.PLAN_A
        group = support.GROUP
        setting = support.RANGE
        header = "Power Scheme GUID: " + plan + "  (Fixture)"
        row = {"GroupId": group, "SettingId": setting, "AcValue": 10, "DcValue": 20}
        view = {"PlanId": plan, "RawOutput": header, "Settings": [row], "SettingsError": ""}
        oracle = Mock()
        oracle.read.return_value = [10, 20]
        with patch.object(fixture.settings, "snapshot", return_value=view) as snapshot:
            self.assertEqual(fixture.verified_values(plan, oracle), {group + "/" + setting: [10, 20]})
            snapshot.assert_called_once_with(plan, True)
            oracle.read.assert_called_once_with(plan, group, setting)
        for bad in (
            dict(view, Settings=[]), dict(view, RawOutput=""), dict(view, RawOutput="Access denied"),
            dict(view, RawOutput=header.replace(plan, support.PLAN_B)), dict(view, PlanId=support.PLAN_B),
            dict(view, Settings=[dict(row, DcValue=None)]), dict(view, Settings=[dict(row, AcValue=True)]),
            dict(view, Settings=[row, row]), dict(view, SettingsError="parse failure"),
        ):
            with self.subTest(bad=bad), patch.object(fixture.settings, "snapshot", return_value=bad):
                with self.assertRaises(AssertionError):
                    fixture.verified_values(plan, oracle)
        oracle.read.return_value = [10, 21]
        with patch.object(fixture.settings, "snapshot", return_value=view), self.assertRaises(AssertionError):
            fixture.verified_values(plan, oracle)

    def test_test_only_provenance_is_independent_durable_file(self):
        with TemporaryDirectory() as temp:
            trial = fixture.Trial(Path(temp), None, {})
            self.assertFalse(trial.history())
            with self.assertRaises(AssertionError):
                trial.persist_history()
            with trial.guard() as allowed:
                self.assertTrue(allowed)
                trial.persist_history()
            self.assertTrue(trial.history())
            self.assertFalse((Path(temp) / fixture.JOURNAL).exists())
            trial.marker.write_bytes(b"unrelated")
            with self.assertRaises(AssertionError):
                trial.history()
