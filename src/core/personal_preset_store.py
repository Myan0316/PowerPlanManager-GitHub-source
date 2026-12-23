"""Bounded, append-only storage of local, inactive power-setting drafts."""

from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from unicodedata import category, normalize

from core.paths import data_directory
from core.preset_draft import parse_draft, preview_draft
from core.read_power_settings import CATALOG


MAX_PRESETS = 24
MAX_FILE_BYTES = 4096
MAX_DIRECTORY_ENTRIES = 96
FOLDER = "PersonalPresets"
ID = re.compile(r"[0-9a-f]{64}")


class PersonalPresetError(ValueError):
    pass


def preset_name(name):
    if (type(name) is not str or len(name) > 60 or
            any(category(c).startswith("C") for c in name)):
        raise PersonalPresetError("invalid_name")
    name = normalize("NFC", name.strip())
    if not name or len(name) > 60:
        raise PersonalPresetError("invalid_name")
    return name


def _key(name):
    return sha256(normalize("NFC", name.casefold()).encode("utf-8")).hexdigest()


def _draft(plan, supply, changes):
    return {"schema_version": 1, "plan_id": plan, "supply": supply, "changes": [
        {"group_id": key[0], "setting_id": key[1], "value": value, "unit": CATALOG[key][2]}
        for key, value in changes
    ]}


def review_personal_preset(payload, read_base):
    """Use independent current OS evidence; never accept a renderer preview as proof."""
    plan, side, original = parse_draft(payload)
    checked = preview_draft(payload, read_base)
    if checked["status"] != "preview_only":
        raise PersonalPresetError("preview_required")
    accepted = {item["input_index"] for item in checked["changes"]}
    canonical = _draft(plan, side, (item for index, item in enumerate(original.items()) if index in accepted))
    return canonical, checked


