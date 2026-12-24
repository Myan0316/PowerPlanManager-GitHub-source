"""Desktop text-only bridge for the offline Agent configuration checker."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from agent_config_check import MAX_CONFIG_BYTES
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
