"""Optional SDK interoperability test over the real child-process stdio wire."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SRC = Path(__file__).resolve().parents[2] / "src"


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
                        "get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings", "review_plan", "explain_setting"})
                    for tool in listed.tools:
                        self.assertTrue(tool.annotations.read_only_hint)
                    self.assertEqual(text_payload(await client.call_tool("get_power_state", {})),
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
                    group = "54533251-82BE-4824-96C1-47B60B740D00"
                    setting = "BC5038F7-23E0-4960-96DA-33ABAF5935EC"
                    arguments = {"group_id": group, "setting_id": setting}
                    cli = subprocess.run([sys.executable, str(SRC / "query_cli.py"), "explain_setting", group, setting],
                                         env=dict(os.environ, LOCALAPPDATA=temp), timeout=10,
                                         capture_output=True, text=True, check=True)
                    self.assertEqual(text_payload(await client.call_tool("explain_setting", arguments)),
                                     json.loads(cli.stdout))
                    unknown = await client.call_tool("explain_setting", {**arguments, "setting_id": group})
                    self.assertTrue(unknown.is_error)
                    settings.write_text('{"ExternalReadOnly":false}', encoding="utf-8")
                    self.assertEqual(text_payload(await client.call_tool("explain_setting", arguments)),
                                     {"status": "denied", "reason": "external_read_not_enabled"})
                    self.assertEqual(text_payload(await client.call_tool("get_capabilities", {})),
                                     {"status": "denied", "reason": "external_read_not_enabled"})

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
                                 ("activate", {}),
                                 ("list_power_settings", {"plan_id": "unknown"}),
                                 ("review_plan", {"confirmed": True}),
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
