"""Read-only comparison of one explicitly selected local Codex TOML file."""

import os
from pathlib import Path

import webview

from agent_config_check import MAX_CONFIG_BYTES, inspect_config
from core.power.personal_preset_store import PersonalPresetError
from desktop.power.personal_preset_file_win import _open_checked_local_source
from desktop.rules.rule_profile_win_localappdata import _supported_spelling


def choose_config(window):
    if os.name != "nt":
        raise PersonalPresetError("unavailable")
    paths = window.create_file_dialog(
        webview.FileDialog.OPEN, allow_multiple=False, file_types=("TOML (*.toml)",))
    if paths is None or (type(paths) in (list, tuple) and not paths):
        return None
    if (type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str
            or len(paths[0]) > 490 or not _supported_spelling(paths[0])):
        raise PersonalPresetError("invalid_selection")
    path = Path(paths[0])
    if path.name.lower() != "config.toml" or not path.parent.name:
        raise PersonalPresetError("invalid_selection")
    return path


def check_selected_config(path, *, command, script):
    # Never surface contents, existing command strings, exceptions or the file
    # path. Publish only after the pinned reader rechecks bytes and closes.
    with _open_checked_local_source(path, maximum=MAX_CONFIG_BYTES, minimum=0) as evidence:
        status = inspect_config(evidence.data, kind="codex", command=command, script=script)["status"]
    return status
