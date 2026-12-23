"""Offline check for the PowerPlanManager entry in explicitly supplied config.

Run python src/agent_config_check.py codex|stdio PYTHON_EXE QUERY_MCP_PY
and provide a UTF-8 TOML or JSON document on stdin. This does not open
the configured files, start an MCP client, or check the app's permission.
"""

import json
import re
import sys
import tomllib
import unicodedata


MAX_CONFIG_BYTES = 128 * 1024
_SERVER = "powerplanmanager"
_ROOT_BY_FORMAT = {"codex": "mcp_servers", "stdio": "mcpServers"}
_FORBIDDEN = frozenset('<>:"/|?*')


def _result(status):
    return {"status": status, "connection": "not_checked"}


def _absolute_windows_path(value, filename):
    # This is lexical only: no drive, link, executable or file is checked.
    if (type(value) is not str or len(value) > 520 or
            not re.match(r"^[A-Za-z]:\\", value)):
        return False
    parts = value[3:].split("\\")
    return (parts[-1].lower() == filename
            and all(part and not part.endswith((".", " ")) for part in parts)
            and all(ch not in _FORBIDDEN and unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
                    for part in parts for ch in part))


def _valid_intent(kind, command, script):
    return (type(kind) is str and kind in _ROOT_BY_FORMAT
            and _absolute_windows_path(command, "python.exe")
            and _absolute_windows_path(script, "query_mcp.py"))


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("non-JSON number")


def inspect_config(raw, *, kind, command, script):
    """Compare one supplied snippet or config layer, not effective settings."""
    if not _valid_intent(kind, command, script) or type(raw) is not bytes:
        return _result("invalid_request")
    if len(raw) > MAX_CONFIG_BYTES:
        return _result("config_too_large")
    try:
        decoded = raw.decode("utf-8")
        parsed = (tomllib.loads(decoded) if kind == "codex" else
                  json.loads(decoded, object_pairs_hook=_unique_json_object,
                             parse_constant=_reject_constant))
    except (ValueError, RecursionError):
        return _result("invalid_config")
    if type(parsed) is not dict:
        return _result("invalid_config")

    key = _ROOT_BY_FORMAT[kind]
    # The JSON preview is an individual entry to merge, not a full config.
    if kind == "stdio" and _SERVER in parsed:
        return _result("needs_review" if key in parsed else "snippet_only")
    if key not in parsed:
        return _result("missing_entry")
    servers = parsed[key]
    if type(servers) is not dict:
        return _result("invalid_config")
    if _SERVER not in servers:
        return _result("missing_entry")
    entry = servers[_SERVER]
    if type(entry) is not dict:
        return _result("conflicting_entry")
    if entry.get("command") != command or entry.get("args") != [script]:
        return _result("conflicting_entry")
    supported = {"command", "args", "enabled"} if kind == "codex" else {"command", "args"}
    if not entry.keys() <= supported:
        # Do not interpret environment overrides, transport fields, or client policy.
        return _result("needs_review")
    if kind == "codex" and "enabled" in entry:
        if type(entry["enabled"]) is not bool:
            return _result("needs_review")
        if not entry["enabled"]:
            return _result("marked_disabled")
    # No path canonicalization, file identity, client connection, or access claim.
    return _result("entry_matches")


def main(argv=None, stdin=None, output=None):
    args = list(sys.argv[1:] if argv is None else argv)
    output = sys.stdout if output is None else output
    if args == ["--help"]:
        print(json.dumps({
            "command": "python src/agent_config_check.py codex|stdio PYTHON_EXE QUERY_MCP_PY",
            "input": "one UTF-8 TOML or JSON document on stdin",
            "maximum_bytes": MAX_CONFIG_BYTES,
            "connection": "not_checked",
        }), file=output)
        return 0
    if len(args) != 3 or not _valid_intent(*args):
        result = _result("invalid_request")
    else:
        stream = sys.stdin.buffer if stdin is None else stdin
        try:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        except OSError:
            result = _result("input_unavailable")
        else:
            result = inspect_config(raw, kind=args[0], command=args[1], script=args[2])
    print(json.dumps(result), file=output)
    if result["status"] == "entry_matches":
        return 0
    return 2 if result["status"] in {"invalid_request", "invalid_config", "config_too_large",
                                     "input_unavailable"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
