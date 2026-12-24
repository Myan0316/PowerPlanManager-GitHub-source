"""Single-preset portable exchange; no native writes or application identities."""

import json

from core.common.app_settings import validate_process_name
from core.power.personal_preset_store import _constant, preset_name
from core.scheduling.scheduling_presets import (
    PresetUnavailable, _encode, _numbers, _unique, setting, topology_key,
)


SUFFIX = ".ppm-cpu-preset.json"
MAX_BYTES = 8192
_FORMAT = "PowerPlanManager.cpu-scheduling-preset"
_FIELDS = {"format", "file_version", "name", "app", "kind", "processors", "topology"}
_TOPOLOGY_FIELDS = {"active_processors", "cores"}


def _structure(value):
    if type(value) is not dict or set(value) != _TOPOLOGY_FIELDS:
        raise ValueError("invalid groups")
    active = _numbers(value["active_processors"])
    cores = value["cores"]
    if type(cores) is not list or not 1 <= len(cores) <= 64:
        raise ValueError("invalid cores")
    found, previous = [], None
    for core in cores:
        if (type(core) is not dict or set(core) != {"processors", "efficiency_class"}
                or type(core["efficiency_class"]) is not int or not 0 <= core["efficiency_class"] <= 255):
            raise ValueError("invalid core class")
        processors = _numbers(core["processors"])
        if previous is not None and processors <= previous:
            raise ValueError("invalid core order")
        previous = processors
        found.extend(processors)
    if sorted(found) != active:
        raise ValueError("incomplete core membership")
    return value


def portable_topology(snapshot):
    """Return the local key and canonical group-0 structure, not a machine ID."""
    key, active = topology_key(snapshot)
    cores = snapshot["cores"]
    if (type(cores) is not list or type(snapshot["physical_core_count"]) is not int
            or len(cores) != snapshot["physical_core_count"]):
        raise PresetUnavailable("topology_unverified")
    result = []
    for core in cores:
        members = core["logical_processors"]
        if (type(members) is not list
                or any(type(c["group_id"]) is not int or c["group_id"] != 0 for c in members)
                or type(core["smt"]) is not bool or core["smt"] != (len(members) > 1)):
            raise PresetUnavailable("topology_unverified")
        result.append({"efficiency_class": core["efficiency_class"],
                       "processors": [c["processor_number"] for c in members]})
    try:
        return key, _structure({"active_processors": active, "cores": result})
    except (ValueError, TypeError, KeyError):
        raise PresetUnavailable("topology_unverified") from None


def parse_file(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise PresetUnavailable("invalid_file")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
        if (type(value) is not dict or set(value) != _FIELDS or value["format"] != _FORMAT
                or type(value["file_version"]) is not int or value["file_version"] != 1
                or preset_name(value["name"]) != value["name"]
                or validate_process_name(value["app"]) != value["app"]):
            raise ValueError("invalid portable preset")
        structure = _structure(value["topology"])
        processors = setting(value["kind"], value["processors"])
        active = set(structure["active_processors"])
        if not set(processors) <= active or (value["kind"] == "affinity" and set(processors) == active):
            raise ValueError("invalid logical processors")
        return value
    except (ValueError, TypeError, KeyError, RecursionError):
        raise PresetUnavailable("invalid_file") from None


def encode_file(record, snapshot):
    key, structure = portable_topology(snapshot)
    if record["topology"] != key:
        raise PresetUnavailable("incompatible_topology")
    # Never serialize the source ID, machine-local topology key, EXE path,
    # exact-image binding, CPU Set IDs, process state or automatic policy.
    raw = _encode({"format": _FORMAT, "file_version": 1, "name": record["name"],
                   "app": record["app"], "kind": record["kind"],
                   "processors": record["processors"], "topology": structure}) + b"\n"
    parse_file(raw)
    return raw
