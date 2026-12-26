"""Check registration evidence and the fixed system UI request without OS writes."""
import ast
from pathlib import Path
import sys
from threading import Lock
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import support  # noqa: F401
from desktop.scheduling import local_initial_affinity_token as admission
from desktop.rules import rule_profile_win_interactive as interactive
from desktop.rules import rule_profile_win_token as token

if sys.platform == "win32":
    from desktop.app import login
else:
    # The Windows registry API is not imported on Linux.
    stub = ModuleType("winreg")
    stub.REG_SZ = 1
    with patch.dict(sys.modules, {"winreg": stub}):
        from desktop.app import login


COMMAND = '"C:\\本机程序\\PowerPlanManager.exe" --login'


class LoginStartupVerificationTests(unittest.TestCase):
    def test_exact_registry_command_is_registration_not_effective_enablement(self):
        for raw, expected in ((None, "off"), ((COMMAND, 1), "on"),
                              (('"D:\\Other\\PowerPlanManager.exe" --login', 1), "moved"),
                              (('"C:\\Else\\arbitrary.exe" --login', 1), "foreign")):
            with self.subTest(expected=expected), patch.object(login, "_read", return_value=raw), \
                    patch.object(login, "_command", return_value=COMMAND), \
                    patch.object(login.os, "startfile", create=True) as launch:
                result = login.status()
                self.assertEqual(result["state"], expected)
                self.assertNotIn("windows_enabled", result)
                self.assertNotIn("will_run", result)
                if expected == "on":
                    self.assertIn("已注册", result["message"])
                    self.assertIn("仍可能限制", result["message"])
                launch.assert_not_called()

    def test_read_failure_does_not_keep_previous_registration_state(self):
        for exception, expected in ((PermissionError, "blocked"), (OSError, "unknown")):
            with patch.object(login, "_read", side_effect=exception):
                self.assertEqual(login.status()["state"], expected)

    def test_only_exact_local_settings_uri_and_open_verb_without_registry_action(self):
        with patch.object(login.sys, "platform", "win32"), \
                patch.object(login, "_interactive_ordinary", return_value=True), \
                patch.object(login.os, "startfile", create=True) as launch, \
                patch.object(login, "_read") as read, patch.object(login, "change") as change:
            self.assertEqual(login.open_windows_startup_apps(allowed=lambda: True), {"status":"requested"})
        launch.assert_called_once_with("ms-settings:startupapps", "open")
        read.assert_not_called()
        change.assert_not_called()

    def test_hidden_revoked_non_windows_or_unverified_ordinary_caller_cannot_dispatch(self):
        scenarios = [("linux", True, [True], 0), ("win32", True, [False], 0),
                     ("win32", False, [True], 1), ("win32", True, [True, False], 1)]
        for platform, admitted, values, calls in scenarios:
            with self.subTest(platform=platform, admitted=admitted, values=values), \
                    patch.object(login.sys, "platform", platform), \
                    patch.object(login, "_interactive_ordinary", return_value=admitted) as verify, \
                    patch.object(login.os, "startfile", create=True) as launch:
                self.assertEqual(login.open_windows_startup_apps(allowed=Mock(side_effect=values)),
                                 {"status":"unavailable"})
                self.assertEqual(verify.call_count, calls)
                launch.assert_not_called()

    def test_stale_review_token_cannot_open_a_write_key(self):
        with patch.object(login, "_read", return_value=(COMMAND, 1)), \
                patch.object(login, "_command", return_value=COMMAND), \
                patch.object(login.winreg, "CreateKeyEx", create=True) as key, \
                patch.object(login.winreg, "SetValueEx", create=True) as set_value, \
                patch.object(login.winreg, "DeleteValue", create=True) as delete_value:
            with self.assertRaisesRegex(ValueError, "已变化"):
                login.change("disable", login._token(None))
            key.assert_not_called()
            set_value.assert_not_called()
            delete_value.assert_not_called()

    def test_registry_change_after_review_prevents_write_with_the_old_token(self):
        previous = (COMMAND, 1)
        changed = ('"D:\\Different\\PowerPlanManager.exe" --login', 1)
        with patch.object(login, "_read", side_effect=[previous, changed]), \
                patch.object(login, "_command", return_value=COMMAND), \
                patch.multiple(login.winreg, create=True, HKEY_CURRENT_USER=100,
                               KEY_QUERY_VALUE=1, KEY_SET_VALUE=2), \
                patch.object(login.winreg, "CreateKeyEx", MagicMock(), create=True) as key, \
                patch.object(login.winreg, "SetValueEx", create=True) as set_value, \
                patch.object(login.winreg, "DeleteValue", create=True) as delete_value:
            with self.assertRaisesRegex(ValueError, "未覆盖"):
                login.change("disable", login._token(previous))
            key.assert_called_once()
            set_value.assert_not_called()
            delete_value.assert_not_called()

    def test_shell_refusal_has_no_retry_fallback_or_raw_error(self):
        with patch.object(login.sys, "platform", "win32"), \
                patch.object(login, "_interactive_ordinary", return_value=True), \
                patch.object(login.os, "startfile", side_effect=OSError("private detail"), create=True) as launch:
            self.assertEqual(login.open_windows_startup_apps(allowed=lambda: True), {"status":"unavailable"})
            launch.assert_called_once_with("ms-settings:startupapps", "open")

    def test_native_admission_requires_same_active_visible_input_desktop(self):
        state = interactive.InteractiveReadStatus
        connection = interactive.ConnectionState
        samples = [
            (None, state.OBSERVED, 2, connection.ACTIVE, True, True, False),
            (2, state.OBSERVED, 2, connection.ACTIVE, True, True, True),
            (2, state.OBSERVED, 3, connection.ACTIVE, True, True, False),
            (2, state.OBSERVED, 2, connection.CONNECTED, True, True, False),
            (2, state.OBSERVED, 2, connection.ACTIVE, False, True, False),
            (2, state.OBSERVED, 2, connection.ACTIVE, True, False, False),
            (2, state.UNSTABLE, 2, connection.ACTIVE, True, True, False),
        ]
        for caller, status, session, connected, visible, desktop, expected in samples:
            result = interactive.InteractiveRead(status,
                interactive.InteractiveObservation(session, connected, visible, desktop))
            with self.subTest(caller=caller, status=status, session=session, connected=connected,
                              visible=visible, desktop=desktop), \
                    patch.object(token, "_windows_apis"), \
                    patch.object(admission, "_observe_ordinary",
                                 return_value=SimpleNamespace(session=caller) if caller is not None else None), \
                    patch.object(interactive, "read_interactive_session", return_value=result) as sample:
                self.assertEqual(login._interactive_ordinary(), expected)
                if caller is None:
                    sample.assert_not_called()


