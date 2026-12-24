"""Hypothetical Agent CPU policy preview against one fresh topology snapshot."""

import json

from core.scheduling import cpu_topology
from core.scheduling.scheduling_presets import setting, topology_key


_MAX_JSON = 16384
_KINDS = ("affinity", "cpu_sets", "priority")
_INVALID = "invalid_cpu_policy_draft"


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _integer(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def _array(items, low=1, high=64):
    return {"type": "array", "items": items, "minItems": low, "maxItems": high}


_NUMBER = _integer(0, 63)
_GROUP = _integer(0, 0)
_UNKNOWN = _object({"status": {"const": "unknown"}, "reason": {"const": "not_proven"}})
_TOPOLOGY = _object({
    "schema_version": _integer(cpu_topology.SCHEMA_VERSION, cpu_topology.SCHEMA_VERSION),
    "status": {"const": "available"},
    "reason": {"type": "null"},
    "source": {"const": cpu_topology.SOURCE},
    "physical_core_count": _integer(1, 64),
    "logical_processor_count": _integer(1, 64),
    "smt_active": {"type": "boolean"},
    "groups": _array(_object({"group_id": _GROUP, "logical_processor_count": _integer(1, 64),
                              "processor_numbers": _array(_NUMBER)}), high=1),
    "cores": _array(_object({
        "core_index": _NUMBER,
        "smt": {"type": "boolean"},
        "efficiency_class": _integer(0, 255),
        "logical_processors": _array(_object({"group_id": _GROUP, "processor_number": _NUMBER})),
    })),
    "core_type": _UNKNOWN,
    "ccd": _UNKNOWN,
})
CPU_POLICY_INPUT_SCHEMA = _object({
    "schema_version": _integer(1, 1),
    "kind": {"enum": list(_KINDS), "description": "priority previews only Below Normal."},
    "topology": {**_TOPOLOGY, "description": "The complete prior get_cpu_topology result, not its envelope."},
    "processors": {**_array(_NUMBER, low=0), "uniqueItems": True,
                   "description": "Ascending logical processor numbers in group 0; empty only for priority."},
})


def _matches(schema, value):
    """Validate the bounded, closed schema above, including exact integer types."""
    if "const" in schema:
        return type(value) is type(schema["const"]) and value == schema["const"]
    if "enum" in schema:
        return type(value) is str and value in schema["enum"]
    kind = schema["type"]
    if kind == "object":
        props = schema["properties"]
        return (type(value) is dict and value.keys() == props.keys()
                and all(_matches(field, value[key]) for key, field in props.items()))
    if kind == "array":
        return (type(value) is list and schema["minItems"] <= len(value) <= schema["maxItems"]
                and all(_matches(schema["items"], item) for item in value))
    if kind == "integer":
        return type(value) is int and schema["minimum"] <= value <= schema["maximum"]
    if kind == "boolean":
        return type(value) is bool
    return kind == "null" and value is None


def _unique(items):
    value = dict(items)
    if len(value) != len(items):
        raise ValueError(_INVALID)
    return value


def _nonfinite(_):
    raise ValueError(_INVALID)


def _snapshot(snapshot):
    if not _matches(_TOPOLOGY, snapshot):
        raise ValueError(_INVALID)
    key, active = topology_key(snapshot)
    cores = snapshot["cores"]
    members = []
    for index, core in enumerate(cores):
        numbers = [item["processor_number"] for item in core["logical_processors"]]
        if core["core_index"] != index or core["smt"] != (len(numbers) > 1):
            raise ValueError(_INVALID)
        members.extend(setting("affinity", numbers))
    if (snapshot["physical_core_count"] != len(cores)
            or snapshot["smt_active"] != any(core["smt"] for core in cores)
            or sorted(members) != active):
        raise ValueError(_INVALID)
    return key, active


def preview_cpu_policy(raw_json, read_topology):
    """Compare a group-0 policy proposal only; never open or bind a process."""
    if type(raw_json) is not str or len(raw_json) > _MAX_JSON:
        raise ValueError(_INVALID)
    try:
        request = json.loads(raw_json, object_pairs_hook=_unique, parse_constant=_nonfinite)
        if not _matches(CPU_POLICY_INPUT_SCHEMA, request):
            raise ValueError(_INVALID)
        kind = request["kind"]
        processors = setting(kind, request["processors"])
        prior, _ = _snapshot(request["topology"])
    except (ValueError, RecursionError, OverflowError):
        raise ValueError(_INVALID) from None

    def result(reason=None):
        return {"status": "blocked" if reason else "preview_only", "reason": reason,
                "kind": kind, "group_id": 0,
                "processors": [] if reason else list(processors),
                "priority": "below_normal" if not reason and kind == "priority" else None,
                "local_confirmation": "required", "system_write": False, "saved": False,
                "target_checked": False}

    try:
        current = read_topology()
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return result("topology_unavailable")
    if type(current) is not dict or current.get("status") != "available":
        return result("topology_unavailable")
    try:
        fresh, active = _snapshot(current)
    except ValueError:
        return result("topology_unsupported_or_unverified")
    if prior != fresh:
        return result("topology_changed")
    if not set(processors) <= set(active):
        return result("processor_not_active")
    return result()
