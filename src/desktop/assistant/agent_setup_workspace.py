"""Identify two paths in one explicitly chosen, conventional source checkout.

This inspects only fixed, nonempty regular-file metadata. It does not attest
the checkout, read configuration, import code, run Python, check dependencies,
or connect to a client. No paths are accepted from the renderer.
"""

import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
from threading import Event

import webview

from agent_config_check import _absolute_windows_path
from core.power.personal_preset_store import PersonalPresetError
from desktop.app import startup
from desktop.power.personal_preset_delete_win import _ntfs, _open
from desktop.rules.rule_profile_win_localappdata import _supported_spelling


class WorkspaceError(ValueError):
    pass


_DIRECTORY = 0x10
_UNSUPPORTED = 0x40 | 0x400 | 0x1000 | 0x40000 | 0x400000  # device, reparse, offline, recall
_NO_RECALL_OR_REPARSE = 0x00100000 | 0x00200000
_CLEANUP_UNCONFIRMED = Event()


def choose_directory(window):
    if _CLEANUP_UNCONFIRMED.is_set():
        raise WorkspaceError("cleanup_unconfirmed")
    if os.name != "nt":
        raise WorkspaceError("unavailable")
    selected = window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
    if selected is None or (type(selected) in (list, tuple) and not selected):
        return None
    if (type(selected) not in (tuple, list) or len(selected) != 1 or type(selected[0]) is not str
            or len(selected[0]) > 490 or not _supported_spelling(selected[0])):
        raise WorkspaceError("unsupported_path")
    root = Path(selected[0])
    if not _absolute_windows_path(str(root / ".venv" / "Scripts" / "python.exe"), "python.exe"):
        raise WorkspaceError("unsupported_path")
    return root


def _closed(close, handle):
    try:
        return close(handle) == 1
    except Exception:
        return False


def _name_attributes(kernel, path):
    """Check an exact named child before opening it. Never scan siblings."""
    find = kernel.FindFirstFileW
    find.argtypes, find.restype = [W.LPCWSTR, C.POINTER(W.WIN32_FIND_DATAW)], W.HANDLE
    close = kernel.FindClose
    close.argtypes, close.restype = [W.HANDLE], W.BOOL
    data = W.WIN32_FIND_DATAW()
    handle = find(str(path), C.byref(data))
    if not handle or handle == startup.INVALID_HANDLE_VALUE:
        if C.get_last_error() in (2, 3):
            raise WorkspaceError("layout_not_found")
        raise WorkspaceError("unsupported_path")
    try:
        if os.path.normcase(data.cFileName) != os.path.normcase(path.name):
            raise WorkspaceError("unsupported_path")
        return data.dwFileAttributes
    finally:
        if not _closed(close, handle):
            _CLEANUP_UNCONFIRMED.set()
            raise WorkspaceError("cleanup_unconfirmed") from None


def _fixed_files(root):
    if _CLEANUP_UNCONFIRMED.is_set():
        raise WorkspaceError("cleanup_unconfirmed")
    if os.name != "nt" or not root.name or not _supported_spelling(str(root)):
        raise WorkspaceError("unsupported_path")
    source = root / "src"
    environment = root / ".venv"
    scripts = environment / "Scripts"
    command, entry = scripts / "python.exe", source / "query_mcp.py"
    kernel = startup._kernel()
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes, drive_type.restype = [W.LPCWSTR], W.UINT
    if drive_type(root.anchor) != 3:  # DRIVE_FIXED
        raise WorkspaceError("unsupported_path")
    handles = []

    def metadata(path, *, directory=False):
        # RECALL_ON_OPEN can be advertised only in directory lookup results.
        # Query this one name in its already verified parent, not the contents
        # of the candidate or an open across a potentially virtual directory.
        named = _name_attributes(kernel, path)
        if named & _UNSUPPORTED or bool(named & _DIRECTORY) != directory:
            raise WorkspaceError("unsupported_path")
        flags = _NO_RECALL_OR_REPARSE | (0x02000000 if directory else 0)
        handle = _open(path, 0x80, 3, flags)  # FILE_READ_ATTRIBUTES; only read/write sharing
        if handle in handles:
            # Never issue a second close for one numeric handle.
            raise WorkspaceError("unavailable")
        handles.append(handle)
        info = startup._handle_info(handle, path)
        if (info.dwFileAttributes & _UNSUPPORTED or bool(info.dwFileAttributes & _DIRECTORY) != directory
                or (not directory and (info.nNumberOfLinks != 1 or
                                       not (info.nFileSizeHigh or info.nFileSizeLow)))):
            raise WorkspaceError("unsupported_path")
        # Check attributes first. In particular never resolve an unsupported
        # placeholder's name or descend through it to another path.
        if os.path.normcase(startup._final_path(handle, path)) != os.path.normcase(str(path)):
            raise WorkspaceError("unsupported_path")
        return handle

    try:
        # Pin each named ancestor just once, before acquiring any child. The
        # drive root has no name and cannot be renamed.
        for parent in reversed(root.parents):
            if parent.name:
                metadata(parent, directory=True)
        if not _ntfs(metadata(root, directory=True)):
            raise WorkspaceError("unsupported_path")
        for folder in (source, environment, scripts, source / "core", source / "desktop"):
            metadata(folder, directory=True)
        for file in (root / "requirements-agent.txt", source / "query_cli.py", entry,
                     environment / "pyvenv.cfg", command):
            metadata(file)
    except FileNotFoundError:
        raise WorkspaceError("layout_not_found") from None
    except PersonalPresetError as error:
        raise WorkspaceError("layout_not_found" if str(error) == "changed" else "unsupported_path") from None
    finally:
        unknown = False
        for handle in reversed(handles):
            if not _closed(kernel.CloseHandle, handle):
                unknown = True
        if unknown:
            _CLEANUP_UNCONFIRMED.set()
            raise WorkspaceError("cleanup_unconfirmed") from None
    return command, entry


def check_workspace(root):
    command, entry = map(str, _fixed_files(root))
    if not (_absolute_windows_path(command, "python.exe") and _absolute_windows_path(entry, "query_mcp.py")):
        raise WorkspaceError("unsupported_path")
    return {"status": "paths_found", "connection": "not_checked", "command": command, "script": entry}
