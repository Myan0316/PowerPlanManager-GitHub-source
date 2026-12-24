"""Appearance preference persistence with a tiny, validated JSON schema."""

import json
import os
import shutil
import uuid
from pathlib import Path

from core.common.paths import appearance_file

MODES = ("System", "Light", "Dark")
ACCENTS = ("System", "Ocean", "Forest", "Iris", "Amber", "Rose", "Graphite")
DEFAULT = {"Mode": "System", "Accent": "System"}
WORKSPACES = ("normal", "pro")
MAX_BYTES = 4096


def system_accent():
    """Read the Windows accent without constructing a desktop writer."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            color, _ = winreg.QueryValueEx(key, "AccentColor")
            return f"#{color & 255:02x}{color >> 8 & 255:02x}{color >> 16 & 255:02x}"
    except OSError:
        return "#2563eb"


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
            if saved.get("Workspace") in WORKSPACES:
                value["Workspace"] = saved["Workspace"]
            return value
    except (OSError, ValueError):
        # A damaged preference file must never prevent the application opening.
        pass
    return dict(DEFAULT)


def save_appearance(mode, accent, path=None, *, workspace=None):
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
