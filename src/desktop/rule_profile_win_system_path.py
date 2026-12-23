"""Detached observation of a direct app directory on this process's system volume.

The DLL mapping, not a DOS/GUID alias, selects the only native device we open.
This samples an ordinary Windows namespace; it is neither an ABA/administrator
fence nor ownership, token, consent or authorization evidence. It does not open
files, read the application registry anchor, or invoke a legacy writer. Native
use is for an isolated, bounded worker only; the product does not call it.
"""

import ctypes as C
from contextlib import ExitStack
from dataclasses import dataclass
from enum import Enum
import re

from core.paths import data_directory
from desktop.rule_profile_binding import _directory, _Rejected as _InvalidDirectory
from desktop.rule_profile_win_directory import DirectoryReadStatus, inspect_pinned_local_directory
from desktop.rule_profile_win_localappdata import LocalAppDataStatus, locate_local_app_data, _supported_spelling


class SystemPathStatus(Enum):
    OBSERVED_DIRECTORY = "observed_directory"
    PARENT_ONLY = "parent_only"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    CHANGED = "changed"


class _Rejected(Exception):
    def __init__(self, status):
        self.status = status


@dataclass(frozen=True)
class _Ports:
    known: object
    configured: object
    mapped_system_dll: object
    dos_target: object
    open_existing: object
    root_nt_name: object
    fixed_ntfs: object
    directory: object
    close: object


_DEVICE = r"\\Device\\HarddiskVolume[1-9][0-9]{0,9}"
_SYSTEM_DLL = re.compile(r"(" + _DEVICE + r")\\[^\x00\r\n]+\\System32\\kernel32\.dll", re.I | re.ASCII)
_ROOT_NAME = re.compile(_DEVICE + r"\\", re.I | re.ASCII)
_FOLD_ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_APP = "PowerPlanManager"
_NAME_NOT_FOUND = 0xC0000034
_PENDING = 0x103
_MAX_CAPACITY = 4096
_MAX_DEPTH = 24
_U32, _STATUS, _HANDLE, _UTF16 = C.c_uint32, C.c_int32, C.c_void_p, C.c_uint16
_INVALID_HANDLE = _HANDLE(-1).value
# If the isolated worker's abort callback unexpectedly returns, do not free
# buffers still owned by native I/O. No new native queries after this event.
_PENDING_STORAGE = []


class _UnicodeString(C.Structure):
    _fields_ = [("length", C.c_uint16), ("maximum", C.c_uint16), ("buffer", C.POINTER(_UTF16))]


class _ObjectAttributes(C.Structure):
    _fields_ = [("size", _U32), ("parent", _HANDLE), ("name", C.POINTER(_UnicodeString)), ("flags", _U32),
                ("security_descriptor", C.c_void_p), ("security_qos", C.c_void_p)]


class _IoStatus(C.Union):
    _fields_ = [("status", _STATUS), ("reserved", C.c_void_p)]


class _IoBlock(C.Structure):
    _fields_ = [("result", _IoStatus), ("information", C.c_size_t)]


class _DeviceInfo(C.Structure):
    _fields_ = [("type", _U32), ("flags", _U32)]


def _handle_valid(handle):
    return type(handle) is int and 0 < handle < _INVALID_HANDLE


def _completed(raw, pending_exit, *storage):
    if type(raw) is not int or not -(2 ** 31) <= raw < 2 ** 31:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    status = raw & 0xffffffff
    if status == _PENDING:
        _PENDING_STORAGE.extend(storage)
        pending_exit()  # Native caller is a dedicated short-lived process.
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    return status


def _io_block():
    return _IoBlock(_IoStatus(-1), C.c_size_t(-1).value)


