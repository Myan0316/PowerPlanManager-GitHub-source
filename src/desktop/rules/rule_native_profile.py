"""Pinned ordinary-user NTFS profile used by local v2 rule-history enrollment.

No directory is created or repaired. Registry/path strings and SIDs do not
leave the private caller. This proves a held profile at the checked points,
not arbitrary same-user/admin immunity or permission to write a power plan.
"""

from contextlib import ExitStack, contextmanager
import ctypes as C
from dataclasses import dataclass, field, replace
import os
import re
import struct
from threading import Lock

from core.common.paths import data_directory
from desktop.scheduling import local_initial_affinity_token as ordinary
from desktop.rules import rule_profile_win_interactive as interactive
from desktop.rules import rule_profile_win_localappdata as local
from desktop.rules import rule_profile_win_system_path as path
from desktop.rules import rule_profile_win_token as token
from desktop.rules.rule_profile_binding import (
    DirectoryChain, DirectoryIdentity, ProfileSnapshot, ProfileStatus, TokenSnapshot, validate_profile,
)
from desktop.rules.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus, inspect_pinned_local_directory


class ProfileUnavailable(RuntimeError):
    """A complete stable ordinary profile could not be established."""


_HANDLE, _U32, _I32, _UTF16 = C.c_void_p, C.c_uint32, C.c_int32, C.c_uint16
_ROOT = re.compile(path._DEVICE + r"\\", re.I | re.ASCII)
_NO_RECALL_REPARSE_SYNC = 0x00600020
_ONLY_PLAIN = 0x400 | 0x1000 | 0x40000 | 0x400000
_PENDING = []  # Retain one unexpected pending call, never retry it or free its buffers.
_NATIVE = Lock()
_DESCRIPTOR_LIMIT = 65536
_OWNER_SYSTEM_ADMIN = frozenset(("S-1-5-18", "S-1-5-32-544"))
_MUTATION = 0x500D0156  # generic all/write, owner/DACL/delete and file mutation incl. child deletion
_REGISTRY_MUTATION = 0x500D0026  # registry set/create/link, generic write, owner/DACL/delete
_READ_CONTROL = 0x00020000


class _UnicodeString(C.Structure):
    _fields_ = [("length", C.c_uint16), ("maximum", C.c_uint16), ("buffer", C.POINTER(_UTF16))]


class _ObjectAttributes(C.Structure):
    _fields_ = [("size", _U32), ("parent", _HANDLE), ("name", C.POINTER(_UnicodeString)),
                ("flags", _U32), ("security", _HANDLE), ("quality", _HANDLE)]


class _Status(C.Union):
    _fields_ = [("status", _I32), ("pointer", _HANDLE)]


class _IO(C.Structure):
    _fields_ = [("result", _Status), ("information", C.c_size_t)]


class _Device(C.Structure):
    _fields_ = [("type", _U32), ("flags", _U32)]


def _needed(ok):
    if not ok:
        raise ProfileUnavailable("无法核对普通 Windows 用户的本机规则目录。")


