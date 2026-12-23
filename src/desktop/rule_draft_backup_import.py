"""Read one explicitly picked backup; never open referenced paths or write data."""
import os
from pathlib import Path
import stat

from core.rule_activation_review import _inventory
from core.rule_book import DraftRuleStore
from core.rule_draft_backup import InvalidBackup, MAX_BYTES, parse_backup, preview_migration
from desktop.rule_draft_backup import _local_disk


def _reparse(entry):
    return bool(getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _selected_file(paths):
    if type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str:
        raise ValueError("expected one native selection")
    path = Path(paths[0])
    if (not path.is_absolute() or path.drive.startswith("\\") or path.suffix.lower() != ".json"
            or path.is_reserved() or ":" in path.name or path.name.endswith((" ", "."))):
        raise ValueError("expected a local JSON file")
    parent = path.parent.resolve(strict=True)
    if parent.drive.startswith("\\") or not _local_disk(parent):
        raise ValueError("expected a local disk")
    return parent / path.name


def _file_sample(entry):
    if (not stat.S_ISREG(entry.st_mode) or _reparse(entry) or entry.st_nlink != 1
            or not 0 < entry.st_size <= MAX_BYTES):
        raise ValueError("backup is not a bounded ordinary file")
    return (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)


def _read_selected(path):
    parent = path.parent.stat(follow_symlinks=False)
    if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
        raise ValueError("cannot verify backup parent")
    before = _file_sample(path.lstat())
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _file_sample(os.fstat(stream.fileno())) != before:
            raise ValueError("backup changed while opening")
        raw = stream.read(MAX_BYTES + 1)
        after = _file_sample(os.fstat(stream.fileno()))
    current_parent = path.parent.stat(follow_symlinks=False)
    if (len(raw) != before[2] or after != before or _file_sample(path.lstat()) != before
            or _reparse(current_parent) or not os.path.samestat(parent, current_parent)):
        raise ValueError("backup changed while reading")
    return raw, before, (parent.st_dev, parent.st_ino)


def preview_local_import(*, native_pick, visible_epoch, draft_source, read_inventory, inventory_allowed):
    def blocked(reason):
        return {"status": "blocked", "reason": reason, "read_only": True, "persisted": False,
                "activation_available": False}

    epoch = visible_epoch()
    if epoch is None:
        return blocked("visible_local_window_required")
    try:
        paths = native_pick()
    except (OSError, RuntimeError, AttributeError, ValueError, IndexError):
        return blocked("native_dialog_unavailable")
    if not paths:
        return {**blocked("selection_cancelled"), "status": "cancelled"}
    if visible_epoch() != epoch:
        return blocked("visible_local_window_required")
    try:
        path = _selected_file(paths)
        evidence = _read_selected(path)
        backup = parse_backup(evidence[0])
    except InvalidBackup as error:
        return blocked(error.args[0])
    except (OSError, RuntimeError, AttributeError, ValueError):
        return blocked("backup_file_unverified")
    local = None
    store = None
    try:
        store = DraftRuleStore(draft_source())
        local_bytes, local = store.read()
    except (OSError, RuntimeError, ValueError):
        store, local = None, None
    plan_ids = None
    if inventory_allowed() is True:
        try:
            first, last = _inventory(read_inventory()), _inventory(read_inventory())
            if first == last and last[0] is not None and inventory_allowed() is True:
                plan_ids = frozenset(last[0])
        except (OSError, RuntimeError, ValueError):
            pass
    if store is not None:
        try:
            if draft_source() != store.path or store.read()[0] != local_bytes:
                local = None
        except (OSError, RuntimeError, ValueError):
            local = None
    try:
        if _read_selected(path) != evidence:
            return blocked("backup_changed")
    except (OSError, RuntimeError, ValueError):
        return blocked("backup_changed")
    if visible_epoch() != epoch:
        return blocked("visible_local_window_required")
    if inventory_allowed() is not True:
        plan_ids = None
    return preview_migration(backup, local, plan_ids)
