"""Appearance preference persistence with a tiny, validated JSON schema."""

import json
import os
import shutil
import uuid
from pathlib import Path

from core.paths import appearance_file

MODES = ("System", "Light", "Dark")
ACCENTS = ("System", "Ocean", "Forest", "Iris", "Amber", "Rose", "Graphite")
DEFAULT = {"Mode": "System", "Accent": "System"}
WINDOW_SIZES = {"Compact": (800, 560), "Standard": (940, 620), "Large": (1200, 800)}
WORKSPACES = ("normal", "pro")
MAX_BYTES = 4096


def _position(value):
    return (isinstance(value, list) and len(value) == 2
            and all(type(n) is int and abs(n) < 1_000_000 for n in value))


def read_appearance(path=None):
    target = Path(path) if path is not None else appearance_file()
    try:
        if not target.is_file() or target.stat().st_size > MAX_BYTES:
            return dict(DEFAULT)
        saved = json.loads(target.read_text(encoding="utf-8"))
        if (
            isinstance(saved, dict)
            and saved.get("Mode") in MODES
            and saved.get("Accent") in ACCENTS
        ):
            value = {"Mode": saved["Mode"], "Accent": saved["Accent"]}
            size = saved.get("WindowSize")
            if isinstance(size, str) and size in WINDOW_SIZES:
                value["WindowSize"] = size
            if saved.get("Workspace") in WORKSPACES:
                value["Workspace"] = saved["Workspace"]
            if _position(saved.get("Position")):
                value["Position"] = saved["Position"]
            return value
    except (OSError, ValueError):
        # A damaged preference file must never prevent the application opening.
        pass
    return dict(DEFAULT)


def save_appearance(mode, accent, path=None, *, size=None, workspace=None, position=None):
    if mode not in MODES or accent not in ACCENTS:
        raise ValueError("外观选项无效。")
    target = Path(path) if path is not None else appearance_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    backup_pending = pending.with_suffix(".bak.tmp")
    value = read_appearance(target)
    value.update(Mode=mode, Accent=accent)
    if workspace is not None:
        if workspace not in WORKSPACES:
            raise ValueError("界面模式无效。")
        value["Workspace"] = workspace
    if position is not None:
        if not _position(position):
            raise ValueError("窗口位置无效。")
        value["Position"] = position
    if size is not None:
        if not isinstance(size, str) or size not in WINDOW_SIZES:
            raise ValueError("窗口尺寸无效。")
        value["WindowSize"] = size
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        if target.exists():
            # Complete the previous-version backup before replacing preferences.
            # A failed backup leaves the currently saved preference untouched.
            shutil.copyfile(target, backup_pending)
            os.replace(backup_pending, target.with_name(target.name + ".bak"))
        os.replace(pending, target)
    finally:
        for temporary in (pending, backup_pending):
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return value
