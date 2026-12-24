"""Create or archive one inactive candidate; never activate or replace it."""
from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from core.common.app_settings import MAX_BYTES
from core.rules.rule_book import RuleBook, _writer_lock, parse_book, to_object

FILENAME = "staged-auto-rules.json"
_VERSION = 2
_STATE = "staged_disabled"
_LEGACY_FIELDS = {"version", "state", "book"}
_FIELDS = _LEGACY_FIELDS | {"instance"}


def _canonical_candidate(book):
    if type(book) is not RuleBook:
        raise ValueError("待保存规则草稿无法核对。")
    try:
        parsed = parse_book(to_object(book))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("待保存规则草稿无法核对。") from error
    if not parsed.rules or any(rule.enabled for rule in parsed.rules):
        raise ValueError("只能暂存非空且全部停用的规则草稿。")
    return parsed


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("待用规则含重复字段。")
    return value


def _ordinary_file(info):
    return (stat.S_ISREG(info.st_mode) and
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _decode(value):
    data = json.loads(value.decode("utf-8"), object_pairs_hook=_unique)
    if type(data) is not dict or type(data.get("version")) is not int or data.get("state") != _STATE:
        raise ValueError("待用规则状态或版本不受支持。")
    if data["version"] == 1 and set(data) == _LEGACY_FIELDS:
        return _canonical_candidate(parse_book(data["book"]))
    if (data["version"] != _VERSION or set(data) != _FIELDS or type(data["instance"]) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", data["instance"])):
        raise ValueError("待用规则状态或版本不受支持。")
    return _canonical_candidate(parse_book(data["book"]))


def _candidate_writer_lock(path):
    """Acquire across candidate mutations (including any future promotion)."""
    return _writer_lock(path.with_name(f".{path.name}.lock"))


def _win32_rename_record(target):
    """Pack Win32 FILE_RENAME_INFO for an absolute, non-replacing rename."""
    import ctypes

    class RenameInfo(ctypes.Structure):
        _fields_ = [("flags", ctypes.c_uint32), ("root", ctypes.c_void_p),
                    ("length", ctypes.c_uint32), ("name", ctypes.c_uint16)]

    filename = target.encode("utf-16-le")
    record = ctypes.create_string_buffer(max(ctypes.sizeof(RenameInfo),
                                            RenameInfo.name.offset + len(filename) + 2))
    info = RenameInfo.from_buffer(record)
    # ReplaceIfExists is FALSE (the first union is zero); RootDirectory must
    # remain NULL for this Win32 absolute-path form. Length excludes the NUL.
    info.length = len(filename)
    ctypes.memmove(ctypes.addressof(record) + RenameInfo.name.offset, filename, len(filename))
    return record


def _windows_archive(source, destination, expected):
    """Validate and rename the same locked NTFS file object, without replacement.

    Win32 CreateFileW sharing prevents any other open writer or deleter until
    this handle closes. Win32 FILE_RENAME_INFO uses an absolute target and
    ReplaceIfExists false; the parent and its named ancestors stay pinned
    against rename until this operation ends. Never use pathname unlink.
    """
    if os.name != "nt":
        raise ValueError("当前平台无法保证安全归档，待用文件未移动。")
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle_type, uint, pointer = w.HANDLE, w.DWORD, ctypes.c_void_p

    def proc(name, result, *args):
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
        return function

    open_file = proc("CreateFileW", handle_type, w.LPCWSTR, uint, uint, pointer, uint, uint, handle_type)
    close = proc("CloseHandle", w.BOOL, handle_type)
    attributes = proc("GetFileInformationByHandleEx", w.BOOL, handle_type, ctypes.c_int, pointer, uint)
    size_of = proc("GetFileSizeEx", w.BOOL, handle_type, ctypes.POINTER(ctypes.c_int64))
    read = proc("ReadFile", w.BOOL, handle_type, pointer, uint, ctypes.POINTER(uint), pointer)
    rename = proc("SetFileInformationByHandle", w.BOOL, handle_type, ctypes.c_int, pointer, uint)
    volume = proc("GetVolumeInformationByHandleW", w.BOOL, handle_type, w.LPWSTR, uint, pointer,
                  pointer, pointer, w.LPWSTR, uint)
    final_path = proc("GetFinalPathNameByHandleW", uint, handle_type, w.LPWSTR, uint, uint)
    drive_type = proc("GetDriveTypeW", uint, w.LPCWSTR)
    invalid = pointer(-1).value
    source_handle = None
    ancestors = []
    # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, read/write sharing (no delete), OPEN_EXISTING,
    # BACKUP_SEMANTICS | OPEN_REPARSE_POINT. Holding it blocks directory rename.
    directory = open_file(str(source.parent), 0x81, 3, None, 3, 0x02200000, None)
    if directory in (None, invalid):
        raise ctypes.WinError(ctypes.get_last_error())

    def check_type(handle, is_directory):
        tag = (uint * 2)()
        if not attributes(handle, 9, tag, ctypes.sizeof(tag)):  # FileAttributeTagInfo
            raise ctypes.WinError(ctypes.get_last_error())
        if tag[0] & 0x400 or bool(tag[0] & 0x10) != is_directory:
            raise ValueError("无法核对待用文件所在目录或文件类型，未移动。")

    def resolved(handle):
        value = ctypes.create_unicode_buffer(32768)
        size = final_path(handle, value, len(value), 0)
        if not 0 < size < len(value):
            raise ValueError("无法核对待用文件的本机目录，未移动。")
        return value.value

    try:
        check_type(directory, True)
        parent = resolved(directory)
        drive, _ = os.path.splitdrive(parent)
        prefix = chr(92) * 2 + "?" + chr(92)
        if (not drive.startswith(prefix) or not re.fullmatch(r"[A-Za-z]:", drive[4:])
                or drive_type(drive[4:] + chr(92)) != 3):
            raise ValueError("仅支持在本机固定 NTFS 磁盘归档，待用文件未移动。")
        fs = ctypes.create_unicode_buffer(32)
        if not volume(directory, None, 0, None, None, None, fs, len(fs)) or fs.value.upper() != "NTFS":
            raise ValueError("仅支持在本机固定 NTFS 磁盘归档，待用文件未移动。")
        # FILE_RENAME_INFO with a relative name and non-NULL RootDirectory
        # failed in the Windows runner. Use the canonical absolute path from
        # the opened parent, but keep each named ancestor open without delete
        # sharing so the absolute destination cannot move to another directory.
        # The volume root (whose Path.name is empty) cannot be renamed.
        for ancestor in reversed(Path(parent).parents):
            if not ancestor.name:
                continue
            handle = open_file(str(ancestor), 0x80, 3, None, 3, 0x02200000, None)
            if handle in (None, invalid):
                raise ctypes.WinError(ctypes.get_last_error())
            ancestors.append(handle)
            check_type(handle, True)
            if os.path.normcase(resolved(handle)) != os.path.normcase(str(ancestor)):
                raise ValueError("待用文件的目录已变化，未移动。")
        if os.path.normcase(resolved(directory)) != os.path.normcase(parent):
            raise ValueError("待用文件的目录已变化，未移动。")
        # GENERIC_READ | DELETE, FILE_SHARE_READ only, OPEN_EXISTING, no reparse.
        source_handle = open_file(str(source), 0x80010000, 1, None, 3, 0x00200000, None)
        if source_handle in (None, invalid):
            raise ctypes.WinError(ctypes.get_last_error())
        check_type(source_handle, False)
        if os.path.normcase(resolved(source_handle)) != os.path.normcase(os.path.join(parent, FILENAME)):
            raise ValueError("待用文件已变化，未移动。")
        size = ctypes.c_int64()
        if not size_of(source_handle, ctypes.byref(size)) or not 0 < size.value <= MAX_BYTES:
            raise ValueError("无法核对待用文件大小，未移动。")
        buffer = ctypes.create_string_buffer(size.value)
        count = uint()
        if not read(source_handle, buffer, size.value, ctypes.byref(count), None) or count.value != size.value:
            raise ValueError("无法完整读回待用文件，未移动。")
        value = buffer.raw
        if sha256(value).hexdigest() != expected:
            raise ValueError("待用配置已变化，请重新查看后再归档。")
        _decode(value)

        record = _win32_rename_record(os.path.join(parent, destination.name))
        if not rename(source_handle, 3, record, len(record)):  # FileRenameInfo, no replacement
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if source_handle not in (None, invalid):
            close(source_handle)
        for handle in reversed(ancestors):
            close(handle)
        close(directory)


class RuleCandidateStore:
    """Operate only on the trusted app's dedicated candidate filename."""

    def __init__(self, path):
        self.path = Path(path)
        if self.path.name != FILENAME:
            raise ValueError("仅能访问独立的待用规则文件。")

    def read(self):
        """Return a SHA-256 revision and canonical book, or (None, None).

        Unknown versions, malformed files and reparse points are not absence
        and are never modified. Callers must not silently install or enable a
        candidate from the returned data.
        """
        try:
            before = self.path.lstat()
        except FileNotFoundError:
            return None, None
        if not _ordinary_file(before) or before.st_size > MAX_BYTES:
            raise ValueError("待用规则不是普通文件或超过大小限制，原文件已保留。")

        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            # If a noncooperating writer substitutes a FIFO after lstat, do
            # not block waiting for its writer before checking its type.
            flags |= getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(self.path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not _ordinary_file(opened) or not os.path.samestat(before, opened):
                    raise ValueError("待用规则读取期间被替换。")
                value = stream.read(MAX_BYTES + 1)
                after_read = os.fstat(stream.fileno())
            after = self.path.lstat()
            if (len(value) > MAX_BYTES or len(value) != opened.st_size or not _ordinary_file(after)
                    or not os.path.samestat(opened, after)
                    or opened.st_size != after_read.st_size or opened.st_mtime_ns != after_read.st_mtime_ns
                    or after_read.st_size != after.st_size or after_read.st_mtime_ns != after.st_mtime_ns):
                raise ValueError("待用规则达到读取限制或在读取期间变化。")
            book = _decode(value)
        except (OSError, ValueError, RecursionError) as error:
            raise ValueError("待用规则无法核对，原文件已保留。") from error
        return sha256(value).hexdigest(), book

    def archive(self, expected):
        """Move a verified inactive candidate aside, leaving its bytes intact."""
        if type(expected) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("缺少待用配置版本，请重新查看。")
        with _candidate_writer_lock(self.path):
            current, _ = self.read()
            if current != expected:
                raise ValueError("待用配置已变化，请重新查看后再归档。")
            destination = self.path.with_name(f"archived-auto-rules-{uuid4().hex}.json")
            _windows_archive(self.path, destination, expected)
        return destination.name

    def create(self, book):
        """Publish exactly once; an existing candidate wins any race.

        The same-directory hard link publishes whole bytes without ever
        overwriting the name. A filesystem without hard-link support fails
        closed; there is deliberately no fallback to a replacing rename.
        """
        parsed = _canonical_candidate(book)
        # Restaging identical rules has a new revision, so an older review
        # cannot move a newly published candidate with the same rule contents.
        value = (json.dumps({"version": _VERSION, "state": _STATE, "instance": uuid4().hex,
                             "book": to_object(parsed)},
                            ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(value) > MAX_BYTES:
            raise ValueError("待用规则超过大小限制。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _candidate_writer_lock(self.path):
            try:
                self.path.lstat()
            except FileNotFoundError:
                pass
            else:
                raise ValueError("待用规则文件已存在，未覆盖。")

            descriptor, name = tempfile.mkstemp(prefix=f".{FILENAME}.", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(value)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(name, self.path)
                except FileExistsError as error:
                    raise ValueError("另一操作已创建待用规则文件，未覆盖。") from error
            finally:
                # Never unlink the public name, including after an uncertain
                # failure. Removing only the private link cannot undo publication.
                with suppress(OSError):
                    Path(name).unlink(missing_ok=True)
        return sha256(value).hexdigest(), parsed
