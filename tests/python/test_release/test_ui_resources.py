"""UI-05 measurement preconditions; fake clock and window, no power writes."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

WINDOWS_TESTS = Path(__file__).resolve().parents[2] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    from desktop_cases import ui_resources


class FakeWindow:
    def __init__(self):
        self.state = "visible"
        self.transitions = [(0, self.state)]
        self.samples = {"samples": 0}
        self.actions = []
        self.clock = 0
        self.monitor = False
        self.produce_samples = True

    def move_to(self, state):
        self.state = state
        self.transitions.append((0, self.state))

    def evaluate_js(self, script):
        assert self.state == "visible", "Cannot switch to the monitor in a hidden window"
        self.monitor = True
        self.actions.append("monitor selected")

    def restore(self):
        self.actions.append("restore")
        self.move_to("visible")

    def show(self):
        self.actions.append("show")
        self.move_to("visible")

    def hide(self):
        self.actions.append(("hide", self.samples["samples"]))
        self.move_to("tray")

    def minimize(self):
        self.actions.append(("minimize", self.samples["samples"]))
        self.move_to("minimized")

    def tick(self, delay):
        self.clock += delay
        if self.state == "visible" and self.monitor and self.produce_samples:
            self.samples["samples"] += 1


class ResourcePreparationTests(unittest.TestCase):
    def prepare(self, window, mode):
        with patch.object(ui_resources.time, "monotonic", side_effect=lambda: window.clock), \
             patch.object(ui_resources.time, "sleep", side_effect=window.tick):
            ui_resources.prepare_measurement_mode(window, mode, True, window.transitions, window.samples)

    def test_minimized_then_tray_each_has_a_fresh_visible_sample(self):
        window = FakeWindow()
        self.prepare(window, "minimized")
        self.prepare(window, "tray")
        self.assertEqual(window.actions, [
            "monitor selected", ("minimize", 1), "restore", "monitor selected", ("hide", 2),
        ])
        self.assertEqual(window.transitions[-1][1], "tray")

    def test_isolated_tray_run_requires_live_monitor_before_hiding(self):
        window = FakeWindow()
        self.prepare(window, "tray")
        self.assertEqual(window.actions, ["monitor selected", ("hide", 1)])

    def test_old_sample_cannot_substitute_for_sampling_after_restore(self):
        window = FakeWindow()
        window.move_to("minimized")
        window.samples["samples"] = 9
        window.produce_samples = False
        with self.assertRaisesRegex(RuntimeError, "not sampling before tray"):
            self.prepare(window, "tray")
        self.assertEqual(window.actions, ["restore", "monitor selected"])


class ResourceSampleTests(unittest.TestCase):
    @staticmethod
    def row(webviews, cpu):
        return dict(webviews=webviews, cpu_machine_percent=cpu, private_bytes=256,
                    handle_count=5, thread_count=3, gpu=None)

    def test_baseline_counts_for_webview_liveness_not_statistics(self):
        rows = [self.row(0, 0), self.row(3, 8), self.row(2, 12)]
        result = ui_resources.summarize_samples(rows)
        self.assertEqual(result["minimum_webview_processes"], 0)
        self.assertEqual(result["cpu_machine_percent"]["mean"], 10)
        self.assertEqual(result["observations"], 2)

    def test_drop_after_baseline_is_also_seen(self):
        rows = [self.row(2, None), self.row(0, 4)]
        self.assertEqual(ui_resources.summarize_samples(rows)["minimum_webview_processes"], 0)

    def test_baseline_alone_cannot_pass(self):
        for rows in ([], [self.row(2, None)]):
            with self.subTest(rows=rows), self.assertRaisesRegex(RuntimeError, "Insufficient samples"):
                ui_resources.summarize_samples(rows)


class UIResourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.args = SimpleNamespace(rule="on", modes=["tray"], warmup=60, duration=300,
                                    source=root, output_dir=root, public_summary=root / "ui05-summary.json")

    def row(self, **updates):
        row = dict(mode="tray", auto=True, seconds=300, stable=True, visibility_stable=True,
                   minimum_webview_processes=3, samples=0, scans=40, observations=30,
                   before="private marker", after="private marker", private="private marker")
        row.update({key: None for key in ui_resources.METRICS})
        row["gpu"] = dict(mean=1.0, min=0, max=2, first=1, last=1, private="private marker")
        return {**row, **updates}

    def read_summary(self):
        summary = self.args.public_summary.read_text()
        self.assertNotIn("private marker", summary)
        data = json.loads(summary)
        self.assertFalse(data["acceptance_pass"])
        self.assertEqual(data["scope"], "source_hidden_window_ui05_only")
        return data

    def test_exact_scope_projection_and_source_observation(self):
        def measured(args, auto, proof):
            self.assertTrue(auto)
            proof.update(medium_same_account=True, interactive_desktop=True,
                         startup_to_exit_power_unchanged=True, hidden="private marker")
            return [self.row()]
        with patch.object(ui_resources, "measure", side_effect=measured):
            ui_resources.controller(self.args)
        report = self.read_summary()
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(report["measurements"][0]["scans"], 40)
        self.assertTrue(report["runs"][0]["startup_to_exit_power_unchanged"])

    def test_environmental_blocker_is_not_acceptance_or_failure(self):
        with patch.object(ui_resources, "measure", side_effect=ui_resources.native.Blocked("private marker")):
            with self.assertRaises(ui_resources.native.Blocked):
                ui_resources.controller(self.args)
        self.assertEqual(self.read_summary()["status"], "BLOCKED")

    def test_visible_hardware_sample_in_hidden_dwell_remains_failure(self):
        with patch.object(ui_resources, "measure", return_value=[self.row(samples=1)]):
            with self.assertRaisesRegex(RuntimeError, "hardware sampling"):
                ui_resources.controller(self.args)
        self.assertEqual(self.read_summary()["status"], "FAILED")

    def test_missing_requested_dwell_is_not_observed(self):
        with patch.object(ui_resources, "measure", return_value=[]):
            with self.assertRaisesRegex(ui_resources.native.Blocked, "not all measured"):
                ui_resources.controller(self.args)
        self.assertEqual(self.read_summary()["status"], "BLOCKED")

    def test_non_default_desktop_does_not_launch_native_child(self):
        win = Mock()
        win.desktop_state.return_value = dict(interactive_window_station=True,
                                               desktop_name="private sandbox")
        proof = {}
        counters = SimpleNamespace(Counters=Mock())
        with patch.dict(sys.modules, {"core.monitoring.hardware": counters}), \
             patch.object(ui_resources.native, "Win32", return_value=win), \
             patch.object(ui_resources.native, "Child") as child:
            with self.assertRaises(ui_resources.native.Blocked):
                ui_resources.measure(self.args, True, proof)
        self.assertFalse(proof["interactive_desktop"])
        child.assert_not_called()

    def test_power_change_on_failed_launch_overrides_blocked(self):
        win = Mock()
        win.desktop_state.return_value = dict(interactive_window_station=True,
                                               desktop_name="Default")
        proof = {}
        counters = SimpleNamespace(Counters=Mock())
        with patch.dict(sys.modules, {"core.monitoring.hardware": counters}), \
             patch.object(ui_resources.native, "Win32", return_value=win), \
             patch.object(ui_resources, "prepare_token", return_value=(123, "sid", {}, False)), \
             patch.object(ui_resources.native, "power_state", side_effect=[{"x": 0}, {"x": 1}]), \
             patch.object(ui_resources.native, "isolated_environment", return_value={}), \
             patch.object(ui_resources.native, "Child", side_effect=ui_resources.native.Blocked("private marker")) as child:
            with self.assertRaisesRegex(RuntimeError, "startup and exit"):
                ui_resources.measure(self.args, True, proof)
        child.assert_called_once()
        self.assertFalse(child.call_args.kwargs["inherit_token"])
        self.assertFalse(proof["startup_to_exit_power_unchanged"])
        win.close.assert_called_once_with(123)


if __name__ == "__main__":
    unittest.main()
