"""Optional MCP stdio adapter for the same local query gate as the source CLI."""

import json
import sys

from query_cli import PLAN_QUERIES, execute
from core.validation import GUID_TEXT, resolve_guid


def build_server(run_query=execute):
    import anyio
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

    descriptions = {
        "get_capabilities": "Report available local read-only queries or that access is disabled.",
        "get_power_state": "Read verified Windows power-plan state without reconciling app writes.",
        "get_sensor_snapshot": "Take one basic sensor snapshot without starting background polling.",
        "list_power_settings": "Read allowlisted settings and AC/DC values of a verified plan; default: active plan.",
        "review_plan": "Check verified plan settings for known conflicts, possible tradeoffs and missing evidence.",
    }
    empty_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    plan_schema = {"type": "object", "properties": {
        "plan_id": {"type": "string", "pattern": "^" + GUID_TEXT.replace("a-f", "a-fA-F") + "$"}
    }, "additionalProperties": False}

    def schema(name):
        if name in PLAN_QUERIES:
            return plan_schema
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
        valid = params.name in descriptions and options in (None, {})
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
        _, payload = await anyio.to_thread.run_sync(
            run_query, args, limiter=one_read_at_a_time)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, allow_nan=False))],
                              structuredContent=payload)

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
