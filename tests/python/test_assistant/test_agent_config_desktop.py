"""Desktop bridge tests for offline Agent configuration checks."""

from contextlib import contextmanager
import json
from pathlib import Path, PureWindowsPath
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from agent_config_check import MAX_CONFIG_BYTES
from core.power.personal_preset_store import PersonalPresetError
from desktop.assistant import agent_config_file
from desktop.app.api import PlanApi


COMMAND = r"C:\本机\.venv\Scripts\python.exe"
SCRIPT = r"C:\本机\源码\query_mcp.py"
CONFIG = json.dumps({"mcpServers": {"powerplanmanager": {"command": COMMAND, "args": [SCRIPT]}},
                     "other": "PRIVATE"}, ensure_ascii=False)


class AgentConfigDesktopTests(unittest.TestCase):
    def setUp(self):
        self.api = PlanApi.__new__(PlanApi)
        self.api._desktop_visible = True
        self.api._closing = False

    def check(self, text, expected, kind="stdio"):
        self.assertEqual(self.api.check_agent_setup_config_locally(kind, COMMAND, SCRIPT, text),
                         {"status": expected, "connection": "not_checked"})

    def test_real_bridge_checks_only_supplied_text_and_never_opens_a_file(self):
        with patch("builtins.open", side_effect=AssertionError("must not read or write files")), \
                patch("subprocess.Popen", side_effect=AssertionError("must not start a client")):
            self.check(CONFIG, "entry_matches")
            self.check('{"token":"PRIVATE",}', "invalid_config")
            self.check(CONFIG, "invalid_request", kind="unknown")
        self.assertEqual(vars(self.api), {"_desktop_visible": True, "_closing": False})

    def test_bounds_and_rejects_extra_types_without_echoing_input(self):
        for raw, result in (
            (None, "invalid_request"),
            ("", "invalid_request"),
            ([], "invalid_request"),
            ("s" * (MAX_CONFIG_BYTES + 1), "config_too_large"),
            ("测" * (MAX_CONFIG_BYTES // 3 + 1), "config_too_large"),
            ("\ud800", "invalid_config"),
        ):
            with self.subTest(result=result):
                self.check(raw, result)

    def test_hidden_or_closing_never_runs_inspection(self):
        with patch("agent_config_check.inspect_config", side_effect=AssertionError("must not inspect")):
            self.api._desktop_visible = False
            self.check(CONFIG, "check_unavailable")
            self.api._desktop_visible = True
            self.api._closing = True
            self.check(CONFIG, "check_unavailable")


class AgentConfigFileDesktopTests(unittest.TestCase):
    def setUp(self):
        self.api = PlanApi.__new__(PlanApi)
        self.api._lock = threading.Lock()
        self.api._desktop_visibility_lock = threading.Lock()
        self.api._desktop_visibility_epoch = 1
        self.api._desktop_visible = True
        self.api._closing = False
        self.window = Mock()
        self.enterContext(patch("desktop.app.api.webview.windows", [self.window]))
        self.elevated = self.enterContext(patch("desktop.app.api.elevation.is_process_elevated", return_value=False))
        self.enterContext(patch.object(agent_config_file.webview, "FileDialog", SimpleNamespace(OPEN=1), create=True))
        self.enterContext(patch.object(agent_config_file, "os", SimpleNamespace(name="nt")))
        self.enterContext(patch.object(agent_config_file, "Path", PureWindowsPath))

    def check(self, expected):
        self.assertEqual(self.api.check_agent_setup_codex_file_locally(COMMAND, SCRIPT),
                         {"status": expected, "connection": "not_checked"})

    def test_only_native_selected_config_and_only_projected_result(self):
        path = r"C:\selected\config.toml"
        self.window.create_file_dialog.return_value = [path]
        intended = ("[mcp_servers.powerplanmanager]\ncommand = " + json.dumps(COMMAND, ensure_ascii=False)
                    + "\nargs = [" + json.dumps(SCRIPT, ensure_ascii=False) + "]\n")
        with TemporaryDirectory() as directory:
            fixture = Path(directory) / "config.toml"

            @contextmanager
            def verified_source(selected, *, maximum, minimum):
                self.assertEqual(str(selected), path)
                self.assertEqual((maximum, minimum), (MAX_CONFIG_BYTES, 0))
                yield SimpleNamespace(data=fixture.read_bytes())

            with patch.object(agent_config_file, "_open_checked_local_source", side_effect=verified_source) as read:
                for source, result in [
                    ("", "missing_entry"),
                    ("private = 'DO NOT RETURN'\n" + intended, "entry_matches"),
                    (intended + "url = 'DO NOT RETURN'\n", "needs_review"),
                    ("[mcp_servers.powerplanmanager]\ncommand = 'DO NOT RETURN'", "conflicting_entry"),
                    ("private = 'DO NOT RETURN", "invalid_config"),
                ]:
                    raw = source.encode("utf-8")
                    fixture.write_bytes(raw)
                    self.check(result)
                    self.assertEqual(fixture.read_bytes(), raw)
                self.window.create_file_dialog.return_value = [r"C:\selected\auth.toml"]
                self.check("unsupported_file")
                self.window.create_file_dialog.return_value = [r"\\server\folder\config.toml"]
                self.check("unsupported_file")
                self.window.create_file_dialog.return_value = []
                self.check("cancelled")
                self.assertEqual(read.call_count, 5)
                with self.assertRaises(TypeError):
                    self.api.check_agent_setup_codex_file_locally(COMMAND, SCRIPT, path)
        self.window.create_file_dialog.assert_called_with(1, allow_multiple=False, file_types=("TOML (*.toml)",))

    def test_stale_selection_or_unconfirmed_reader_exit_has_no_result(self):
        self.window.create_file_dialog.return_value = [r"C:\selected\config.toml"]
        def stale(_mode, **_kwargs):
            self.api._desktop_visibility_epoch += 2
            return [r"C:\selected\config.toml"]
        with patch.object(agent_config_file, "_open_checked_local_source") as read:
            self.elevated.return_value = True
            self.check("check_unavailable")
            self.window.create_file_dialog.assert_not_called()
            self.elevated.return_value = False
            self.window.create_file_dialog.side_effect = stale
            self.check("check_unavailable")
            read.assert_not_called()

        self.window.create_file_dialog.side_effect = None
        @contextmanager
        def unconfirmed(*_args, **_kwargs):
            yield SimpleNamespace(data=b"")
            raise PersonalPresetError("cleanup_unknown")
        with patch.object(agent_config_file, "_open_checked_local_source", side_effect=unconfirmed):
            self.check("cleanup_unknown")
        @contextmanager
        def stale_read(*_args, **_kwargs):
            yield SimpleNamespace(data=b"")
            self.api._desktop_visibility_epoch += 2
        with patch.object(agent_config_file, "_open_checked_local_source", side_effect=stale_read):
            self.check("check_unavailable")
