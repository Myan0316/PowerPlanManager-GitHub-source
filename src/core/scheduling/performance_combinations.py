"""Named local references to separately saved CPU presets and Windows plans."""
import json
from uuid import uuid4

from core.common.validation import resolve_guid
from core.scheduling.scheduling_presets import (
    MAX_ROWS, MAX_BYTES, _ID, _encode, _revision, _unique, PresetUnavailable,
    SchedulingPresetStore, _write_reviewed_value, preset_name,
)


def _record(value):
    if (type(value) is not dict or set(value) != {"id", "name", "plan_id", "preset_id"}
            or type(value["id"]) is not str or not _ID.fullmatch(value["id"])
            or type(value["preset_id"]) is not str or not _ID.fullmatch(value["preset_id"])
            or preset_name(value["name"]) != value["name"]
            or resolve_guid(value["plan_id"]) != value["plan_id"]):
        raise PresetUnavailable("invalid_store")
    return value


def new_record(name, plan, preset):
    return _record({"id": uuid4().hex, "name": preset_name(name), "plan_id": plan, "preset_id": preset})


class PerformanceCombinationStore(SchedulingPresetStore):
    """Same guarded local directory and cooperative lock as CPU presets.

    Separate file/envelope; no duplicate settings or active/automatic bit.
    """
    def __init__(self, directory=None):
        super().__init__(directory)
        self.path = self.directory / "performance-combinations.json"

    def read(self):
        raw = self._raw()
        if raw is None:
            return None, []
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (type(value) is not dict or set(value) != {"version", "items"}
                or type(value["version"]) is not int or value["version"] != 1
                or type(value["items"]) is not list or len(value["items"]) > MAX_ROWS):
            raise PresetUnavailable("invalid_store")
        rows = [_record(row) for row in value["items"]]
        if len({r["id"] for r in rows}) != len(rows) or len({r["name"].casefold() for r in rows}) != len(rows):
            raise PresetUnavailable("invalid_store")
        return raw, rows

    def list(self):
        raw, rows = self.read()
        return {"status": "ready", "revision": _revision(raw), "items": rows}

    def save(self, expected, items, *, publish_guard):
        rows = [_record(row) for row in items]
        if len(rows) > MAX_ROWS:
            raise PresetUnavailable("full")
        if len({r["id"] for r in rows}) != len(rows) or len({r["name"].casefold() for r in rows}) != len(rows):
            raise PresetUnavailable("duplicate_name")
        raw = _encode({"version": 1, "items": rows}) + b"\n"
        if len(raw) > MAX_BYTES:
            raise PresetUnavailable("full")
        with self._lock():
            if self._raw() != expected:
                raise PresetUnavailable("changed")
            if raw != expected:
                _write_reviewed_value(self.path, raw, expected, publish_guard=publish_guard,
                                      stale_error=PresetUnavailable("changed"), read_current=self._raw)
        return {"status": "saved", "revision": _revision(raw)}