def _ordinary(info, kind):
    return kind(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate preset fields")
    return data


def _constant(_):
    raise ValueError("invalid preset number")


class PersonalPresetStore:
    """Use opaque names in the ordinary user's local app directory.

    The non-replace publish and cooperative lock are not defenses against
    an attacker concurrently moving directories under this same account.
    """

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else data_directory() / FOLDER

    def _folder(self, create=False):
        path = self.directory
        if (path.name != FOLDER or not path.is_absolute() or ".." in path.parts):
            raise PersonalPresetError("store_unavailable")
        if os.name == "nt":
            import ctypes
            if not re.fullmatch(r"[A-Za-z]:", path.drive):
                raise PersonalPresetError("store_unavailable")
            get_drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
            get_drive_type.argtypes = [ctypes.c_wchar_p]
            get_drive_type.restype = ctypes.c_uint
            if get_drive_type(path.anchor) != 3:  # DRIVE_FIXED
                raise PersonalPresetError("store_unavailable")
        # Refuse existing redirected ancestors and create at most the two
        # app-owned leaves. No paths from names, payload or renderer.
        for parent in (*reversed(path.parents), path):
            try:
                info = parent.lstat()
            except FileNotFoundError:
                if not create or parent not in (path, path.parent):
                    return False
                parent.mkdir(exist_ok=True)
                info = parent.lstat()
            if not _ordinary(info, stat.S_ISDIR):
                raise PersonalPresetError("store_unavailable")
        return True

    def _read(self, key):
        path = self.directory / (key + ".json")
        before = path.lstat()
        if not _ordinary(before, stat.S_ISREG) or not 0 < before.st_size <= MAX_FILE_BYTES:
            raise ValueError("invalid preset file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not _ordinary(opened, stat.S_ISREG) or not os.path.samestat(before, opened):
                raise ValueError("preset replaced during read")
            raw = stream.read(MAX_FILE_BYTES + 1)
        if not 0 < len(raw) <= MAX_FILE_BYTES:
            raise ValueError("invalid preset size")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
        if (type(data) is not dict or set(data) != {"version", "name", "draft"} or
                type(data["version"]) is not int or data["version"] != 1):
            raise ValueError("invalid preset envelope")
        name = preset_name(data["name"])
        if name != data["name"] or _key(name) != key:
            raise ValueError("invalid stored preset name")
        plan, side, changes = parse_draft(json.dumps(data["draft"], allow_nan=False))
        return {"id": key, "name": name, "draft": _draft(plan, side, changes.items())}

    def _keys(self):
        keys = []
        if self._folder():
            with os.scandir(self.directory) as children:
                for index, item in enumerate(children):
                    if index >= MAX_DIRECTORY_ENTRIES:
                        raise PersonalPresetError("store_unavailable")
                    if item.name.endswith(".json") and ID.fullmatch(item.name[:-5]):
                        keys.append(item.name[:-5])
                        if len(keys) > MAX_PRESETS:
                            raise PersonalPresetError("store_unavailable")
        return keys

    def list(self):
        result, unreadable = [], 0
        for key in self._keys():
            try:
                record = self._read(key)
            except (ValueError, OSError, RecursionError):
                unreadable += 1
                continue
            draft = record["draft"]
            result.append({"id": key, "name": record["name"], "plan_id": draft["plan_id"],
                           "supply": draft["supply"], "count": len(draft["changes"])})
        return {"status": "partial" if unreadable else "ready",
                "items": sorted(result, key=lambda row: (row["name"].casefold(), row["id"]))}

    def load(self, key):
        if type(key) is not str or not ID.fullmatch(key):
            raise PersonalPresetError("unavailable")
        if not self._folder():
            raise PersonalPresetError("unavailable")
        return self._read(key)

    @contextmanager
    def _writer(self):
        # Bound the count across cooperating application instances. Leave the
        # stable lock file in place; the OS drops its lock on process exit.
        if not self._folder(create=True):
            raise PersonalPresetError("store_unavailable")
        lock_path = self.directory / ".personal-presets.lock"
        try:
            before = lock_path.lstat()
        except FileNotFoundError:
            before = None
        if before is not None and not _ordinary(before, stat.S_ISREG):
            raise PersonalPresetError("store_unavailable")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(lock_path, flags, 0o600), "r+b") as lock:
            opened = os.fstat(lock.fileno())
            if (not _ordinary(opened, stat.S_ISREG) or
                    not os.path.samestat(opened, lock_path.lstat()) or
                    (before is not None and not os.path.samestat(before, opened))):
                raise PersonalPresetError("store_unavailable")
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PersonalPresetError("busy") from None
            yield

    def save(self, name, draft, *, publication=nullcontext):
        name = preset_name(name)
        plan, side, changes = parse_draft(json.dumps(draft, allow_nan=False))
        value = (json.dumps({"version": 1, "name": name,
                            "draft": _draft(plan, side, changes.items())},
                           ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(value) > MAX_FILE_BYTES:
            raise PersonalPresetError("store_unavailable")
        key = _key(name)
        with self._writer():
            keys = self._keys()
            if key in keys:
                raise PersonalPresetError("name_exists")
            if len(keys) >= MAX_PRESETS:
                raise PersonalPresetError("store_full")
            return self._publish(key, value, publication)

    def _publish(self, key, value, publication):
        path = self.directory / (key + ".json")
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".preset-", suffix=".tmp")
        identity = None
        try:
            with os.fdopen(fd, "wb") as stream:
                identity = os.fstat(stream.fileno())
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            if not os.path.samestat(identity, os.lstat(temporary)) or not self._folder():
                raise PersonalPresetError("store_unavailable")
            try:
                with publication():
                    # Publish complete bytes atomically and never replace a name.
                    if os.name == "nt":
                        os.rename(temporary, path)  # Windows rename fails if the target exists.
                        temporary = None
                    else:
                        os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                raise PersonalPresetError("name_exists") from None
        finally:
            if temporary is not None and identity is not None:
                try:
                    if os.path.samestat(identity, os.lstat(temporary)):
                        os.unlink(temporary)
                except OSError:
                    pass
        return {"status": "saved", "id": key}
