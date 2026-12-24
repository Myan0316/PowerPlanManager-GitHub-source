"""Only native pickers supply paths. The renderer sees names and counts."""
import ctypes
from ctypes import wintypes
from pathlib import Path

import webview

from core.rules import app_list


def _local_name(raw):
    path = Path(raw)
    if not path.is_absolute() or path.drive.startswith("\\") or path.suffix.lower() != ".exe":
        return None
    drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT
    if drive_type(path.anchor) not in (2, 3, 5, 6):
        return None
    return path.name


def pick(action, names):
    window = webview.windows[0]
    if action == "select":
        paths = window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                          file_types=("应用程序 (*.exe)",))
        if paths:
            return app_list.preview(names, [_local_name(raw) for raw in paths])
        return None
    if action not in ("import", "export"):
        raise ValueError("未知的应用名单操作。")
    exporting = action == "export"
    paths = window.create_file_dialog(
        webview.FileDialog.SAVE if exporting else webview.FileDialog.OPEN,
        file_types=("应用名单 (*.json)",),
        save_filename="PowerPlanManager.apps.json" if exporting else "")
    if not paths:
        return None
    path = Path(paths[0])
    if not exporting:
        return app_list.preview(names, app_list.load(path))
    if not path.suffix:
        path = path.with_suffix(".json")
    exists = path.exists()
    if exists and not window.create_confirmation_dialog("覆盖应用名单", str(path)):
        return None
    return app_list.export(names, path, overwrite=exists)


def select_local_diagnostic_path():
    """Use a native save picker; do not accept renderer paths or network drives."""
    paths = webview.windows[0].create_file_dialog(
        webview.FileDialog.SAVE, file_types=("诊断记录 (*.json)",),
        save_filename="PowerPlanManager.diagnostics.json")
    if not paths:
        return None
    try:
        selected = Path(paths[0])
        if not selected.is_absolute() or selected.drive.startswith("\\"):
            raise ValueError
        if not selected.suffix:
            selected = selected.with_suffix(".json")
        if selected.suffix.lower() != ".json" or selected.is_reserved() or ":" in selected.name:
            raise ValueError
        parent = selected.parent.resolve(strict=True)
        if parent.drive.startswith("\\"):
            raise ValueError
        drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        drive_type.argtypes = [wintypes.LPCWSTR]
        drive_type.restype = wintypes.UINT
        if drive_type(parent.anchor) not in (2, 3, 5, 6):
            raise ValueError
        return parent / selected.name
    except (OSError, RuntimeError, ValueError):
        raise ValueError("请选择本机磁盘上的 JSON 文件位置。") from None
