"""Native deletion of one known, inactive preset, without pathname deletion."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path

from core.personal_preset_store import FOLDER, ID, PersonalPresetError
from desktop import startup
from desktop.local_initial_affinity_token import _observe_ordinary
from desktop.rule_profile_win_localappdata import LocalAppDataStatus, locate_local_app_data
from desktop.rule_profile_win_token import _windows_apis

_APP = "PowerPlanManager"
_DIR = 0x10
_REPARSE = 0x400
_UNSUPPORTED = 0x1 | 0x4 | 0x40 | _REPARSE | 0x1000 | 0x40000 | 0x400000


def trusted_directory(listed_directory):
    """Require the existing store to agree with an ordinary user's native root."""
    if os.name != "nt":
        return None
    try:
        if _observe_ordinary(_windows_apis()) is None:
            return None
        known = locate_local_app_data()
        if known.status is not LocalAppDataStatus.CANDIDATE:
            return None
        directory = Path(known._candidate) / _APP / FOLDER
        if directory == listed_directory:
            return directory
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        pass
    return None


def _open(path, access, share, flags):
    handle = startup._kernel().CreateFileW(str(path), access, share, None, 3, flags, None)
    if not handle or handle == startup.INVALID_HANDLE_VALUE:
        if C.get_last_error() in (2, 3):
            raise PersonalPresetError("changed")
        raise PersonalPresetError("unavailable")
    return handle


def _exact(handle, path):
    if os.path.normcase(startup._final_path(handle, path)) != os.path.normcase(str(path)):
        raise PersonalPresetError("unavailable")
    return startup._handle_info(handle, path)


def _ntfs(handle):
    volume = startup._kernel().GetVolumeInformationByHandleW
    volume.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, C.c_void_p, C.c_void_p,
                       C.c_void_p, W.LPWSTR, W.DWORD]
    volume.restype = W.BOOL
    filesystem = C.create_unicode_buffer(32)
    return (volume(handle, None, 0, None, None, None, filesystem, len(filesystem))
            and filesystem.value.upper() == "NTFS")


@contextmanager
def open_locked(path):
    """Pin directories and one regular, single-link NTFS file; deny other opens.

    Must only receive a path formed by the preset store and scoped by the
    bridge to native current-user LocalAppData. This does not protect a session
    against malicious modification of its own process by the same user.
    """
    if (os.name != "nt" or not path.is_absolute() or ".." in path.parts or
            path.parent.name != FOLDER or path.parent.parent.name != _APP or
            path.suffix != ".json" or not ID.fullmatch(path.stem)):
        raise PersonalPresetError("unavailable")
    import msvcrt

    open_reparse, directory = 0x00200000, 0x02000000
    kernel = startup._kernel()
    ancestors = []
    handle = fd = None
    marked = False
    try:
        # No delete sharing, one component at a time, so a parent cannot
        # be moved between checking it and opening its child.
        for part in reversed(path.parents):
            if not part.name:  # drive root is not renameable
                continue
            ancestor = _open(part, 0x80, 3, open_reparse | directory)
            ancestors.append(ancestor)
            attributes = _exact(ancestor, part).dwFileAttributes
            if not attributes & _DIR or attributes & _REPARSE:
                raise PersonalPresetError("unavailable")
        if not ancestors or not _ntfs(ancestors[-1]):
            raise PersonalPresetError("unavailable")
        handle = _open(path, 0x80010000, 0, open_reparse)  # GENERIC_READ | DELETE, no sharing
        info = _exact(handle, path)
        if info.dwFileAttributes & (_DIR | _UNSUPPORTED) or info.nNumberOfLinks != 1:
            raise PersonalPresetError("changed")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        handle = None  # CRT now owns the one handle
        stream = os.fdopen(fd, "rb")
        fd = None

        def mark_deleted():
            nonlocal marked
            owned = msvcrt.get_osfhandle(stream.fileno())
            current = _exact(owned, path)
            if current.dwFileAttributes & (_DIR | _UNSUPPORTED) or current.nNumberOfLinks != 1:
                raise PersonalPresetError("changed")
            marked = True  # from here exceptions cannot establish an unchanged store
            disposition = C.c_ubyte(1)  # FILE_DISPOSITION_INFO contains one BOOLEAN.
            if not kernel.SetFileInformationByHandle(owned, 4, C.byref(disposition), C.sizeof(disposition)):
                raise PersonalPresetError("outcome_unknown")

        with stream:
            yield stream, mark_deleted
    except (OSError, RuntimeError, ValueError):
        if marked:
            raise PersonalPresetError("outcome_unknown") from None
        raise
    finally:
        try:
            if fd is not None:
                os.close(fd)
            if handle is not None:
                kernel.CloseHandle(handle)
        finally:
            for ancestor in reversed(ancestors):
                kernel.CloseHandle(ancestor)
