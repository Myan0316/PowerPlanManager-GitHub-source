"""Bounded native picker I/O for one inactive personal draft file."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, field
import os
from pathlib import Path
from threading import Event
from uuid import uuid4

import webview

from core.power.personal_draft_file import MAX_BYTES, SUFFIX
from core.power.personal_preset_store import FOLDER, ID, PersonalPresetError
from core.rules.rule_candidate_store import _win32_rename_record
from desktop.app import startup
from desktop.power.personal_preset_delete_win import _DIR, _UNSUPPORTED, _exact, _open, pin_local_ntfs_directory
from desktop.rules.rule_profile_win_localappdata import _supported_spelling

_DEFAULT_NAME = "PowerPlanManager" + SUFFIX
_FILTER = ("个人草案 (*" + SUFFIX + ")",)
_SOURCE_CLEANUP_UNKNOWN = Event()


def _verified_path(raw, *, suffix_optional=False):
    return _verified_preset_path(raw, SUFFIX, suffix_optional=suffix_optional)


def _verified_preset_path(raw, suffix, *, suffix_optional=False):
    if (os.name != "nt" or type(raw) is not str or len(raw) > 32760 or
            not _supported_spelling(raw)):
        raise PersonalPresetError("invalid_selection")
    path = Path(raw)
    if suffix_optional and not path.suffix:
        path = path.with_name(path.name + suffix)
    if not path.name.lower().endswith(suffix) or not path.parent.name:
        raise PersonalPresetError("invalid_selection")
    return path


def choose(window, *, exporting):
    return _choose_local_preset_file(window, exporting=exporting, filters=_FILTER,
                                     default=_DEFAULT_NAME, verify=_verified_path)


def _choose_local_preset_file(window, *, exporting, filters, default, verify):
    paths = window.create_file_dialog(
        webview.FileDialog.SAVE if exporting else webview.FileDialog.OPEN,
        allow_multiple=False, file_types=filters, save_filename=default if exporting else "")
    if not paths:
        return None
    if type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str:
        raise PersonalPresetError("invalid_selection")
    return verify(paths[0], suffix_optional=exporting)


@contextmanager
def _owned_stream(handle, mode, flags, *, buffering=-1, check_close=False):
    fd = None

    def close_checked(closer):
        try:
            outcome = closer()
        except OSError:
            if not check_close:
                raise
            raise PersonalPresetError("cleanup_unknown") from None
        if check_close and outcome is not None and not outcome:
            raise PersonalPresetError("cleanup_unknown")

    try:
        import msvcrt

        fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY | os.O_NOINHERIT)
        handle = None
        stream = os.fdopen(fd, mode, buffering=buffering)
        fd = None
        try:
            yield stream
        finally:
            close_checked(stream.close)
    finally:
        if fd is not None:
            close_checked(lambda: os.close(fd))
        if handle is not None:
            close_checked(lambda: startup._kernel().CloseHandle(handle))


def _file_info(handle, path):
    info = _exact(handle, path)
    if info.dwFileAttributes & (_DIR | (_UNSUPPORTED & ~0x1)) or info.nNumberOfLinks != 1:
        raise PersonalPresetError("invalid_selection")
    return info


@dataclass(frozen=True)
class DraftFileEvidence:
    stamp: tuple
    data: bytes = field(repr=False)


def _stamp(info):
    def stamp(value):
        return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)

    volume = int(info.dwVolumeSerialNumber)
    identifier = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
    created, modified = stamp(info.ftCreationTime), stamp(info.ftLastWriteTime)
    size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
    if not identifier or not created or not modified:
        raise PersonalPresetError("invalid_file")
    return volume, identifier, created, modified, size, int(info.dwFileAttributes)


def _ordinary_named_item(kernel, path, *, directory):
    # RECALL_ON_OPEN may appear in enumeration metadata but not in the
    # opened handle. Probe only the exact child name, before opening it.
    find, close = kernel.FindFirstFileW, kernel.FindClose
    find.argtypes, find.restype = [W.LPCWSTR, C.POINTER(W.WIN32_FIND_DATAW)], W.HANDLE
    close.argtypes, close.restype = [W.HANDLE], W.BOOL
    data = W.WIN32_FIND_DATAW()
    handle = find(str(path), C.byref(data))
    if not handle or handle == startup.INVALID_HANDLE_VALUE:
        if C.get_last_error() in (2, 3):
            raise PersonalPresetError("changed")
        raise PersonalPresetError("unavailable")
    try:
        if (os.path.normcase(data.cFileName) != os.path.normcase(path.name)
                or bool(data.dwFileAttributes & _DIR) != directory or data.dwFileAttributes & (_UNSUPPORTED & ~0x1)):
            raise PersonalPresetError("invalid_selection")
    finally:
        try:
            closed = bool(close(handle))
        except (OSError, RuntimeError, ValueError):
            closed = False
        if not closed:
            raise PersonalPresetError("cleanup_unknown") from None


def _directory_item(kernel, path):
    _ordinary_named_item(kernel, path, directory=True)


def _read_source_info(handle, path):
    # No name resolution until recall/reparse attributes are ruled out.
    attributes = startup._handle_info(handle, path).dwFileAttributes
    if attributes & (_DIR | (_UNSUPPORTED & ~0x1)):
        raise PersonalPresetError("invalid_selection")
    return _file_info(handle, path)


@contextmanager
def open_checked_source(path):
    """Read one bounded picker file and hold its identity against write/delete."""
    if _SOURCE_CLEANUP_UNKNOWN.is_set():
        raise PersonalPresetError("cleanup_unknown")
    path = _verified_path(os.fspath(path))
    try:
        with _open_checked_local_source(path, maximum=MAX_BYTES) as evidence:
            yield evidence
    except PersonalPresetError as error:
        if str(error) == "file_too_large":
            raise PersonalPresetError("invalid_file") from None
        raise


@contextmanager
def _open_checked_local_source(path, *, maximum, minimum=1):
    """Shared native read for callers that already validated a picker path."""
    if _SOURCE_CLEANUP_UNKNOWN.is_set():
        raise PersonalPresetError("cleanup_unknown")
    try:
        with pin_local_ntfs_directory(path.parent, before_directory=_directory_item):
            _ordinary_named_item(startup._kernel(), path, directory=False)
            # GENERIC_READ + FILE_SHARE_READ; do not follow or recall a reparse.
            handle = _open(path, 0x80000000, 1, 0x00300000)
            with _owned_stream(handle, "rb", os.O_RDONLY, buffering=0, check_close=True) as stream:
                first = _stamp(_read_source_info(handle, path))
                size = first[4]
                if size > maximum:
                    raise PersonalPresetError("file_too_large")
                if size < minimum:
                    raise PersonalPresetError("invalid_file")
                data = stream.read(maximum + 1)
                if len(data) != size or _stamp(_read_source_info(handle, path)) != first:
                    raise PersonalPresetError("invalid_file")
                yield DraftFileEvidence(first, data)
                stream.seek(0)
                if stream.read(maximum + 1) != data or _stamp(_read_source_info(handle, path)) != first:
                    raise PersonalPresetError("changed")
    except PersonalPresetError as error:
        if str(error) == "cleanup_unknown":
            _SOURCE_CLEANUP_UNKNOWN.set()
        raise


def read(path):
    """Compatibility byte-only read from the same native selection."""
    with open_checked_source(path) as evidence:
        return evidence.data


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
    return _write_new_local_file(path, data, publication, maximum=MAX_BYTES, verify=_verified_path)


def _write_new_local_file(path, data, publication, *, maximum, verify):
    """Commit one new file using same-handle non-replacing rename; never retry."""
    if type(data) is not bytes or not 0 < len(data) <= maximum:
        raise PersonalPresetError("invalid_file")
    path = verify(os.fspath(path))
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
