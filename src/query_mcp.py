"""Optional MCP stdio adapter for the same local query gate as the source CLI."""

import json
import sys

from query_cli import execute


def build_server(run_query=execute):
    import anyio
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

    descriptions = {
        "get_capabilities": "Report available local read-only queries or that access is disabled.",
        "get_power_state": "Read verified Windows power-plan state without reconciling app writes.",
        "get_sensor_snapshot": "Take one basic sensor snapshot without starting background polling.",
        "list_power_settings": "Read allowlisted settings and AC/DC values of the verified active plan.",
    }
    empty_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                  idempotentHint=True, openWorldHint=False)
    one_read_at_a_time = anyio.CapacityLimiter(1)

    async def list_tools(context, params):
        return ListToolsResult(tools=[
            Tool(name=name, description=description, inputSchema=empty_schema, annotations=annotations)
            for name, description in descriptions.items()
        ])

    async def call_tool(context, params):
        if params.name not in descriptions or params.arguments not in (None, {}):
            payload = {"status": "error", "reason": "unknown_query_or_arguments"}
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))],
                                  structuredContent=payload, isError=True)
        _, payload = await anyio.to_thread.run_sync(
            run_query, [params.name], limiter=one_read_at_a_time)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, allow_nan=False))],
                              structuredContent=payload)

    return Server("PowerPlanManager Read-Only", version="1.0",
                  on_list_tools=list_tools, on_call_tool=call_tool,
                  get_tool_input_schema=lambda name: empty_schema if name in descriptions else None)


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
