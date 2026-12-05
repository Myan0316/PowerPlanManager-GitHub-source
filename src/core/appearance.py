"""Appearance preference persistence with a tiny, validated JSON schema."""

import json
import os
import uuid
from pathlib import Path

from core.paths import appearance_file

MODES = ("System", "Light", "Dark")
ACCENTS = ("System", "Ocean", "Forest", "Iris", "Amber", "Rose", "Graphite")
DEFAULT = {"Mode": "System", "Accent": "System"}
MAX_BYTES = 4096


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
            return {"Mode": saved["Mode"], "Accent": saved["Accent"]}
    except (OSError, ValueError):
        # A damaged preference file must never prevent the application opening.
        pass
    return dict(DEFAULT)


def save_appearance(mode, accent, path=None):
    if mode not in MODES or accent not in ACCENTS:
        raise ValueError("外观选项无效。")
    target = Path(path) if path is not None else appearance_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    value = {"Mode": mode, "Accent": accent}
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(pending, target)
    finally:
        if pending.exists():
            try:
                pending.unlink()
            except OSError:
                pass
    return value
