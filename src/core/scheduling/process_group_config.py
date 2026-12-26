"""Versioned process-group drafts; no process, affinity, or priority writes."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from threading import RLock
import unicodedata
from uuid import uuid4

from core.common.paths import data_directory
from core.common.app_settings import validate_process_name

_MAX_BYTES = 256 * 1024
_MAX_GROUPS = 128
_MAX_ASSIGNMENTS = 4096
_MAX_CORES = 4096
_MAX_TARGETS = 128
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SNAPSHOT = re.compile(r"[0-9a-f]{64}")
_MODES = {"affinity", "cpuset"}
_PRIORITIES = {"unchanged", "idle", "low", "below", "below_normal", "normal", "above", "above_normal", "high"}
_MISSING = "missing"
_LOCK = RLock()


class InvalidConfig(ValueError):
    pass


def _need(condition, reason="invalid_config"):
    if not condition:
        raise InvalidConfig(reason)


def _keys(value, expected):
    _need(type(value) is dict and set(value) == set(expected))


def _name(value):
    _need(type(value) is str and len(value) <= 256 and
          all(not unicodedata.category(c).startswith("C") for c in value), "invalid_name")
    name = unicodedata.normalize("NFC", value.strip())
    _need(1 <= len(name) <= 32 and all(not unicodedata.category(c).startswith("C") for c in name),
          "invalid_name")
    _need(name.casefold() not in {"all", "所有进程"}, "reserved_name")
    return name


def _id(value):
    _need(type(value) is str and _ID.fullmatch(value) and value.casefold() != "all")
    return value


def _scheme(value):
    _need(type(value["mode"]) is str and value["mode"] in _MODES)
    _need(type(value["prio"]) is str and value["prio"] in _PRIORITIES)
    cores = value["cores"]
    # Preserve legacy logical numbers >63 in the draft; they may require
    # a new device-specific selection. Never silently truncate a selection.
    _need(type(cores) is list and len(cores) <= _MAX_CORES
          and all(type(n) is int and 0 <= n <= 65535 for n in cores)
          and len(set(cores)) == len(cores), "invalid_cores")
    snapshot = value.get("topology_snapshot_id")
    _need(snapshot is None or (type(snapshot) is str and _SNAPSHOT.fullmatch(snapshot)),
          "invalid_topology_snapshot")
    return {"mode": value["mode"], "prio": value["prio"], "cores": sorted(cores),
            "needs_review": True, "topology_snapshot_id": snapshot}


def _empty():
    return {"schema_version": 2, "groups": [], "legacy_assignments": {}}


def _validate(data):
    _need(type(data) is dict)
    legacy = "schema_version" not in data
    if legacy:
        _keys(data, ("groups", "assignments", "optimizing"))
        _need(type(data["optimizing"]) is bool)
        assignments = data["assignments"]
    else:
        _keys(data, ("schema_version", "groups", "legacy_assignments"))
        _need(type(data["schema_version"]) is int and data["schema_version"] == 2)
        assignments = data["legacy_assignments"]
    groups = data["groups"]
    _need(type(groups) is list and len(groups) <= _MAX_GROUPS)
    clean, ids, names = [], set(), set()
    for group in groups:
        fields = ("id", "name", "mode", "prio", "cores") if legacy else (
            "id", "name", "mode", "prio", "cores", "needs_review")
        # A short-lived pre-schema UI already stored this optional stamp.
        # It remains an unresolved draft, not an approved topology or rule.
        if type(group) is dict and "topology_snapshot_id" in group:
            fields += ("topology_snapshot_id",)
        _keys(group, fields)
        if not legacy:
            _need(type(group["needs_review"]) is bool)
        key, name = _id(group["id"]), _name(group["name"])
        _need(key.casefold() not in ids, "duplicate_id")
        _need(name.casefold() not in names, "duplicate_name")
        ids.add(key.casefold())
        names.add(name.casefold())
        clean.append({"id": key, "name": name, **_scheme(group)})
    _need(type(assignments) is dict and len(assignments) <= _MAX_ASSIGNMENTS)
    positions = {group["id"] for group in clean}
    unresolved = {}
    for name, group in assignments.items():
        _need(type(name) is str and len(name) <= 260 and type(group) is str and group in positions,
              "dangling_reference")
        try:
            key = validate_process_name(name)
        except ValueError:
            # Windows executables may have non-ASCII names; preserve a plain
            # basename without turning it into a path or a write authorization.
            key = name.strip().lower()
            _need(bool(key) and key.endswith(".exe") and len(key) > 4 and
                  not any(ch in key for ch in "/\\:") and
                  all(not unicodedata.category(c).startswith("C") for c in key))
        _need(key not in unresolved, "duplicate_assignment")
        unresolved[key] = group
    return {"schema_version": 2, "groups": clean, "legacy_assignments": unresolved}


def _unique(pairs):
    value = dict(pairs)
    _need(len(value) == len(pairs), "duplicate_field")
    return value


def _reject_link(path):
    if path.is_symlink() or (path.exists() and getattr(path.lstat(), "st_file_attributes", 0) & 0x400):
        raise OSError("configuration link or reparse point")


@contextmanager
def _cooperative_file_lock(path):
    """Serialize cooperating app processes; ordinary readers see atomic replacements."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lockfile = path.with_name(path.name + ".lock")
    _reject_link(lockfile)
    with lockfile.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class ProcessGroupStore:
    """Compare revisions, persist draft configuration, and separately hold runtime membership."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path(data_directory()) / "process_groups.json"
        self._revision = None
        self._session_revision = uuid4().hex
        self._members = {}  # instance key -> (group ID, exact private read observation)

    def _read(self):
        _reject_link(self.path)
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return _MISSING, _empty()
        _need(len(raw) <= _MAX_BYTES, "oversize")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        if type(data) is dict and "revision_id" in data:
            generation = data.pop("revision_id")
            _need(type(data.get("schema_version")) is int and data["schema_version"] == 2 and
                  type(generation) is str and re.fullmatch(r"[0-9a-f]{32}", generation))
        return sha256(raw).hexdigest(), _validate(data)

    def _session(self):
        return {"session_revision": self._session_revision,
                "members": {key: value[0] for key, value in self._members.items()}}

    def _set_members(self, members):
        if members != self._members:
            self._members = members
            self._session_revision = uuid4().hex

    def _sync_revision(self, revision):
        if revision != self._revision:
            # An externally replaced group file must not inherit current
            # temporary process memberships by coincidental group ID.
            self._set_members({})
            self._revision = revision

    def _snapshot(self, revision, config):
        return {"status": "missing" if revision == _MISSING else "ready", "revision": revision,
                **deepcopy(config), **self._session()}

    @contextmanager
    def _coordinate_native_write(self):
        """Private cooperative revision fence; never an OS/process CAS."""
        with _LOCK:
            with _cooperative_file_lock(self.path):
                yield

    def current_revision(self):
        with _LOCK:
            try:
                revision, _ = self._read()
                return revision
            except (OSError, ValueError, RuntimeError, RecursionError):
                return None

    def _failure(self, error):
        if isinstance(error, InvalidConfig):
            return {"status": "invalid", "reason": str(error)}
        return {"status": "unavailable", "reason": "read_or_save_failed"}

    def load(self):
        with _LOCK:
            try:
                revision, config = self._read()
                self._sync_revision(revision)
                return self._snapshot(revision, config)
            except (OSError, ValueError, RuntimeError, RecursionError) as error:
                self._set_members({})
                self._revision = None
                return {"status": "unavailable", "reason": str(error) if isinstance(error, InvalidConfig)
                        else "read_or_save_failed", "revision": None, **self._session()}

    def _write(self, revision, config):
        # Compare again after writing a unique staging file. The lock protects
        # cooperating apps; unrelated external writers are not an OS CAS.
        validated = _validate(config)
        # A new private generation prevents ABA: editing A -> B -> A still
        # invalidates stale clients, even when the exported draft is identical.
        raw = json.dumps({**validated, "revision_id": uuid4().hex},
                         ensure_ascii=False, indent=2).encode("utf-8")
        _need(len(raw) <= _MAX_BYTES, "oversize")
        pending = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        try:
            with pending.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            current, _ = self._read()
            if current != revision:
                return None
            os.replace(pending, self.path)
            actual, _ = self._read()
            wanted = sha256(raw).hexdigest()
            if actual != wanted:
                raise OSError("save unconfirmed")
            return wanted
        finally:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass

    def edit(self, expected_revision, action, payload, *, current=lambda: frozenset()):
        with _LOCK:
            try:
                with _cooperative_file_lock(self.path):
                    revision, config = self._read()
                    self._sync_revision(revision)
                    if expected_revision != revision:
                        return {"status": "conflict", "reason": "configuration_changed"}
                    groups = config["groups"]
                    deleted = None
                    if action == "create":
                        _keys(payload, ("name",))
                        key = uuid4().hex
                        groups.append({"id": key, "name": _name(payload["name"]), "mode": "cpuset",
                                       "prio": "unchanged", "cores": [], "needs_review": True,
                                       "topology_snapshot_id": None})
                    else:
                        _need(action in ("rename", "delete", "save_scheme"))
                        _keys(payload, {"rename": ("id", "name"), "delete": ("id", "expected_session_revision"),
                                        "save_scheme": ("id", "mode", "prio", "cores", "topology_snapshot_id")}[action])
                        key = _id(payload["id"])
                        selected = next((group for group in groups if group["id"] == key), None)
                        _need(selected is not None, "unknown_group")
                        if action == "rename":
                            selected["name"] = _name(payload["name"])
                        elif action == "save_scheme":
                            selected.update(_scheme(payload))
                        else:
                            # Delete's confirmation includes current transient
                            # membership. A move or loss of exact identity can
                            # change that scope without changing the file.
                            self.refresh_members(current())
                            if payload["expected_session_revision"] != self._session_revision:
                                return {"status": "conflict", "reason": "configuration_or_members_changed"}
                            groups.remove(selected)
                            config["legacy_assignments"] = {
                                name: value for name, value in config["legacy_assignments"].items()
                                if value != key}
                            deleted = key
                    validated = _validate(config)
                    new_revision = self._write(revision, validated)
                    if new_revision is None:
                        return {"status": "conflict", "reason": "configuration_changed"}
                    self._revision = new_revision
                    if deleted is not None:
                        self._set_members({k: v for k, v in self._members.items() if v[0] != deleted})
                    return {**self._snapshot(new_revision, validated), "saved": True, "affected_id": key}
            except (OSError, ValueError, RuntimeError, RecursionError) as error:
                return self._failure(error)

    def import_config(self, expected_revision, data):
        """Import only a bounded persistent draft; no credentials or runtime members."""
        with _LOCK:
            try:
                validated = _validate(data)
                with _cooperative_file_lock(self.path):
                    revision, _ = self._read()
                    self._sync_revision(revision)
                    if expected_revision != revision:
                        return {"status": "conflict", "reason": "configuration_changed"}
                    new_revision = self._write(revision, validated)
                    if new_revision is None:
                        return {"status": "conflict", "reason": "configuration_changed"}
                    self._revision = new_revision
                    self._set_members({})
                    return {**self._snapshot(new_revision, validated), "saved": True}
            except (OSError, ValueError, RuntimeError, RecursionError) as error:
                return self._failure(error)

    def export_config(self):
        with _LOCK:
            try:
                _, config = self._read()
                return {"status": "ready", "config": deepcopy(config)}
            except (OSError, ValueError, RuntimeError, RecursionError) as error:
                return self._failure(error)

    def refresh_members(self, live):
        """Prune missing or no-longer-verifiable exact instances; never persist them."""
        with _LOCK:
            try:
                revision, _ = self._read()
                self._sync_revision(revision)
            except (OSError, ValueError, RuntimeError, RecursionError):
                self._sync_revision(None)
                self._set_members({})
            self._set_members({key: value for key, value in self._members.items() if value[1] in live})
            return self._session()

    def move(self, expected_revision, expected_session_revision, group_id, targets, resolve, current):
        with _LOCK:
            try:
                revision, config = self._read()
                self._sync_revision(revision)
                self.refresh_members(current())
                if (expected_revision != revision or expected_session_revision != self._session_revision):
                    return {"status": "conflict", "reason": "configuration_or_members_changed"}
                _need(group_id is None or (type(group_id) is str and
                      group_id in {group["id"] for group in config["groups"]}), "unknown_group")
                _need(type(targets) is list and 1 <= len(targets) <= _MAX_TARGETS, "invalid_targets")
                selected = {}
                for target in targets:
                    _keys(target, ("instance_key", "operation_token", "snapshot_version"))
                    key = target["instance_key"]
                    _need(type(key) is str and key not in selected, "invalid_targets")
                    evidence = resolve(target["operation_token"], target["snapshot_version"])
                    _need(evidence is not None and key == f"{evidence.pid}:{evidence.creation}",
                          "instance_changed")
                    selected[key] = evidence
                live = current()
                _need(all(evidence in live for evidence in selected.values()), "instance_changed")
                latest_revision, _ = self._read()
                if latest_revision != revision:
                    return {"status": "conflict", "reason": "configuration_changed"}
                members = dict(self._members)
                for key, evidence in selected.items():
                    if group_id is None:
                        members.pop(key, None)
                    else:
                        members[key] = (group_id, evidence)
                self._set_members(members)
                return {**self._snapshot(revision, config), "moved": True}
            except (OSError, ValueError, RuntimeError, RecursionError) as error:
                return self._failure(error)
