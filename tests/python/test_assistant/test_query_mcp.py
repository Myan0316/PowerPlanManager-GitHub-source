"""Optional SDK interoperability test over the real child-process stdio wire."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SRC = Path(__file__).resolve().parents[3] / "src"


@unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK not installed")
class QueryMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_allowlist_cli_parity_and_revocation(self):
        import anyio
        from mcp import Client, StdioServerParameters

        def text_payload(result):
            self.assertFalse(result.is_error)
            if result.structured_content is not None:
                return result.structured_content
            self.assertEqual(len(result.content), 1)
            return json.loads(result.content[0].text)

        with TemporaryDirectory() as temp:
            settings = Path(temp) / "PowerPlanManager" / "settings.json"
            child = StdioServerParameters(command=sys.executable,
                                          args=[str(SRC / "query_mcp.py")],
                                          env={"LOCALAPPDATA": temp})
            with anyio.fail_after(20):
                async with Client(child) as client:
                    listed = await client.list_tools()
                    self.assertEqual({tool.name for tool in listed.tools}, {
                        "get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings", "review_plan",
                        "explain_setting", "preview_preset", "propose_preset", "get_cpu_topology",
                        "preview_app_rules", "preview_cpu_policy"})
                    for tool in listed.tools:
                        self.assertTrue(tool.annotations.read_only_hint)
                    topology = next(tool for tool in listed.tools if tool.name == "get_cpu_topology")
                    self.assertEqual(topology.input_schema, {"type": "object", "properties": {},
                                                             "additionalProperties": False})
                    self.assertEqual(text_payload(await client.call_tool("get_power_state", {})),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual(text_payload(await client.call_tool("get_cpu_topology", {})),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertFalse(settings.exists())
                    settings.parent.mkdir()
                    settings.write_text('{"ExternalReadOnly":true}', encoding="utf-8")
                    cli = subprocess.run([sys.executable, str(SRC / "query_cli.py"), "get_capabilities"],
                                         env=dict(os.environ, LOCALAPPDATA=temp), timeout=10,
                                         capture_output=True, text=True, check=True)
                    self.assertEqual(cli.stderr, "")
                    self.assertEqual(text_payload(await client.call_tool("get_capabilities", {})),
                                     json.loads(cli.stdout))
                    cli = subprocess.run([sys.executable, str(SRC / "query_cli.py"), "get_cpu_topology"],
                                         env=dict(os.environ, LOCALAPPDATA=temp), timeout=10,
                                         capture_output=True, text=True, check=True)
                    self.assertEqual(cli.stderr, "")
                    self.assertTrue((await client.call_tool("get_cpu_topology", {"confirmed": True})).is_error)
                    snapshot = await client.call_tool("get_cpu_topology", {})
                    self.assertFalse(snapshot.is_error)
                    self.assertEqual(snapshot.structured_content, json.loads(cli.stdout))
                    self.assertEqual(json.loads(snapshot.content[0].text), snapshot.structured_content)
                    group = "54533251-82BE-4824-96C1-47B60B740D00"
                    setting = "BC5038F7-23E0-4960-96DA-33ABAF5935EC"
                    arguments = {"group_id": group, "setting_id": setting}
                    cli = subprocess.run([sys.executable, str(SRC / "query_cli.py"), "explain_setting", group, setting],
                                         env=dict(os.environ, LOCALAPPDATA=temp), timeout=10,
                                         capture_output=True, text=True, check=True)
                    self.assertEqual(text_payload(await client.call_tool("explain_setting", arguments)),
                                     json.loads(cli.stdout))
                    draft = {"schema_version": 1, "plan_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                             "supply": "ac", "changes": [{"group_id": group, "setting_id": setting,
                                                           "value": 90, "unit": "%"}]}
                    proposal = {"draft": draft, "intent": "降低处理器上限", "reasons": ["只是建议，未实测"]}
                    for name, raw in (("preview_preset", draft), ("propose_preset", proposal)):
                        cli = subprocess.run([sys.executable, str(SRC / "query_cli.py"), name, json.dumps(raw)],
                                             env=dict(os.environ, LOCALAPPDATA=temp), timeout=10,
                                             capture_output=True, text=True, check=True)
                        self.assertEqual(text_payload(await client.call_tool(name, raw)), json.loads(cli.stdout))
                    unknown = await client.call_tool("explain_setting", {**arguments, "setting_id": group})
                    self.assertTrue(unknown.is_error)
                    settings.write_text('{"ExternalReadOnly":false}', encoding="utf-8")
                    self.assertEqual(text_payload(await client.call_tool("explain_setting", arguments)),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual(text_payload(await client.call_tool("get_capabilities", {})),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual(text_payload(await client.call_tool("get_cpu_topology", {})),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual(text_payload(await client.call_tool("propose_preset", proposal)),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual({p.name for p in settings.parent.iterdir()}, {"settings.json"})

    async def test_hypothetical_previews_via_real_stdio_and_cli_with_read_fixtures(self):
        import anyio
        from mcp import Client, MCPError, StdioServerParameters

        initial = "11111111-1111-4111-8111-111111111111"
        target = "22222222-2222-4222-8222-222222222222"
        private_plan = "33333333-3333-4333-8333-333333333333"
        topology = {
            "schema_version": 1, "status": "available", "reason": None,
            "source": "windows.get_logical_processor_information_ex", "physical_core_count": 1,
            "logical_processor_count": 1, "smt_active": False,
            "groups": [{"group_id": 0, "logical_processor_count": 1, "processor_numbers": [0]}],
            "cores": [{"core_index": 0, "smt": False, "efficiency_class": 0,
                       "logical_processors": [{"group_id": 0, "processor_number": 0}]}],
            "core_type": {"status": "unknown", "reason": "not_proven"},
            "ccd": {"status": "unknown", "reason": "not_proven"},
        }
        draft = {"schema_version": 1, "initial_plan_id": initial, "apps": ["game.exe"],
                 "rules": [{"apps": [0], "target_plan_id": target, "restore": "previous",
                            "restore_plan_id": None, "cooldown_seconds": 3,
                            "condition": {"app_match": "foreground", "power": "ac"}}],
                 "steps": [{"at_seconds": 0, "running": [0], "foreground": 0, "supply": "ac"},
                           {"at_seconds": 1, "running": [], "foreground": None, "supply": "ac"},
                           {"at_seconds": 4, "running": [], "foreground": None, "supply": "ac"}]}
        cpu = {"schema_version": 1, "kind": "affinity", "topology": topology, "processors": [0]}
        tools = {"preview_app_rules": draft, "preview_cpu_policy": cpu}
        rows = ({"id": initial, "active": False}, {"id": target, "active": False},
                {"id": private_plan, "active": True, "name": "PRIVATE_PLAN"})
        # Both processes use the production parsing and permission checks. The
        # fixture supplies only the evidence ports, not any dispatch response.
        bootstrap = f"""