def _visibility_bridge():
    if sys.platform == "win32":
        from desktop.app.api import PlanApi
        return PlanApi
    # Exercise the exact desktop methods on Linux without importing Win32
    # and WebView dependencies that are unrelated to this scoped protocol.
    source = Path(__file__).resolve().parents[3] / "src/desktop/app/api.py"
    names = {"_display_changed", "_visible_desktop_epoch", "preferences", "read_login_registration_locally",
             "open_windows_startup_apps_locally", "_invalidate_monitor_sessions_locked"}
    api = next(node for node in ast.parse(source.read_bytes()).body
               if isinstance(node, ast.ClassDef) and node.name == "PlanApi")
    methods = [node for node in api.body if isinstance(node, ast.FunctionDef) and node.name in names]
    env = {"login": login, "VERSION": "fixture-version"}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), env)
    return type("LoginBridge", (), {name: env[name] for name in names})


class BridgeVisibilityEpochTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(_visibility_bridge())
        self.api._desktop_visibility_lock = Lock()
        self.api._desktop_visibility_epoch = 14
        self.api._desktop_visible = True
        self.api._closing = False
        self.api._priority_inspector = Mock()
        self.api._grant = self.api._monitor = None
        self.api._monitor_issued_session = 0
        self.api._inventory_issued_session = 0
        self.api._inventory_min_session = 1
        self.api._inventory_active_session = None
        self.api._settings = {"CloseAction":"exit"}
        self.api._tray = None
        self.api._config_issue = ""
        self.api._startup = {"preflight":2}
        self.api._last_batch = None

    def hide_and_show(self):
        self.api._display_changed(False)
        self.api._display_changed(True)

    def test_native_hide_and_reshow_during_ordinary_check_cannot_dispatch(self):
        def token_check():
            self.hide_and_show()
            return True
        with patch.object(login.sys, "platform", "win32"), \
                patch.object(login, "_interactive_ordinary", side_effect=token_check), \
                patch.object(login.os, "startfile", create=True) as launch:
            self.assertEqual(self.api.open_windows_startup_apps_locally(), {"status":"unavailable"})
            launch.assert_not_called()
        self.assertEqual(self.api._visible_desktop_epoch(), 15)

    def test_native_late_registry_evidence_cannot_return_an_old_review_token(self):
        def registry_read():
            self.hide_and_show()
            return {"state":"moved", "token":"old-review", "oldPath":"test"}
        with patch.object(login, "status", side_effect=registry_read):
            result = self.api.read_login_registration_locally()
        self.assertEqual(result["state"], "unknown")
        self.assertNotIn("token", result)
        self.assertNotIn("oldPath", result)

    def test_bulk_preferences_discards_only_stale_login_evidence(self):
        def old_off():
            self.hide_and_show()
            return {"state":"off", "token":"stale"}
        with patch.object(login, "status", side_effect=old_off):
            payload = self.api.preferences()
        self.assertEqual(payload["settings"], {"CloseAction":"exit"})
        self.assertEqual(payload["startup"], {"preflight":2})
        self.assertEqual(payload["login"]["state"], "unknown")
        self.assertNotIn("token", payload["login"])

    def test_current_visible_scope_can_read_and_request_fixed_page(self):
        observed = {"state":"on", "token":"current-review"}
        with patch.object(login, "status", return_value=observed), \
                patch.object(login.sys, "platform", "win32"), \
                patch.object(login, "_interactive_ordinary", return_value=True), \
                patch.object(login.os, "startfile", create=True) as launch:
            self.assertEqual(self.api.read_login_registration_locally(), observed)
            self.assertEqual(self.api.open_windows_startup_apps_locally(), {"status":"requested"})
            launch.assert_called_once_with("ms-settings:startupapps", "open")


if __name__ == "__main__":
    unittest.main()
