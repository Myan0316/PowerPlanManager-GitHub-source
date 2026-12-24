"""A stale ready page cannot satisfy the packaged read-only refresh check."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
with patch.object(sys, "path", [str(ROOT / "src"), str(ROOT / "tests" / "windows"), *sys.path]):
    from core.common import appearance as appearance_module
    from core.power import power_plans
    from desktop.app import smoke
    import native_ci


class SmokeRefreshTests(unittest.TestCase):
    def exercise(self, refresh_started):
        row = {"id": "plan", "name": "平衡", "active": True}
        api = SimpleNamespace(list_plans=Mock(return_value=[row]))
        window = Mock()
        window.native = SimpleNamespace(DeviceDpi=96, Text="PPM")
        rendered = {"rows": [["plan", "平衡", True]], "active": "平衡"}

        def evaluate(script):
            if "button.click()" in script or "#refresh" in script:
                return refresh_started
            if "Array.from" in script:
                return rendered  # the cached startup view remains ready even on no-op
            return "平衡"

        window.evaluate_js.side_effect = evaluate
        webview = SimpleNamespace(start=lambda callback, **_: callback(),
                                  guilib=SimpleNamespace(renderer="edgechromium"))
        create = Mock(return_value=window)
        with patch.dict(sys.modules, {"webview": webview,
                                     "core.common.version": SimpleNamespace(TITLE="PPM"),
                                     "desktop.app.window": SimpleNamespace(create_main_window=create)}), \
             patch.object(power_plans, "list_plans", api.list_plans), \
             patch.object(smoke, "diagnose", return_value={"passed": True}), \
             patch.object(smoke, "save_report") as save:
            code = smoke.run(Path("unused-report.json"))
        window.destroy.assert_called_once_with()
        self.assertTrue(create.call_args.kwargs["hidden"])
        self.assertIsInstance(create.call_args.kwargs["api"], smoke._ReadOnlySmokeApi)
        return code, save.call_args.args[1], api.list_plans.call_count

    def test_cached_startup_page_does_not_pass_a_noop_refresh(self):
        code, report, reads = self.exercise(False)
        self.assertEqual(code, 1)
        self.assertFalse(report["passed"])
        self.assertIn("Refresh did not start", report["error"])
        self.assertEqual(reads, 1)

    def test_success_requires_separate_initial_and_refreshed_windows_reads(self):
        code, report, reads = self.exercise(True)
        self.assertEqual(code, 0)
        self.assertTrue(report["passed"])
        self.assertEqual(reads, 2)
        self.assertTrue(native_ci.valid_plan_refresh_evidence(report["native"]))
        for key, invalid in (("refresh_started", False), ("plan_count", True),
                             ("refreshed_plan_count", 0),
                             ("verified_plan_list_sha256", "not a digest"),
                             ("refreshed_plan_list_sha256", None)):
            with self.subTest(key=key):
                self.assertFalse(native_ci.valid_plan_refresh_evidence(
                    {**report["native"], key: invalid}))

    def test_hidden_bridge_only_offers_theme_and_fresh_plan_reads(self):
        bridge = smoke._ReadOnlySmokeApi()
        public = {name for name in dir(bridge) if not name.startswith("_")}
        self.assertEqual(public, {"operation", "plan_overview", "system_accent"})
        rows = [{"id": "plan", "name": "平衡", "active": True}]
        theme = {"Mode": "Light", "Accent": "System"}
        power = SimpleNamespace(list_plans=Mock(return_value=rows), activate=Mock())
        appearance = SimpleNamespace(read_appearance=Mock(return_value=theme),
                                     system_accent=Mock(return_value="#16805d"), save_appearance=Mock())
        with patch.object(power_plans, "list_plans", power.list_plans), \
             patch.object(power_plans, "activate", power.activate), \
             patch.object(appearance_module, "read_appearance", appearance.read_appearance), \
             patch.object(appearance_module, "system_accent", appearance.system_accent), \
             patch.object(appearance_module, "save_appearance", appearance.save_appearance):
            self.assertEqual(bridge.operation("appearance", {}), {"value": theme, "backup": None})
            self.assertEqual(bridge.system_accent(), "#16805d")
            self.assertEqual(bridge.plan_overview()["plans"], rows)
            self.assertEqual(bridge.plan_overview(True)["status"], "ready")
            for action, values in (("setAppearance", {}), ("activate", {"id": "plan"}),
                                   ("save", {}), ("appearance", {"mode": "Dark"}), ("appearance", None)):
                with self.subTest(action=action, values=values), self.assertRaises(ValueError):
                    bridge.operation(action, values)
            with self.assertRaises(ValueError):
                bridge.plan_overview("true")
        self.assertEqual(power.list_plans.call_count, 2)
        power.activate.assert_not_called()
        appearance.save_appearance.assert_not_called()


if __name__ == "__main__":
    unittest.main()