def _bind(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, arguments
    return fn


def _complete(raw, *storage):
    _needed(type(raw) is int and -(2 ** 31) <= raw < 2 ** 31)
    status = raw & 0xFFFFFFFF
    if status == 0x103:
        # Synchronous native calls are required. A surprising pending return
        # supplies no object we may close or extra request we may safely issue.
        _PENDING.extend(storage)
        raise ProfileUnavailable("本机规则目录的操作尚未确认完成。")
    return status


def _io():
    return _IO(_Status(-1), C.c_size_t(-1).value)


def _bounded_text(call, maximum=path._MAX_CAPACITY):
    text = C.create_unicode_buffer(maximum)
    C.memset(text, 0xFF, C.sizeof(text))
    count = call(text)
    _needed(0 < count < maximum and text[count] == "\0")
    result = text[:count]
    _needed("\0" not in result and "\uffff" not in result)
    return result


def _sid(raw):
    _needed(len(raw) >= 8 and raw[0] == 1 and 1 <= raw[1] <= 15 and len(raw) == 8 + 4 * raw[1])
    authority = int.from_bytes(raw[2:8], "big")
    parts = [int.from_bytes(raw[i:i + 4], "little") for i in range(8, len(raw), 4)]
    return "-".join(map(str, ("S", 1, authority, *parts)))


def _safe_descriptor(raw, sid, *, registry=False):
    """Require exact owner and a bounded self-relative DACL without outsider writers."""
    _needed(20 <= len(raw) <= _DESCRIPTOR_LIMIT)
    version, _, control, owner, _, _, dacl = struct.unpack_from("<BBH4I", raw)
    _needed(version == 1 and control & 0x8004 == 0x8004 and 20 <= owner <= len(raw) - 8
            and 20 <= dacl <= len(raw) - 8 and not (owner | dacl) & 3)
    end_owner = owner + 8 + 4 * raw[owner + 1]
    _needed(end_owner <= len(raw) and _sid(raw[owner:end_owner]) == sid)
    revision, _, size, count, _ = struct.unpack_from("<BBHHH", raw, dacl)
    _needed(revision in (2, 4) and 8 <= size <= len(raw) - dacl and count <= 512)
    end = dacl + size
    _needed(end <= owner or end_owner <= dacl)
    allowed = _OWNER_SYSTEM_ADMIN | {sid}
    cursor = dacl + 8
    mutation = _REGISTRY_MUTATION if registry else _MUTATION
    for _ in range(count):
        _needed(cursor + 8 <= end)
        kind, flags, length, mask = struct.unpack_from("<BBHI", raw, cursor)
        _needed(kind in (0, 1) and 16 <= length <= end - cursor and not length & 3)
        ace_sid = _sid(raw[cursor + 8:cursor + length])
        if kind == 0 and mask & mutation:
            _needed(ace_sid in allowed or (ace_sid == "S-1-3-0" and bool(flags & 0x08)))
        cursor += length
    _needed(cursor <= end)
    return raw


def _known_default():
    def wrapped():
        native = local._windows_apis()
        return replace(native, find=lambda folder, flags, user, output:
                       native.find(folder, flags | 0x600, user, output))
    return local.locate_local_app_data(api_factory=wrapped)


def _known():
    selected, default = local.locate_local_app_data(), _known_default()
    _needed(selected.status is local.LocalAppDataStatus.CANDIDATE and selected == default)
    return selected


class _Windows:
    def __init__(self):
        _needed(os.name == "nt" and C.sizeof(_HANDLE) == 8)
        k = self.kernel = C.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        n = C.WinDLL("ntdll.dll", winmode=0x800)
        a = C.WinDLL("advapi32.dll", winmode=0x800)
        p, wide, dword = C.POINTER(_HANDLE), C.POINTER(C.c_wchar), C.POINTER(_U32)
        self.current = _bind(k, "GetCurrentProcess", _HANDLE)
        self.mapped = _bind(k, "K32GetMappedFileNameW", _U32, _HANDLE, _HANDLE, wide, _U32)
        self.dos = _bind(k, "QueryDosDeviceW", _U32, C.c_wchar_p, wide, _U32)
        self.final = _bind(k, "GetFinalPathNameByHandleW", _U32, _HANDLE, wide, _U32, _U32)
        self.volume = _bind(k, "GetVolumeInformationByHandleW", _I32, _HANDLE, wide, _U32,
                            dword, dword, dword, wide, _U32)
        self.close = _bind(k, "CloseHandle", _I32, _HANDLE)
        self.query = _bind(n, "NtQueryVolumeInformationFile", _I32, _HANDLE, C.POINTER(_IO), _HANDLE, _U32, _I32)
        self.create = _bind(n, "NtCreateFile", _I32, p, _U32, C.POINTER(_ObjectAttributes), C.POINTER(_IO),
                            _HANDLE, _U32, _U32, _U32, _U32, _HANDLE, _U32)
        self.security = _bind(a, "GetSecurityInfo", _U32, _HANDLE, _I32, _U32, p, p, p, p, p)
        self.valid_descriptor = _bind(a, "IsValidSecurityDescriptor", _I32, _HANDLE)
        self.descriptor_length = _bind(a, "GetSecurityDescriptorLength", _U32, _HANDLE)
        self.free = _bind(k, "LocalFree", _HANDLE, _HANDLE)

    def dos_target(self, letter):
        text = C.create_unicode_buffer(512)
        size = self.dos(letter, text, len(text))
        first, marker, _ = text[:size].partition("\0") if 0 < size <= len(text) else ("", "", "")
        _needed(first and marker)
        return first

    def fixed_ntfs(self, handle):
        info, io = _Device(), _io()
        _needed(not _PENDING)
        status = _complete(self.query(handle, C.byref(io), C.byref(info), C.sizeof(info), 4), io, info)
        if status or io.result.status or io.information != C.sizeof(info):
            return False
        filesystem = C.create_unicode_buffer(32)
        return (info.type == 7 and not info.flags & ~(0x2 | 0x20 | 0x100 | 0x20000)
                and self.volume(handle, None, 0, None, None, None, filesystem, len(filesystem)) == 1
                and filesystem.value == "NTFS")

    def open_relative(self, parent, name, *, access=0x00100080, share=3, create=False, file=False,
                      before_create=None):
        _needed(not _PENDING and type(name) is str and
                ((parent is None and _ROOT.fullmatch(name) and not create and not file) or
                 (path._handle_valid(parent) and "\\" not in name and local._supported_spelling("C:\\" + name))))
        raw = name.encode("utf-16-le", "strict")
        buffer = (_UTF16 * (len(raw) // 2 + 1))()
        C.memmove(buffer, raw, len(raw))
        wire = _UnicodeString(len(raw), C.sizeof(buffer), buffer)
        attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(wire), 0x1040, None, None)
        out, io = _HANDLE(), _io()
        flags = _NO_RECALL_REPARSE_SYNC | (0x40 if file else 0)
        if create:
            _needed(before_create is not None)
            before_create()
        status = _complete(self.create(C.byref(out), access, C.byref(attrs), C.byref(io), None,
                                      0x80 if create else 0, share, 2 if create else 1, flags, None, 0),
                           out, io, attrs, wire, buffer)
        valid = status == 0 and io.result.status == 0 and io.information == (2 if create else 1)
        if status != 0 and out.value:
            _PENDING.extend((out, io))
            _needed(False)
        return status, out.value, valid

    def inspect(self, handle):
        result = inspect_pinned_local_directory(handle)
        if result._identity and result._identity.attributes & _ONLY_PLAIN:
            return DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)
        return result

    def descriptor(self, handle, sid, *, registry=False):
        descriptor = _HANDLE()
        rc = self.security(handle, 4 if registry else 1, 5, None, None, None, None, C.byref(descriptor))
        if rc or not descriptor.value:
            # A failed status is not a documented owned allocation.
            _needed(False)
        try:
            _needed(self.valid_descriptor(descriptor) == 1)
            control = struct.unpack_from("<H", C.string_at(descriptor, 4), 2)[0]
            _needed(control & 0x8000)  # The bounded copy must be contiguous.
            length = self.descriptor_length(descriptor)
            _needed(20 <= length <= _DESCRIPTOR_LIMIT)
            return _safe_descriptor(C.string_at(descriptor, length), sid, registry=registry)
        finally:
            _needed(self.free(descriptor) is None)

    def ports(self):
        return path._Ports(
            _known, lambda: os.fspath(data_directory()),
            lambda: _bounded_text(lambda out: self.mapped(self.current(), self.kernel._handle, out, len(out))),
            self.dos_target, self.open_relative,
            lambda handle: _bounded_text(lambda out: self.final(handle, out, len(out), 2)),
            self.fixed_ntfs, self.inspect, self.close,
        )


def _caller():
    # Keep the existing stricter token allowlist; a split/elevated
    # administrator or a non-input/disconnected desktop is not admitted.
    user = ordinary._observe_ordinary(token._windows_apis())
    observed = interactive.read_interactive_session()
    state = observed._observation
    _needed(user is not None and user.elevation_type == 1
            and observed.status is interactive.InteractiveReadStatus.OBSERVED and state is not None
            and state.process_session == user.session and state.active_session and state.visible_station
            and state.input_desktop)
    return user, TokenSnapshot(user.sid, "S-1-16-8192", user.session, user.session, True, False, False,
                               True, True, True)


def _identity(observation):
    guid, names, serial, object_id, attributes = observation
    return DirectoryIdentity("\\\\?\\Volume{" + guid + "}\\" + "\\".join(names), serial, object_id, attributes)


@dataclass(repr=False)
class _HeldProfile:
    system: object
    windows: _Windows
    caller: object
    snapshot: ProfileSnapshot
    binding: str = field(repr=False)
    security: tuple = field(repr=False)
    live: bool = field(default=True, init=False)

    def _require_live(self):
        if _PENDING:
            self.live = False
        _needed(self.live)

    @property
    def leaf(self):
        self._require_live()
        return self.system.handles[-1]

    @property
    def directory(self):
        self._require_live()
        return self.snapshot.known_folder.child.path

    def verify_caller(self):
        """Fresh native identity and input desktop; any loss is sticky."""
        try:
            self._require_live()
            current, sample = _caller()
            _needed(current == self.caller and sample == self.snapshot.token)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, token._Rejected, C.ArgumentError) as error:
            self.live = False
            raise ProfileUnavailable("无法再次核对当前 Windows 用户和输入桌面。") from error
        return True

    def verify(self):
        try:
            self._require_live()
            self.system.verify()
            current, sample = _caller()
            _needed(current == self.caller and sample == self.snapshot.token and
                    tuple(self.windows.descriptor(handle, current.sid) for handle in self.system.handles[-2:])
                    == self.security)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, path._Rejected,
                token._Rejected, C.ArgumentError) as error:
            self.live = False
            raise ProfileUnavailable("无法再次核对本机规则目录。") from error
        return True


