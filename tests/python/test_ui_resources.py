"""UI-05 measurement preconditions; fake clock and window, no power writes."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

WINDOWS_TESTS = Path(__file__).resolve().parents[1] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    import ui_resources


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


if __name__ == "__main__":
    unittest.main()