def _nt_open(create_file, pending_exit, parent, name):
    if (type(name) is not str or (parent is None and not _ROOT_NAME.fullmatch(name))
            or (parent is not None and (not _handle_valid(parent) or "\\" in name
                                        or not _supported_spelling("C:\\" + name)))):
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    encoded = name.encode("utf-16-le", "strict")
    buffer = (_UTF16 * (len(encoded) // 2 + 1))()
    C.memmove(buffer, encoded, len(encoded))
    view = _UnicodeString(len(encoded), C.sizeof(buffer), buffer)
    attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(view), 0x40, None, None)
    out, io = _HANDLE(), _io_block()
    raw = create_file(C.byref(out), 0x00100080, C.byref(attrs), C.byref(io), None, 0, 3, 1, 0x00200020, None, 0)
    status = _completed(raw, pending_exit, out, io, attrs, view, buffer)
    # On failure the direct call's status is used, never an uninitialised IOSB.
    return status, out.value, (status == 0 and io.result.status == 0 and io.information == 1)


def _device_ok(query, pending_exit, handle):
    info, io = _DeviceInfo(), _io_block()
    raw = query(handle, C.byref(io), C.byref(info), C.sizeof(info), 4)  # FileFsDeviceInformation
    status = _completed(raw, pending_exit, io, info)
    if status or io.result.status or io.information != 8:
        return False
    # A disk with only known benign characteristics. NTFS is verified via a
    # separate same-handle query. Do not synthesize a GetDriveTypeW value.
    benign = 0x2 | 0x20 | 0x100 | 0x20000
    return info.type == 7 and not info.flags & ~benign


def _windows_ports(pending_exit):
    k = C.WinDLL("kernel32.dll", winmode=0x800)
    n = C.WinDLL("ntdll.dll", winmode=0x800)
    text, wide = C.c_wchar_p, C.POINTER(C.c_wchar)
    dword_p = C.POINTER(_U32)

    def bind(dll, name, result, *arguments):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, arguments
        return fn

    current = bind(k, "GetCurrentProcess", _HANDLE)
    mapped = bind(k, "K32GetMappedFileNameW", _U32, _HANDLE, C.c_void_p, wide, _U32)
    dos = bind(k, "QueryDosDeviceW", _U32, text, wide, _U32)
    final = bind(k, "GetFinalPathNameByHandleW", _U32, _HANDLE, wide, _U32, _U32)
    volume = bind(k, "GetVolumeInformationByHandleW", _STATUS, _HANDLE, wide, _U32,
                  dword_p, dword_p, dword_p, wide, _U32)
    close = bind(k, "CloseHandle", _STATUS, _HANDLE)
    query = bind(n, "NtQueryVolumeInformationFile", _STATUS, _HANDLE, C.POINTER(_IoBlock),
                 C.c_void_p, _U32, _STATUS)
    create = bind(n, "NtCreateFile", _STATUS, C.POINTER(_HANDLE), _U32, C.POINTER(_ObjectAttributes),
                  C.POINTER(_IoBlock), C.c_void_p, _U32, _U32, _U32, _U32, C.c_void_p, _U32)

    def bounded_text(call):
        out = C.create_unicode_buffer(_MAX_CAPACITY)
        C.memset(out, 0xFF, C.sizeof(out))
        count = call(out)
        if not 0 < count < len(out) or out[count] != "\0":
            return None
        value = out[:count]
        return value if "\0" not in value and "\uffff" not in value else None

    def dos_target(letter):
        out = C.create_unicode_buffer(512)
        size = dos(letter, out, len(out))
        target, terminator, _ = out[:size].partition("\0") if 0 < size <= len(out) else ("", "", "")
        return target if target and terminator else None

    def fixed_ntfs(handle):
        out = C.create_unicode_buffer(32)
        return (_device_ok(query, pending_exit, handle)
                and volume(handle, None, 0, None, None, None, out, len(out)) != 0 and out.value == "NTFS")

    # k is a retained System32 loader handle, not an arbitrary address, and
    # current() is borrowed. This query never reopens the mapped DLL by name.
    return _Ports(locate_local_app_data, lambda: str(data_directory()),
                  lambda: bounded_text(lambda out: mapped(current(), k._handle, out, len(out))), dos_target,
                  lambda parent, name: _nt_open(create, pending_exit, parent, name),
                  lambda handle: bounded_text(lambda out: final(handle, out, len(out), 2)),  # VOLUME_NAME_NT
                  fixed_ntfs, inspect_pinned_local_directory, close)


def _inputs(ports):
    read = ports.known()
    if read.status is not LocalAppDataStatus.CANDIDATE:
        raise _Rejected(SystemPathStatus.UNSUPPORTED if read.status is LocalAppDataStatus.UNSUPPORTED_PATH
                        else SystemPathStatus.UNAVAILABLE)
    known = read._candidate
    if (type(known) is not str or len(known) >= _MAX_CAPACITY or not _supported_spelling(known)
            or len(known.encode("utf-16-le")) >= 2 * _MAX_CAPACITY or ports.configured() != known + "\\" + _APP):
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    parts = tuple(known[3:].split("\\")) + (_APP,)
    if len(parts) > _MAX_DEPTH:
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    mapped = ports.mapped_system_dll()
    match = _SYSTEM_DLL.fullmatch(mapped) if type(mapped) is str and len(mapped) < _MAX_CAPACITY else None
    if match is None:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    # Independent system DLL observation chooses the device. A process/user
    # DOS alias is checked only for agreement, never used to open anything.
    device = match[1].translate(_FOLD_ASCII)
    alias = ports.dos_target(known[:2])
    if type(alias) is not str or alias.translate(_FOLD_ASCII) != device:
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    return known, mapped, device, parts


def _inspect(ports, handle):
    observed = ports.directory(handle)
    if observed.status is not DirectoryReadStatus.OBSERVED or observed._identity is None:
        rejected = (SystemPathStatus.UNSUPPORTED if observed.status is DirectoryReadStatus.UNSUPPORTED_OBJECT
                    else SystemPathStatus.UNAVAILABLE)
        raise _Rejected(rejected)
    item = observed._identity
    validated = _directory(item)
    actual_parts = tuple(item.path.partition("}\\")[2].split("\\")) if validated[1] else ()
    return (validated[0], actual_parts, *validated[2:])


def _tracked_open(ports, retained, stack, parent, name, optional=False):
    status, handle, completed = ports.open_existing(parent, name)
    if optional and status == _NAME_NOT_FOUND and handle is None:
        return None
    if status or not _handle_valid(handle) or handle in retained:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)

    def close():
        if not ports.close(handle):
            raise _Rejected(SystemPathStatus.UNAVAILABLE)

    stack.callback(close)
    if completed is not True:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    return handle


