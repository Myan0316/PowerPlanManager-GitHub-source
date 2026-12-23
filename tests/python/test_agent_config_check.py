"""Agent setup checker exercises paste-only inspection and its source CLI."""

import io
import json
from pathlib import Path
import subprocess
import sys
import unittest

SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC))

from agent_config_check import MAX_CONFIG_BYTES, inspect_config, main
PYTHON = r"C:\电源管理\.venv with spaces\Scripts\python.exe"
SCRIPT = r"C:\电源管理\source tree\src\query_mcp.py"
COMMAND = {"command": PYTHON, "args": [SCRIPT]}


def toml_entry(**optional):
    fields = dict(COMMAND, **optional)
    return "[mcp_servers.powerplanmanager]\n" + "\n".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()
    ) + "\n"


def json_config(entry=COMMAND):
    return json.dumps({"unrelated": "SENSITIVE-SIBLING",
                       "mcpServers": {"another": {"env": {"TOKEN": "PRIVATE"}},
                                      "powerplanmanager": entry}}).encode()


class AgentConfigCheckTests(unittest.TestCase):
    def check(self, raw, kind, expected):
        self.assertEqual(
            inspect_config(raw, kind=kind, command=PYTHON, script=SCRIPT),
            {"status": expected, "connection": "not_checked"},
        )

    def test_exact_entries_in_one_config_layer(self):
        self.check(('model = "other-model"\n' + toml_entry() +
                    '[mcp_servers.other]\nurl = "https://example.invalid"\n').encode(),
                   "codex", "entry_matches")
        self.check(toml_entry(enabled=True).encode(), "codex", "entry_matches")
        self.check(json_config(), "stdio", "entry_matches")

    def test_missing_snippet_or_ambiguous_root(self):
        self.check(b'model = "other"\n', "codex", "missing_entry")
        self.check(b'{"mcpServers":{"another":{}}}', "stdio", "missing_entry")
        self.check(json.dumps({"powerplanmanager": COMMAND}).encode(), "stdio", "snippet_only")
        self.check(json.dumps({"powerplanmanager": COMMAND, "mcpServers": {}}).encode(),
                   "stdio", "needs_review")

    def test_marked_disabled_conflicts_and_extra_fields_never_match(self):
        self.check(toml_entry(enabled=False).encode(), "codex", "marked_disabled")
        self.check(toml_entry(enabled="false").encode(), "codex", "needs_review")
        self.check((toml_entry() + 'env = { TOKEN = "PRIVATE" }\n').encode(),
                   "codex", "needs_review")
        self.check(toml_entry(enabled_tools=["get_power_state"]).encode(),
                   "codex", "needs_review")
        for entry in (
            {"command": PYTHON, "args": [SCRIPT], "url": "https://example.invalid"},
            {"command": PYTHON, "args": [SCRIPT], "disabled": True},
            {"command": PYTHON, "args": [SCRIPT], "cwd": r"C:\private"},
        ):
            self.check(json_config(entry), "stdio", "needs_review")
        for entry in (
            dict(COMMAND, command=PYTHON.lower()),
            dict(COMMAND, args=[SCRIPT, "extra"]),
            dict(COMMAND, args=SCRIPT),
            dict(COMMAND, args=[]),
            {"url": "https://example.invalid"},
            [],
        ):
            self.check(json_config(entry), "stdio", "conflicting_entry")

    def test_reject_ambiguous_or_malformed_input_without_echo(self):
        for raw in (
            b'{"mcpServers":{},"mcpServers":{}}',
            b'{"mcpServers":{"powerplanmanager":{},"powerplanmanager":{}}}',
            b'{"mcpServers":[]}', b'["SENSITIVE"]', b'{"x":NaN}',
            b'{"mcpServers": {"secret":"SENSITIVE",}', b'\xff',
            b'[' * 6000,
        ):
            self.check(raw, "stdio", "invalid_config")
        for raw in (
            b"[mcp_servers.powerplanmanager]\ncommand=1\ncommand=2\n",
            b'mcp_servers = "PRIVATE"\n', b"SECRET-SYNTAX\n",
        ):
            self.check(raw, "codex", "invalid_config")
        self.check(b" " * (MAX_CONFIG_BYTES + 1), "stdio", "config_too_large")

    def test_intended_paths_are_explicit_lexical_local_forms(self):
        for path in (
            r"\\host\folder\python.exe", r".venv\python.exe", r"C:python.exe",
            r"C:\one\..\python.exe", r"C:\one \python.exe", r"C:\one\\python.exe",
            r"C:\one:stream\python.exe", "C:\\invisible\u202e\\python.exe",
            "C:\\bad\x00\\python.exe", r"C:\one\unknown.exe",
        ):
            with self.subTest(path=path):
                self.assertEqual(inspect_config(json_config(), kind="stdio",
                                                command=path, script=SCRIPT),
                                 {"status": "invalid_request", "connection": "not_checked"})
        self.assertEqual(inspect_config(json_config(), kind=[], command=PYTHON, script=SCRIPT),
                         {"status": "invalid_request", "connection": "not_checked"})

    def test_cli_bounds_stdin_and_never_reads_it_on_invalid_arguments(self):
        class Stream:
            def __init__(self, fail=False):
                self.fail = fail
                self.reads = []

            def read(self, size):
                self.reads.append(size)
                if self.fail:
                    raise OSError("PRIVATE")
                return b"x" * size

        for args, fail, status, reads in (
            (["wrong", PYTHON, SCRIPT], False, "invalid_request", []),
            (["stdio", PYTHON, SCRIPT], True, "input_unavailable", [MAX_CONFIG_BYTES + 1]),
            (["stdio", PYTHON, SCRIPT], False, "config_too_large", [MAX_CONFIG_BYTES + 1]),
        ):
            stream = Stream(fail)
            output = io.StringIO()
            self.assertEqual(main(args, stream, output), 2)
            self.assertEqual(json.loads(output.getvalue()),
                             {"status": status, "connection": "not_checked"})
            self.assertEqual(stream.reads, reads)

    def test_actual_source_cli_uses_only_piped_input_and_prints_one_redacted_json(self):
        for kind, raw, expected, code in (
            ("codex", toml_entry().encode(), "entry_matches", 0),
            ("codex", toml_entry(enabled=False).encode(), "marked_disabled", 1),
            ("stdio", json_config(), "entry_matches", 0),
            ("stdio", json_config({"command": "SENSITIVE-OTHER"}), "conflicting_entry", 1),
            ("stdio", b'{"token":"PRIVATE",}', "invalid_config", 2),
        ):
            with self.subTest(kind=kind, expected=expected):
                proc = subprocess.run(
                    [sys.executable, "-B", str(SRC / "agent_config_check.py"), kind, PYTHON, SCRIPT],
                    input=raw, capture_output=True, timeout=10,
                )
                self.assertEqual(proc.returncode, code)
                self.assertEqual(proc.stderr, b"")
                self.assertEqual(proc.stdout.count(b"\n"), 1)
                self.assertEqual(json.loads(proc.stdout),
                                 {"status": expected, "connection": "not_checked"})


if __name__ == "__main__":
    unittest.main()
