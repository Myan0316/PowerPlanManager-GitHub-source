"""Desktop lease routing and shutdown ordering; no native system writes."""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import support
import main as entry


class LeaseDispatchTests(unittest.TestCase):
    def setUp(self):
        self.instance = MagicMock()
        self.instance.__enter__.return_value = SimpleNamespace(primary=True)
        self.gateway = Mock(return_value=self.instance)
        self.run = Mock()
        self.helper = Mock(return_value=31)
        self.smoke = Mock(return_value=32)
        self.unblock = Mock(return_value={"failed": []})
        self.error = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "desktop.app.instance": SimpleNamespace(Instance=self.gateway),
            "desktop.app.window": SimpleNamespace(run=self.run),
            "desktop.helper": SimpleNamespace(main=self.helper),
            "desktop.app.smoke": SimpleNamespace(run=self.smoke),
            "desktop.app.startup": SimpleNamespace(unblock_package=self.unblock, unblock_error_text=Mock(),
                                              webview2_version=Mock(), show_startup_error=self.error),
        }))

    def test_primary_dispatch_same_for_source_and_packaged_launch(self):
        for frozen in (False, True):
            for flags in ([], ["--login"], ["--session-writer-lease"], ["--login", "--session-writer-lease"],
                          ["--session-writer-lease", "--login"], ["--old-flag"]):
                with self.subTest(frozen=frozen, flags=flags), patch.object(sys, "frozen", frozen, create=True), \
                        patch.object(sys, "argv", ["PowerPlanManager.exe" if frozen else "src/main.py", *flags]):
                    self.assertEqual(entry.main(), 0)
                self.assertEqual(self.gateway.call_args.kwargs, {"login": "--login" in flags})
                self.assertEqual(set(self.run.call_args.kwargs), {"instance", "started", "timings"})
                self.assertIs(self.run.call_args.kwargs["instance"], self.instance.__enter__.return_value)

    def test_same_profile_secondary_stops_at_instance_before_any_writer_lease(self):
        self.instance.__enter__.return_value.primary = False
        for flags in ([], ["--login"], ["--session-writer-lease"], ["--login", "--session-writer-lease"]):
            with self.subTest(flags=flags):
                self.assertEqual(entry.main(flags), 0)
                self.assertEqual(self.gateway.call_args.kwargs, {"login": "--login" in flags})
        self.error.assert_not_called()
        self.run.assert_not_called()

    def test_helper_precedence_smoke_and_invalid_opt_in_have_no_desktop_writer(self):
        self.assertEqual(entry.main(["--session-writer-lease", "--elevation-helper"]), 31)
        self.unblock.assert_not_called()
        self.assertEqual(entry.main(["--smoke-test", "report.json"]), 32)
        self.smoke.assert_called_once_with("report.json")
        for args in (["--session-writer-lease", "--session-writer-lease"],
                     ["--smoke-test", "ignored.json", "--session-writer-lease"]):
            self.assertEqual(entry.main(args), 1)
        self.gateway.assert_not_called()
        self.run.assert_not_called()
        self.assertIn("写入租约", str(self.error.call_args.args[0]))


class LeaseLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.api = SimpleNamespace(_startup={}, _start_realtime_monitor=Mock(),
                                   _shutdown=Mock(side_effect=self.shutdown))
        self.factory = Mock(side_effect=self.construct)
        self.lease = SimpleNamespace(close_after_shutdown=Mock(side_effect=self.release))
        self.claim = Mock(side_effect=self.acquire)
        self.webview = SimpleNamespace(start=Mock(side_effect=self.webview_start))
        self.enterContext(patch.dict(sys.modules, {
            "webview": self.webview,
            "desktop.app.api": SimpleNamespace(PlanApi=self.factory),
            "desktop.app.tray": SimpleNamespace(Tray=Mock()),
            "desktop.rules.rule_runtime_ports": SimpleNamespace(DesktopWriterLease=SimpleNamespace(acquire=self.claim)),
        }))
        path = Path(__file__).resolve().parents[3] / "src" / "desktop" / "app" / "window.py"
        spec = importlib.util.spec_from_file_location("isolated_lease_window", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.create = self.enterContext(patch.object(self.module, "create_main_window",
                                                    side_effect=self.create_window))

    def acquire(self):
        self.events.append("acquire")
        return self.lease

    def construct(self):
        self.events.append("construct")
        return self.api

    def create_window(self, **_):
        self.events.append("window")
        return MagicMock()

    def webview_start(self, **_):
        self.events.append("start")

    def shutdown(self):
        self.events.append("drain")
        return True

    def release(self):
        self.events.append("release")

    def test_lease_claim_precedes_construction_and_releases_after_drain(self):
        self.module.run()
        self.assertEqual(self.events, ["acquire", "construct", "window", "start", "drain", "release"])
        self.api._start_realtime_monitor.assert_called_once_with()
        self.assertIs(self.create.call_args.kwargs["api"]._session_writer_lease, self.lease)

    def test_real_entry_ordinary_and_login_contenders_show_error_without_writer(self):
        self.claim.side_effect = None
        self.claim.return_value = None
        instance = MagicMock()
        instance.__enter__.return_value = SimpleNamespace(primary=True)
        gateway = Mock(return_value=instance)
        error = Mock()
        with patch.dict(sys.modules, {
            "desktop.app.window": self.module,
            "desktop.app.instance": SimpleNamespace(Instance=gateway),
            "desktop.app.startup": SimpleNamespace(unblock_package=Mock(return_value={"failed": []}),
                                               unblock_error_text=Mock(), webview2_version=Mock(),
                                               show_startup_error=error),
        }):
            for args in ([], ["--login"], ["--session-writer-lease"]):
                with self.subTest(args=args):
                    self.assertEqual(entry.main(args), 1)
                    self.assertEqual(gateway.call_args.kwargs, {"login": "--login" in args})
                    self.assertRegex(str(error.call_args.args[0]), "已有.*写入租约")
            instance.__enter__.return_value.primary = False
            self.claim.reset_mock()
            self.assertEqual(entry.main([]), 0)
            self.claim.assert_not_called()
        self.assertEqual(error.call_count, 3)
        self.factory.assert_not_called()
        self.webview.start.assert_not_called()

    def test_contention_or_native_failure_never_constructs_or_starts_a_writer(self):
        self.claim.side_effect = None
        self.claim.return_value = None
        with self.assertRaisesRegex(RuntimeError, "已有.*写入租约"):
            self.module.run()
        self.claim.side_effect = OSError("native unavailable")
        with self.assertRaisesRegex(RuntimeError, "无法确认写入租约"):
            self.module.run()
        self.factory.assert_not_called()
        self.webview.start.assert_not_called()
        self.lease.close_after_shutdown.assert_not_called()

    def test_window_failure_still_drains_before_releasing_lease(self):
        self.create.side_effect = OSError("window failed")
        with self.assertRaisesRegex(OSError, "window failed"):
            self.module.run()
        self.assertEqual(self.events, ["acquire", "construct", "drain", "release"])
        self.webview.start.assert_not_called()

    def test_constructor_failure_releases_lease_without_starting_webview(self):
        self.factory.side_effect = OSError("cannot construct")
        with self.assertRaisesRegex(OSError, "cannot construct"):
            self.module.run()
        self.assertEqual(self.events, ["acquire", "release"])
        self.webview.start.assert_not_called()
        self.api._shutdown.assert_not_called()

    def test_failed_or_unproven_drain_never_releases_lease(self):
        for drain in (False, None, RuntimeError("drain failed")):
            with self.subTest(drain=drain):
                self.api._shutdown.side_effect = drain if isinstance(drain, RuntimeError) else None
                self.api._shutdown.return_value = drain
                with self.assertRaisesRegex(RuntimeError, "租约将保留|drain failed"):
                    self.module.run()
        self.lease.close_after_shutdown.assert_not_called()


if __name__ == "__main__":
    unittest.main()