def _walk(ports):
    inputs = _inputs(ports)
    _, _, device, parts = inputs
    retained = {}
    with ExitStack() as stack:
        root = _tracked_open(ports, retained, stack, None, device + "\\")
        root_value = _inspect(ports, root)
        if root_value[1] or not _root_agrees(ports, root, device):
            raise _Rejected(SystemPathStatus.UNSUPPORTED)
        retained[root] = root_value
        volume, _, serial, root_id, _ = root_value
        ids, names, parent, absent = {root_id}, (), root, False
        for index, part in enumerate(parts):
            handle = _tracked_open(ports, retained, stack, parent, part, optional=index == len(parts) - 1)
            if handle is None:
                absent = True
                break
            # Initial support is exact spelling, not any DOS alias or ASCII
            # same-case assumption in a case-sensitive NTFS directory.
            names += (part,)
            value = _inspect(ports, handle)
            if value[:3] != (volume, names, serial) or value[3] in ids:
                raise _Rejected(SystemPathStatus.CHANGED)
            retained[handle] = value
            ids.add(value[3])
            parent = handle
        # A second relative final-name attempt brackets an absent observation.
        # A newly opened object is closed by the stack without being inspected.
        if absent and _tracked_open(ports, retained, stack, parent, _APP, optional=True) is not None:
            raise _Rejected(SystemPathStatus.CHANGED)
        if (_inputs(ports) != inputs or not _root_agrees(ports, root, device)
                or any(_inspect(ports, handle) != value for handle, value in retained.items())):
            raise _Rejected(SystemPathStatus.CHANGED)
        return SystemPathStatus.PARENT_ONLY if absent else SystemPathStatus.OBSERVED_DIRECTORY


def _root_agrees(ports, root, device):
    name = ports.root_nt_name(root)
    return (type(name) is str and name.translate(_FOLD_ASCII) == device + "\\"
            and ports.fixed_ntfs(root) is True)


def observe_system_local_app_directory(*, ports_factory=None, pending_exit=None) -> SystemPathStatus:
    """Return only a redacted sample classification. No caller path input."""
    if ports_factory is None and (pending_exit is None or _PENDING_STORAGE):
        return SystemPathStatus.UNAVAILABLE
    try:
        return _walk(_windows_ports(pending_exit) if ports_factory is None else ports_factory())
    except _Rejected as rejected:
        return rejected.status
    except (_InvalidDirectory, AttributeError, OSError, RuntimeError, ValueError):
        return SystemPathStatus.UNAVAILABLE
