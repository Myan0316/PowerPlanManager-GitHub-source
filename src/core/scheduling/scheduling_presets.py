"""Local, topology-bound CPU scheduling choices. No process or power writes."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from core.common import app_settings
from core.scheduling import cpu_topology
from core.common.paths import data_directory
from core.power.personal_preset_store import preset_name
from core.rules.rule_book import _claim_lock, _write_reviewed_value


MAX_ROWS = 24
MAX_BYTES = 32768
_KEY = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[a-f0-9]{32}")


class PresetUnavailable(ValueError):
    pass


def topology_key(snapshot):
    """Fingerprint the complete trusted native snapshot, not just the CPU count."""
    if (type(snapshot) is not dict or snapshot.get("status") != "available"
            or snapshot.get("source") != cpu_topology.SOURCE
            or type(snapshot.get("schema_version")) is not int
            or snapshot["schema_version"] != cpu_topology.SCHEMA_VERSION
            or snapshot.get("reason") is not None or type(snapshot.get("groups")) is not list
            or len(snapshot["groups"]) != 1):
        raise PresetUnavailable("topology_unverified")
    group = snapshot["groups"][0]
    active = _numbers(group["processor_numbers"])
    if (type(group["group_id"]) is not int or group["group_id"] != 0
            or type(group["logical_processor_count"]) is not int
            or group["logical_processor_count"] != len(active)
            or type(snapshot["logical_processor_count"]) is not int
            or snapshot["logical_processor_count"] != len(active)):
        raise PresetUnavailable("topology_unverified")
    return sha256(_encode(snapshot)).hexdigest(), active


def _numbers(items):
    if (type(items) is not list or not 1 <= len(items) <= 64
            or any(type(i) is not int or not 0 <= i < 64 for i in items)
            or items != sorted(set(items))):
        raise PresetUnavailable("invalid_cpus")
    return items


def setting(kind, processors):
    if kind in ("affinity", "cpu_sets"):
        return _numbers(processors)
    if kind == "priority" and type(processors) is list and not processors:
        return []
    raise PresetUnavailable("invalid_setting")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise PresetUnavailable("invalid_store")
    return value


def _revision(raw):
    return sha256(raw).hexdigest() if raw is not None else "empty"


def _ordinary(info, predicate):
    return predicate(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _record(record):
    fields = {"id", "name", "app", "topology", "kind", "processors"}
    if (type(record) is not dict or set(record) not in (fields, fields | {"executable"})
            or type(record["id"]) is not str or not _ID.fullmatch(record["id"])
            or type(record["topology"]) is not str or not _KEY.fullmatch(record["topology"])
            or preset_name(record["name"]) != record["name"]
            or app_settings.validate_process_name(record["app"]) != record["app"]):
        raise PresetUnavailable("invalid_store")
    setting(record["kind"], record["processors"])
    if "executable" in record and (record["kind"] not in ("affinity", "cpu_sets", "priority") or type(record["executable"]) is not str
                                   or not _KEY.fullmatch(record["executable"])):
        raise PresetUnavailable("invalid_store")
    return record


def public(record):
    # Fingerprints are local verification details, not renderer input/output.
    fields = {k: v for k, v in record.items() if k not in {"topology", "executable"}}
    if "executable" in record:
        fields["application_bound"] = True
    return fields


class SchedulingPresetStore:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else data_directory()
        self.path = self.directory / "cpu-scheduling-presets.json"

    def _folder(self, *, create=False):
        path = self.directory
        if not path.is_absolute() or ".." in path.parts or path.name != "PowerPlanManager":
            raise PresetUnavailable("invalid_store")
        if os.name == "nt":
            import ctypes
            if not re.fullmatch(r"[A-Za-z]:", path.drive):
                raise PresetUnavailable("invalid_store")
            drive = ctypes.WinDLL("kernel32", winmode=0x800).GetDriveTypeW
            drive.argtypes = [ctypes.c_wchar_p]
            drive.restype = ctypes.c_uint
            if drive(path.anchor) != 3:
                raise PresetUnavailable("invalid_store")
        for parent in (*reversed(path.parents), path):
            try:
                info = parent.lstat()
            except FileNotFoundError:
                if not create or parent != path:
                    return False
                parent.mkdir(exist_ok=True)
                info = parent.lstat()
            if not _ordinary(info, stat.S_ISDIR):
                raise PresetUnavailable("invalid_store")
        return True

    def _raw(self):
        if not self._folder():
            return None
        try:
            listed = self.path.lstat()
        except FileNotFoundError:
            return None
        if not _ordinary(listed, stat.S_ISREG) or listed.st_nlink != 1:
            raise PresetUnavailable("invalid_store")
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
        with os.fdopen(os.open(self.path, flags), "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not os.path.samestat(listed, before) or before.st_nlink != 1
                    or not 0 < before.st_size <= MAX_BYTES):
                raise PresetUnavailable("invalid_store")
            raw = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
            if (len(raw) != before.st_size or after.st_nlink != 1 or after.st_size != before.st_size
                    or after.st_mtime_ns != before.st_mtime_ns or after.st_ctime_ns != before.st_ctime_ns):
                raise PresetUnavailable("invalid_store")
        if not os.path.samestat(listed, self.path.lstat()):
            raise PresetUnavailable("invalid_store")
        return raw

    def read(self):
        raw = self._raw()
        if raw is None:
            return None, []
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (type(value) is not dict or set(value) != {"version", "items"}
                or type(value["version"]) is not int or value["version"] != 1
                or type(value["items"]) is not list or len(value["items"]) > MAX_ROWS):
            raise PresetUnavailable("invalid_store")
        items = [_record(row) for row in value["items"]]
        if (len({row["id"] for row in items}) != len(items)
                or len({row["name"].casefold() for row in items}) != len(items)):
            raise PresetUnavailable("invalid_store")
        return raw, items

    def list(self):
        raw, items = self.read()
        return {"status": "ready", "revision": _revision(raw), "items": [public(item) for item in items]}

    def reviewed(self, revision):
        raw, items = self.read()
        if type(revision) is not str or _revision(raw) != revision:
            raise PresetUnavailable("changed")
        return raw, items

    @contextmanager
    def _lock(self):
        if not self._folder(create=True):
            raise PresetUnavailable("invalid_store")
        path = self.directory / ".cpu-scheduling-presets.lock"
        try:
            listed = path.lstat()
        except FileNotFoundError:
            listed = None
        if listed is not None and (not _ordinary(listed, stat.S_ISREG) or listed.st_nlink != 1):
            raise PresetUnavailable("invalid_store")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "r+b") as lock:
            opened = os.fstat(lock.fileno())
            if (not _ordinary(opened, stat.S_ISREG) or opened.st_nlink != 1
                    or not os.path.samestat(opened, path.lstat())
                    or listed is not None and not os.path.samestat(listed, opened)):
                raise PresetUnavailable("invalid_store")
            _claim_lock(lock)
            yield

    def save(self, expected, items, *, publish_guard):
        records = [_record(item) for item in items]
        if len(records) > MAX_ROWS:
            raise PresetUnavailable("full")
        if (len({r["id"] for r in records}) != len(records)
                or len({r["name"].casefold() for r in records}) != len(records)):
            raise PresetUnavailable("duplicate_name")
        value = _encode({"version": 1, "items": records}) + b"\n"
        if len(value) > MAX_BYTES:
            raise PresetUnavailable("full")
        with self._lock():
            if self._raw() != expected:
                raise PresetUnavailable("changed")
            if value != expected:
                _write_reviewed_value(self.path, value, expected, publish_guard=publish_guard,
                                      stale_error=PresetUnavailable("changed"), read_current=self._raw)
        return {"status": "saved", "revision": _revision(value)}
