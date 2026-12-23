"""Bounded native picker I/O for one inactive personal draft file."""

from contextlib import contextmanager
import ctypes as C
import os
from pathlib import Path
from uuid import uuid4

import webview

from core.personal_draft_file import MAX_BYTES, SUFFIX
from core.personal_preset_store import FOLDER, ID, PersonalPresetError
from core.rule_candidate_store import _win32_rename_record
from desktop import startup
from desktop.personal_preset_delete_win import _DIR, _UNSUPPORTED, _exact, _open, pin_local_ntfs_directory
from desktop.rule_profile_win_localappdata import _supported_spelling

_DEFAULT_NAME = "PowerPlanManager" + SUFFIX
_FILTER = ("个人草案 (*" + SUFFIX + ")",)


def _verified_path(raw, *, suffix_optional=False):
    if (os.name != "nt" or type(raw) is not str or len(raw) > 32760 or
            not _supported_spelling(raw)):
        raise PersonalPresetError("invalid_selection")
    path = Path(raw)
    if suffix_optional and not path.suffix:
        path = path.with_name(path.name + SUFFIX)
    if not path.name.lower().endswith(SUFFIX) or not path.parent.name:
        raise PersonalPresetError("invalid_selection")
    return path


def choose(window, *, exporting):
    paths = window.create_file_dialog(
        webview.FileDialog.SAVE if exporting else webview.FileDialog.OPEN,
        allow_multiple=False, file_types=_FILTER, save_filename=_DEFAULT_NAME if exporting else "")
    if not paths:
        return None
    if type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str:
        raise PersonalPresetError("invalid_selection")
    return _verified_path(paths[0], suffix_optional=exporting)


@contextmanager
def _owned_stream(handle, mode, flags):
    fd = None
    try:
        import msvcrt

        fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY | os.O_NOINHERIT)
        handle = None
        stream = os.fdopen(fd, mode)
        fd = None
        with stream:
            yield stream
    finally:
        if fd is not None:
            os.close(fd)
        if handle is not None:
            startup._kernel().CloseHandle(handle)


def _file_info(handle, path):
    info = _exact(handle, path)
    if info.dwFileAttributes & (_DIR | (_UNSUPPORTED & ~0x1)) or info.nNumberOfLinks != 1:
        raise PersonalPresetError("invalid_selection")
    return info


def read(path):
    """Read a single small regular file supplied by the native picker."""
    path = _verified_path(os.fspath(path))
    with pin_local_ntfs_directory(path.parent):
        handle = _open(path, 0x80000000, 1, 0x00200000)  # GENERIC_READ; no write/delete sharing
        with _owned_stream(handle, "rb", os.O_RDONLY) as stream:
            info = _file_info(handle, path)
            size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
            if not 0 < size <= MAX_BYTES:
                raise PersonalPresetError("invalid_file")
            data = stream.read(MAX_BYTES + 1)
            current = _file_info(handle, path)
            if (len(data) != size or current.nFileSizeHigh != info.nFileSizeHigh or
                    current.nFileSizeLow != info.nFileSizeLow or
                    current.ftLastWriteTime.dwHighDateTime != info.ftLastWriteTime.dwHighDateTime or
                    current.ftLastWriteTime.dwLowDateTime != info.ftLastWriteTime.dwLowDateTime):
                raise PersonalPresetError("invalid_file")
            return data


@contextmanager
def open_saved_source(path):
    """Hold the checked store record against writes/deletes, not across a picker."""
    if (path.parent.name != FOLDER or path.parent.parent.name != "PowerPlanManager" or
            path.suffix != ".json" or not ID.fullmatch(path.stem)):
        raise PersonalPresetError("changed")
    with pin_local_ntfs_directory(path.parent):
        handle = _open(path, 0x80000000, 1, 0x00200000)  # GENERIC_READ + FILE_SHARE_READ only
        with _owned_stream(handle, "rb", os.O_RDONLY) as stream:
            try:
                _file_info(handle, path)
            except (OSError, ValueError):
                raise PersonalPresetError("changed") from None
            yield stream


def _cleanup_stage(kernel, handle, stage):
    try:
        _file_info(handle, stage)
        delete = C.c_ubyte(1)
        return bool(kernel.SetFileInformationByHandle(handle, 4, C.byref(delete), C.sizeof(delete)))
    except (OSError, RuntimeError, ValueError):
        # Do not delete via pathname or guess that a rename never happened.
        return False


def _stage_absent(stage):
    try:
        stage.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def write(path, data, publication):
    """Commit one new file using same-handle non-replacing rename; never retry."""
    if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
        raise PersonalPresetError("invalid_file")
    path = _verified_path(os.fspath(path))
    attempted = False
    try:
        with pin_local_ntfs_directory(path.parent):
            # Reject existing paths before staging; still use a non-replacing
            # rename so a new file created during the dialog wins the race.
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                return {"status": "exists"}
            kernel = startup._kernel()
            stage = path.with_name(".ppm-draft-" + uuid4().hex + ".tmp")
            # GENERIC_READ | GENERIC_WRITE | DELETE, no sharing, CREATE_NEW.
            handle = kernel.CreateFileW(str(stage), 0xC0010000, 0, None, 1, 0x00200080, None)
            if not handle or handle == startup.INVALID_HANDLE_VALUE:
                raise PersonalPresetError("unavailable")
            success = cleanup_marked = False
            try:
                with _owned_stream(handle, "w+b", os.O_RDWR) as stream:
                    try:
                        _file_info(handle, stage)
                        if stream.write(data) != len(data):
                            raise PersonalPresetError("unavailable")
                        stream.flush()
                        os.fsync(stream.fileno())
                        identity = os.fstat(stream.fileno())
                        if identity.st_size != len(data):
                            raise PersonalPresetError("unavailable")
                        rename = _win32_rename_record(chr(92) * 2 + "?" + chr(92) + str(path))
                        with publication():
                            attempted = True
                            success = bool(kernel.SetFileInformationByHandle(handle, 3, rename, len(rename)))
                            # Snapshot last-error before release of any guarded source handles.
                            exists = not success and C.get_last_error() in (80, 183)
                        if exists:
                            return {"status": "exists"}
                        if not success:
                            raise PersonalPresetError("outcome_unknown")
                        _file_info(handle, path)
                    finally:
                        if not success:
                            cleanup_marked = _cleanup_stage(kernel, handle, stage)
            finally:
                # Check after the stage handle closes, while its ancestors are
                # still pinned. A marking failure or surviving entry is not
                # ordinary "not exported", and must not trigger another write.
                if not success and (not cleanup_marked or not _stage_absent(stage)):
                    raise PersonalPresetError("cleanup_unknown") from None
            if not os.path.samestat(identity, path.lstat()):
                raise PersonalPresetError("outcome_unknown")
            return {"status": "exported"}
    except (OSError, RuntimeError, ValueError, RecursionError, AttributeError, TypeError) as error:
        if isinstance(error, PersonalPresetError) and str(error) == "cleanup_unknown":
            raise
        if attempted:
            raise PersonalPresetError("outcome_unknown") from None
        raise
