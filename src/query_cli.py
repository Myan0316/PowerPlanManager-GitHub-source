"""Source CLI for the opt-in Batch 1A read-only interface.

Run as python src/query_cli.py <query>. This entry never starts desktop code.
"""

import json
import sys

from core import app_settings
from core.read_queries import QUERY_NAMES, ReadOnlyQueries


def _allowed():
    try:
        return app_settings.read_settings(strict=True)["ExternalReadOnly"] is True
    except (KeyError, ValueError):
        return False


def execute(arguments, *, allowed=_allowed, make_queries=ReadOnlyQueries):
    arguments = list(arguments)
    if arguments == ["--help"]:
        return 0, {"command": "python src/query_cli.py <query>", "queries": list(QUERY_NAMES)}
    if len(arguments) != 1 or arguments[0] not in QUERY_NAMES:
        return 2, {"status": "error", "reason": "unknown_query_or_arguments"}
    if not allowed():
        return 3, {"status": "denied", "reason": "external_read_not_enabled"}
    query = arguments[0]
    reader = make_queries()
    # Use a closed dispatch table rather than exposing attributes by input.
    handlers = {"get_capabilities": reader.get_capabilities,
                "get_power_state": reader.get_power_state,
                "get_sensor_snapshot": reader.get_sensor_snapshot,
                "list_power_settings": reader.list_power_settings}
    result = handlers[query]()
    if not allowed():
        return 3, {"status": "denied", "reason": "external_read_not_enabled"}
    if query == "get_capabilities":
        result = {**result, "external_access": "read_only"}
    return 0, {"query": query, "result": result}


def main(argv=None, output=None):
    status, result = execute(sys.argv[1:] if argv is None else argv)
    print(json.dumps(result, allow_nan=False), file=sys.stdout if output is None else output)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