import json, sys
from functools import partial
sys.path.insert(0, {str(SRC)!r})
from core.assistant.read_queries import PlanInventory, ReadOnlyQueries
from query_cli import execute

def _unrelated(*_):
    raise AssertionError("unrelated evidence port opened")

class FixtureQueries(ReadOnlyQueries):
    def __init__(self):
        super().__init__(read_inventory=lambda: PlanInventory({rows!r}, True),
                         read_sample=_unrelated, read_power_settings=_unrelated, supported=True)

    def get_cpu_topology(self):
        return {topology!r}

run_query = partial(execute, make_queries=FixtureQueries)
if len(sys.argv) > 1:
    code, payload = run_query(sys.argv[1:])
    print(json.dumps(payload, allow_nan=False))
    raise SystemExit(code)
import query_mcp
query_mcp.build_server = partial(query_mcp.build_server, run_query)
raise SystemExit(query_mcp.main())
"""
        denied = {"status": "denied", "reason": "external_read_not_enabled"}
        with TemporaryDirectory() as temp:
            settings = Path(temp) / "PowerPlanManager" / "settings.json"
            child = StdioServerParameters(command=sys.executable, args=["-c", bootstrap],
                                          env={"LOCALAPPDATA": temp})
            with anyio.fail_after(20):
                async with Client(child) as client:
                    for name, raw in tools.items():
                        response = await client.call_tool(name, raw)
                        self.assertFalse(response.is_error)
                        self.assertEqual(response.structured_content, denied)
                    self.assertFalse(settings.exists())
                    settings.parent.mkdir()
                    consent = '{"ExternalReadOnly":true}'
                    settings.write_text(consent, encoding="utf-8")
                    for name, raw in tools.items():
                        reply = await client.call_tool(name, raw)
                        self.assertFalse(reply.is_error)
                        cli = subprocess.run([sys.executable, "-c", bootstrap, name, json.dumps(raw)],
                                             env=dict(os.environ, LOCALAPPDATA=temp), text=True,
                                             timeout=10, capture_output=True, check=True)
                        self.assertEqual(cli.stderr, "")
                        self.assertEqual(reply.structured_content, json.loads(cli.stdout))
                        result = reply.structured_content["result"]
                        self.assertEqual(reply.structured_content["query"], name)
                        if name == "preview_app_rules":
                            self.assertEqual(result["status"], "preview_ready")
                            self.assertFalse(result["executed"])
                            self.assertEqual(result["steps"][-1]["active_after"], initial)
                            self.assertNotIn(private_plan, cli.stdout)
                            self.assertNotIn("PRIVATE_PLAN", cli.stdout)
                        else:
                            self.assertEqual(result["status"], "preview_only")
                            self.assertEqual(result["processors"], [0])
                            self.assertFalse(result["system_write"])
                            self.assertFalse(result["target_checked"])
                        try:
                            invalid = await client.call_tool(name, {**raw, "confirmed": True})
                        except MCPError:
                            pass
                        else:
                            self.assertTrue(invalid.is_error)
                    self.assertEqual(settings.read_text(encoding="utf-8"), consent)
                    settings.write_text('{"ExternalReadOnly":false}', encoding="utf-8")
                    for name, raw in tools.items():
                        response = await client.call_tool(name, raw)
                        self.assertFalse(response.is_error)
                        self.assertEqual(response.structured_content, denied)
                    self.assertEqual({p.name for p in settings.parent.iterdir()}, {"settings.json"})

    async def test_rejects_extra_parameters_before_dispatch(self):
        from mcp import Client, MCPError
        sys.path.insert(0, str(SRC))
        from query_mcp import build_server

        dispatched = []

        def call(arguments):
            dispatched.append(arguments)
            return 0, {"status": "ok"}

        async with Client(build_server(call)) as client:
            for name, params in (("get_power_state", {"unexpected": True}),
                                 ("get_cpu_topology", {"confirmed": True}),
                                 ("activate", {}),
                                 ("list_power_settings", {"plan_id": "unknown"}),
                                 ("review_plan", {"confirmed": True}),
                                 ("preview_preset", {"confirmed": True}),
                                 ("propose_preset", {"intent": "试试", "draft": {}, "reasons": [], "confirmed": True}),
                                 ("explain_setting", {}),
                                 ("explain_setting", {"group_id": "unknown", "setting_id": "unknown", "confirmed": True})):
                with self.subTest(name=name):
                    try:
                        response = await client.call_tool(name, params)
                    except MCPError:
                        pass  # The SDK can reject an invalid request before our handler.
                    else:
                        self.assertTrue(response.is_error)
            self.assertEqual(dispatched, [])
            response = await client.call_tool("get_power_state", {})
            self.assertFalse(response.is_error)
            self.assertFalse((await client.call_tool("list_power_settings", {})).is_error)
            base = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
            self.assertFalse((await client.call_tool("list_power_settings", {"plan_id": base})).is_error)
            self.assertFalse((await client.call_tool("review_plan", {"plan_id": base})).is_error)
            self.assertEqual(dispatched, [["get_power_state"], ["list_power_settings"],
                                          ["list_power_settings", base.lower()], ["review_plan", base.lower()]])


if __name__ == "__main__":
    unittest.main()
