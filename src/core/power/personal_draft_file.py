"""Versioned exchange of a single inactive personal draft, never a Windows plan."""

import json

from core.power.personal_preset_store import _constant, _draft, _unique, preset_name
from core.power.preset_draft import parse_draft

SUFFIX = ".ppm-draft.json"
MAX_BYTES = 8192
_FORMAT = "PowerPlanManager.personal-draft"
_VERSION = 1


def parse_file(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("invalid draft file size")
    try:
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
        if (type(envelope) is not dict or set(envelope) != {"format", "file_version", "name", "draft"} or
                envelope["format"] != _FORMAT or type(envelope["file_version"]) is not int or
                envelope["file_version"] != _VERSION):
            raise ValueError("unsupported draft file")
        name = preset_name(envelope["name"])
        if name != envelope["name"]:
            raise ValueError("invalid draft file name")
        plan, supply, changes = parse_draft(json.dumps(envelope["draft"], allow_nan=False))
        return {"name": name, "draft": _draft(plan, supply, changes.items())}
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid personal draft file") from None


def encode_file(record):
    envelope = {"format": _FORMAT, "file_version": _VERSION,
                "name": record["name"], "draft": record["draft"]}
    raw = (json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    parse_file(raw)
    return raw