@contextmanager
def hold_existing_profile():
    """Yield a private pinned existing directory with stable token and binding.

    Call only from local owned desktop enrollment/runtime code; there is no
    renderer-supplied path, and no fallback or creation if it is absent.
    """
    try:
        with _NATIVE, ExitStack() as stack:
            try:
                windows = _Windows()
                before, sample = _caller()
                held = stack.enter_context(path._pin_system_path(
                    windows.ports(), open_owner=lambda parent, name:
                    windows.open_relative(parent, name, access=0x00100080 | _READ_CONTROL)))
                _needed(held.status is path.SystemPathStatus.OBSERVED_DIRECTORY)
                paths = tuple(_identity(value) for value in held.identities)
                _needed(len(paths) >= 3)
                chain = DirectoryChain(True, 3, "NTFS", paths[:-1], paths[-1])
                security = tuple(windows.descriptor(handle, before.sid) for handle in held.handles[-2:])
                after, final = _caller()
                first, last = ProfileSnapshot(sample, chain, chain), ProfileSnapshot(final, chain, chain)
                match = validate_profile(first, last)
                _needed(before == after and match.status is ProfileStatus.MATCHED and match._binding is not None)
                result = _HeldProfile(held, windows, before, first, match._binding, security)
                result.verify()
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError, path._Rejected,
                    token._Rejected, C.ArgumentError):
                raise ProfileUnavailable("无法核对当前 Windows 用户和已存在的本机规则目录。") from None
            try:
                yield result
                result.verify()
            finally:
                result.live = False
    except path._CloseRejected as error:
        raise ProfileUnavailable("无法确认本机规则目录句柄已关闭。") from error
