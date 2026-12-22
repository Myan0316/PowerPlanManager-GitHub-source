"""Source CLI for the opt-in Batch 1A read-only interface.

Run as python src/query_cli.py <query>. This entry never starts desktop code.
"""

import json
import sys

from core import app_settings
from core.read_queries import QUERY_NAMES, ReadOnlyQueries
from core.setting_explanation import UnsupportedSettingError, explain_setting
from core.validation import resolve_guid


PLAN_QUERIES = ("list_power_settings", "review_plan")


def _allowed():
    try:
        return app_settings.read_settings(strict=True)["ExternalReadOnly"] is True
    except (KeyError, ValueError):
        return False


def execute(arguments, *, allowed=_allowed, make_queries=ReadOnlyQueries):
    arguments = list(arguments)
    if arguments == ["--help"]:
        return 0, {"command": "python src/query_cli.py <query>", "queries": list(QUERY_NAMES),
                   "optional_arguments": {name: ["plan_id"] for name in PLAN_QUERIES},
                   "required_arguments": {"explain_setting": ["group_id", "setting_id"]}}
    selected_base = len(arguments) == 2 and arguments[0] in PLAN_QUERIES
    explaining = len(arguments) == 3 and arguments[0] == "explain_setting"
    if not (selected_base or explaining or
            (len(arguments) == 1 and arguments[0] in QUERY_NAMES and arguments[0] != "explain_setting")):
        return 2, {"status": "error", "reason": "unknown_query_or_arguments"}
    if not allowed():
        return 3, {"status": "denied", "reason": "external_read_not_enabled"}
    query = arguments[0]
    if explaining:
        try:
            result = explain_setting(*arguments[1:])
        except UnsupportedSettingError:
            return 2, {"status": "error", "reason": "unsupported_setting"}
        except ValueError:
            return 2, {"status": "error", "reason": "invalid_setting_id"}
        if not allowed():
            return 3, {"status": "denied", "reason": "external_read_not_enabled"}
        return 0, {"query": query, "result": result}
    base = None
    if selected_base:
        try:
            base = resolve_guid(arguments[1])
        except ValueError:
            return 2, {"status": "error", "reason": "invalid_plan_id"}
    reader = make_queries()
    # Use a closed dispatch table rather than exposing attributes by input.
    handlers = {"get_capabilities": reader.get_capabilities,
                "get_power_state": reader.get_power_state,
                "get_sensor_snapshot": reader.get_sensor_snapshot,
                "list_power_settings": reader.list_power_settings,
                "review_plan": reader.review_plan}
    result = handlers[query](base) if selected_base else handlers[query]()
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
