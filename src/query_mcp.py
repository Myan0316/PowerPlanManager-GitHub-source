"""Optional MCP stdio adapter for the same local query gate as the source CLI."""

import json
import sys

from query_cli import JSON_QUERIES, PLAN_QUERIES, execute
from core.assistant.agent_cpu_preview import CPU_POLICY_INPUT_SCHEMA
from core.assistant.agent_rule_preview import APP_RULES_INPUT_SCHEMA
from core.common.validation import GUID_TEXT, resolve_guid


def build_server(run_query=execute):
    import anyio
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

    descriptions = {
        "get_capabilities": "Report available local read-only queries or that access is disabled.",
        "get_power_state": "Read verified Windows power-plan state without reconciling app writes.",
        "get_sensor_snapshot": "Take one basic sensor snapshot without starting background polling.",
        "get_cpu_topology": "Read Windows active cores, SMT and processor groups; CCD and P/E types are unknown and core indices are snapshot-only.",
        "list_power_settings": "Read allowlisted settings and AC/DC values of a verified plan; default: active plan.",
        "review_plan": "Check verified plan settings for known conflicts, possible tradeoffs and missing evidence.",
        "explain_setting": "Explain one allowlisted power setting; general guidance only, no local values.",
        "preview_preset": "Validate a single supply-side draft against current Windows values; does not apply or save.",
        "propose_preset": "Prepare a pasteable, checked draft from explicit proposals; never applies, saves or grants permission.",
        "preview_app_rules": "Simulate only the supplied application rules and timeline; never inspect running apps, save rules or switch plans.",
        "preview_cpu_policy": "Compare a hypothetical CPU draft with fresh topology; never read a target process, bind, save or apply.",
    }
    empty_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    guid_schema = {"type": "string", "pattern": "^" + GUID_TEXT.replace("a-f", "a-fA-F") + "$"}
    plan_schema = {"type": "object", "properties": {"plan_id": guid_schema}, "additionalProperties": False}
    setting_schema = {"type": "object", "properties": {"group_id": guid_schema, "setting_id": guid_schema},
                      "required": ["group_id", "setting_id"], "additionalProperties": False}
    change_properties = {"group_id": guid_schema, "setting_id": guid_schema,
                         "value": {"type": "integer", "minimum": 0, "maximum": 4294967295},
                         "unit": {"enum": ["s", "%", None]}}
    draft_properties = {
        "schema_version": {"type": "integer", "const": 1}, "plan_id": guid_schema,
        "supply": {"enum": ["ac", "dc"]},
        "changes": {"type": "array", "minItems": 1, "maxItems": 5, "items": {
            "type": "object", "properties": change_properties,
            "required": list(change_properties), "additionalProperties": False}},
    }
    draft_schema = {"type": "object", "properties": draft_properties,
                    "required": list(draft_properties), "additionalProperties": False}
    proposal_schema = {"type": "object", "additionalProperties": False,
                       "required": ["intent", "draft", "reasons"],
                       "properties": {"intent": {"type": "string", "minLength": 1, "maxLength": 200},
                                      "draft": draft_schema,
                                      "reasons": {"type": "array", "minItems": 1, "maxItems": 5,
                                                  "items": {"type": "string", "minLength": 1, "maxLength": 240}}}}

    def schema(name):
        if name in PLAN_QUERIES:
            return plan_schema
        if name == "explain_setting":
            return setting_schema
        if name == "preview_preset":
            return draft_schema
        if name == "propose_preset":
            return proposal_schema
        if name == "preview_app_rules":
            return APP_RULES_INPUT_SCHEMA
        if name == "preview_cpu_policy":
            return CPU_POLICY_INPUT_SCHEMA
        return empty_schema if name in descriptions else None

    annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                  idempotentHint=True, openWorldHint=False)
    one_read_at_a_time = anyio.CapacityLimiter(1)

    async def list_tools(context, params):
        return ListToolsResult(tools=[
            Tool(name=name, description=description, inputSchema=schema(name), annotations=annotations)
            for name, description in descriptions.items()
        ])

    async def call_tool(context, params):
        args = [params.name]
        options = params.arguments
        valid = params.name in descriptions and params.name not in {"explain_setting", *JSON_QUERIES} and options in (None, {})
        if (params.name in JSON_QUERIES and type(options) is dict
                and set(options) == set(schema(params.name)["required"])):
            try:
                args.append(json.dumps(options, allow_nan=False, ensure_ascii=False, separators=(",", ":")))
                valid = True
            except (ValueError, TypeError, RecursionError):
                valid = False
        if (params.name == "explain_setting" and isinstance(options, dict)
                and set(options) == {"group_id", "setting_id"}):
            try:
                args.extend((resolve_guid(options["group_id"]), resolve_guid(options["setting_id"])))
                valid = True
            except ValueError:
                valid = False
        if params.name in PLAN_QUERIES and isinstance(options, dict) and set(options) == {"plan_id"}:
            try:
                args.append(resolve_guid(options["plan_id"]))
                valid = True
            except ValueError:
                valid = False
        if not valid:
            payload = {"status": "error", "reason": "unknown_query_or_arguments"}
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))],
                                  structuredContent=payload, isError=True)
        code, payload = await anyio.to_thread.run_sync(
            run_query, args, limiter=one_read_at_a_time)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, allow_nan=False))],
                              structuredContent=payload, isError=code == 2)

    return Server("PowerPlanManager Read-Only", version="1.0",
                  on_list_tools=list_tools, on_call_tool=call_tool,
                  get_tool_input_schema=schema)


def main():
    try:
        server = build_server()
        import anyio
        from mcp.server.stdio import stdio_server
    except ModuleNotFoundError as error:
        if error.name not in ("mcp", "anyio"):
            raise
        print("Optional MCP SDK missing. See requirements-agent.txt.", file=sys.stderr)
        return 2

    async def serve():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
