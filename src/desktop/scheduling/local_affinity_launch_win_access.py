"""One defensive ACL observation for a protected local launch candidate.

Neither native function opens the target by path. The caller must already hold
a verified local NTFS handle with READ_CONTROL, and a duplicate of its checked
ordinary process token at SecurityIdentification (or higher), used only as
AccessCheck input, never to impersonate. The caller retains both handles.

This checks the descriptor available at one instant for that token. It does
not authenticate a handle or token, prove installer provenance, validate image
identity, freeze ACLs, or authorize CreateProcessW. Unwired to the app.
"""

import ctypes as C
from dataclasses import dataclass
from enum import Enum
import re

from desktop.scheduling.local_affinity_launch import _TargetIdentity, _name


class DiskObjectRole(Enum):
    ABOVE_INSTALL_ROOT = "above_install_root"
    PROTECTED_INSTALL_DIRECTORY = "protected_install_directory"
    EXECUTABLE_FILE = "executable_file"


class AccessObservation(Enum):
    NO_MUTATION_RIGHT_OBSERVED = "no_mutation_right_observed"
    MUTATION_ALLOWED = "mutation_allowed"
    CHAIN_UNSUPPORTED = "chain_unsupported"
    CHAIN_CHANGED = "chain_changed"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class _Apis:
    get_security: object
    valid_descriptor: object
    descriptor_length: object
    get_dacl: object
    access_check: object
    local_free: object
    information: object
    final_path: object
    volume_information: object
    drive_type: object


class _Unavailable(Exception):
    pass


_U32, _BOOL, _HANDLE, _UTF16 = C.c_uint32, C.c_int32, C.c_void_p, C.c_uint16
_PSEUDO_FLOOR = _HANDLE(-16).value
_SE_FILE_OBJECT = 1
_OWNER_GROUP_DACL = 0x7
_MAXIMUM_ALLOWED = 0x02000000
_FILE_ALL_ACCESS = 0x001F01FF
_MAX_DESCRIPTOR_BYTES = 65536
_PRIVILEGE_BUFFER_BYTES = 512
_READ_CONTROL, _READ_ATTRIBUTES = 0x00020000, 0x80
_READ_DATA, _EXECUTE = 0x01, 0x20
_WRITE_DATA, _APPEND_DATA = 0x02, 0x04
_WRITE_EA, _DELETE_CHILD, _WRITE_ATTRIBUTES = 0x10, 0x40, 0x100
_DELETE, _WRITE_DAC, _WRITE_OWNER = 0x00010000, 0x00040000, 0x00080000
_COMMON_MUTATION = _WRITE_EA | _DELETE_CHILD | _WRITE_ATTRIBUTES | _DELETE | _WRITE_DAC | _WRITE_OWNER
_FILE_ATTRIBUTE_TAG_INFO, _FILE_ID_INFO = 9, 18
_DIRECTORY, _REPARSE = 0x10, 0x400
_VOLUME_NAME_GUID, _VOLUME_NAME_NT = 1, 2
_DRIVE_FIXED = 3
_PATH_CAPACITY = 4096
_GUID_ROOT = re.compile(r"(\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\)(.*)", re.I | re.ASCII)
_NT_ROOT = re.compile(r"\\Device\\HarddiskVolume[1-9][0-9]{0,9}\\", re.I | re.ASCII)


class _GenericMapping(C.Structure):
    _fields_ = [("read", _U32), ("write", _U32), ("execute", _U32), ("all", _U32)]


class _Attributes(C.Structure):
    _fields_ = [("flags", _U32), ("tag", _U32)]


class _FileId(C.Structure):
    _fields_ = [("serial", C.c_uint64), ("id", C.c_uint8 * 16)]


@dataclass(frozen=True, repr=False)
class _Entry:
    volume_guid: str
    parts: tuple[str, ...]
    serial: int
    id: bytes
    attributes: int


class _Unsupported(Exception):
    pass


def _windows_apis():
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    advapi = C.WinDLL("advapi32.dll", winmode=0x800)
    pp, pu, pb = C.POINTER(_HANDLE), C.POINTER(_U32), C.POINTER(_BOOL)

    def bind(dll, name, result, *args):
        function = getattr(dll, name)
        function.restype, function.argtypes = result, args
        return function

    return _Apis(
        bind(advapi, "GetSecurityInfo", _U32, _HANDLE, C.c_int32, _U32, pp, pp, pp, pp, pp),
        bind(advapi, "IsValidSecurityDescriptor", _BOOL, _HANDLE),
        bind(advapi, "GetSecurityDescriptorLength", _U32, _HANDLE),
        bind(advapi, "GetSecurityDescriptorDacl", _BOOL, _HANDLE, pb, pp, pb),
        bind(advapi, "AccessCheck", _BOOL, _HANDLE, _HANDLE, _U32, C.POINTER(_GenericMapping),
             _HANDLE, pu, pu, pb),
        bind(kernel, "LocalFree", _HANDLE, _HANDLE),
        bind(kernel, "GetFileInformationByHandleEx", _BOOL, _HANDLE, C.c_int32, _HANDLE, _U32),
        bind(kernel, "GetFinalPathNameByHandleW", _U32, _HANDLE, C.POINTER(_UTF16), _U32, _U32),
        bind(kernel, "GetVolumeInformationByHandleW", _BOOL, _HANDLE, C.POINTER(_UTF16), _U32,
             pu, pu, pu, C.POINTER(_UTF16), _U32),
        bind(kernel, "GetDriveTypeW", _U32, C.c_wchar_p),
    )


def _held(value):
    return type(value) is int and 0 < value < _PSEUDO_FLOOR


def _result_for_mask(mask, role):
    mutation = _COMMON_MUTATION
    if role is not DiskObjectRole.ABOVE_INSTALL_ROOT:
        # For a directory these bits are also FILE_ADD_FILE and
        # FILE_ADD_SUBDIRECTORY. Only a super-root's unrelated sibling
        # creation falls outside this per-object mutation observation.
        mutation |= _WRITE_DATA | _APPEND_DATA
    if mask & mutation:
        return AccessObservation.MUTATION_ALLOWED
    needed = _READ_CONTROL | _READ_ATTRIBUTES
    if role is DiskObjectRole.EXECUTABLE_FILE:
        needed |= _READ_DATA | _EXECUTE
    if mask & needed != needed:
        return AccessObservation.UNAVAILABLE
    return AccessObservation.NO_MUTATION_RIGHT_OBSERVED


def _sample(native, descriptor, query_token, role):
    if native.valid_descriptor(descriptor) != 1:
        return AccessObservation.UNAVAILABLE, None
    length = native.descriptor_length(descriptor)
    if type(length) is not int or not 20 <= length <= _MAX_DESCRIPTOR_BYTES:
        return AccessObservation.UNAVAILABLE, None
    present, dacl, defaulted = _BOOL(-1), _HANDLE(), _BOOL(-1)
    if (native.get_dacl(descriptor, C.byref(present), C.byref(dacl), C.byref(defaulted)) != 1
            or present.value not in (0, 1)):
        return AccessObservation.UNAVAILABLE, None
    if not present.value or not dacl.value:
        return AccessObservation.MUTATION_ALLOWED, None  # An absent or null DACL is not protection.
    if defaulted.value not in (0, 1):
        return AccessObservation.UNAVAILABLE, None

    mapping = _GenericMapping(0x00120089, 0x00120116, 0x001200A0, _FILE_ALL_ACCESS)
    privilege_buffer = C.create_string_buffer(_PRIVILEGE_BUFFER_BYTES)
    C.memset(privilege_buffer, 0xFF, C.sizeof(privilege_buffer))
    size = _U32(C.sizeof(privilege_buffer))
    effective, granted = _BOOL(-1), _U32(0xFFFFFFFF)
    ok = native.access_check(descriptor, query_token, _MAXIMUM_ALLOWED, C.byref(mapping),
                             privilege_buffer, C.byref(size), C.byref(granted), C.byref(effective))
    if (ok != 1 or effective.value != 1 or not 8 <= size.value <= C.sizeof(privilege_buffer)
            or _U32.from_buffer_copy(privilege_buffer).value != 0
            or not granted.value or granted.value & ~_FILE_ALL_ACCESS):
        return AccessObservation.UNAVAILABLE, None
    return _result_for_mask(granted.value, role), granted.value


def _descriptor_observation(native, handle, query_token, role):
    descriptor = _HANDLE()
    status = native.get_security(handle, _SE_FILE_OBJECT, _OWNER_GROUP_DACL,
                                 None, None, None, None, C.byref(descriptor))
    if type(status) is not int or status != 0 or not descriptor.value:
        # Failed output does not establish ownership of a buffer.
        return AccessObservation.UNAVAILABLE, None
    try:
        return _sample(native, descriptor, query_token, role)
    finally:
        if native.local_free(descriptor) is not None:
            raise _Unavailable()


def _native_buffer(capacity):
    buffer = (_UTF16 * capacity)()
    C.memset(buffer, 0xFF, C.sizeof(buffer))
    return buffer


def _final(native, handle, mode):
    path = _native_buffer(_PATH_CAPACITY)
    count = native.final_path(handle, path, len(path), mode)
    if (type(count) is not int or not 0 < count < len(path) or path[count] != 0
            or any(unit in (0, 0xFFFF) for unit in path[:count])):
        raise _Unavailable()
    return C.string_at(path, count * 2).decode("utf-16-le", "strict")


def _root_type(native, handle, guid):
    # Corroborate the same root object via an NT device name and an NTFS
    # query on that handle, not only a path-based drive-type check. There
    # is no inferred storage class for arbitrary GUID/DOS/network paths.
    nt_name = _final(native, handle, _VOLUME_NAME_NT)
    if not _NT_ROOT.fullmatch(nt_name):
        raise _Unsupported()
    fs_name = _native_buffer(32)
    if native.volume_information(handle, None, 0, None, None, None, fs_name, len(fs_name)) != 1:
        raise _Unavailable()
    if tuple(fs_name[:5]) != (ord("N"), ord("T"), ord("F"), ord("S"), 0):
        raise _Unsupported()
    if native.drive_type(guid) != _DRIVE_FIXED:
        raise _Unsupported()
    return nt_name.lower()


def _entry(native, handle, directory):
    attr, file_id = _Attributes(), _FileId()
    if native.information(handle, _FILE_ATTRIBUTE_TAG_INFO, C.byref(attr), C.sizeof(attr)) != 1:
        raise _Unavailable()
    if (attr.flags & _REPARSE) or attr.tag or bool(attr.flags & _DIRECTORY) != directory:
        raise _Unsupported()
    if native.information(handle, _FILE_ID_INFO, C.byref(file_id), C.sizeof(file_id)) != 1:
        raise _Unavailable()
    if not file_id.serial or not any(file_id.id):
        raise _Unavailable()
    native_path = _final(native, handle, _VOLUME_NAME_GUID)
    parsed = _GUID_ROOT.fullmatch(native_path)
    if parsed is None:
        raise _Unsupported()
    return _Entry(parsed[1].lower(), tuple(parsed[2].split("\\")) if parsed[2] else (),
                  file_id.serial, bytes(file_id.id), attr.flags)


def _snapshot(native, handles, install_index, query_token):
    observed, acl = [], []
    root_nt = None
    for position, handle in enumerate(handles):
        directory = position < len(handles) - 1
        entry = _entry(native, handle, directory)
        if position == 0:
            if entry.parts:
                raise _Unsupported()
            root_nt = _root_type(native, handle, entry.volume_guid)
        else:
            before, root = observed[-1], observed[0]
            if (entry.volume_guid != root.volume_guid or entry.serial != root.serial
                    or len(entry.parts) != position or entry.parts[:-1] != before.parts
                    or any(item.id == entry.id for item in observed)):
                raise _Unsupported()
        observed.append(entry)
        role = (DiskObjectRole.EXECUTABLE_FILE if not directory else DiskObjectRole.ABOVE_INSTALL_ROOT
                if position < install_index else DiskObjectRole.PROTECTED_INSTALL_DIRECTORY)
        rights, mask = _descriptor_observation(native, handle, query_token, role)
        if rights is AccessObservation.MUTATION_ALLOWED:
            return None
        if rights is not AccessObservation.NO_MUTATION_RIGHT_OBSERVED:
            raise _Unavailable()
        acl.append(mask)
    leaf = observed[-1]
    full = leaf.volume_guid + "\\".join(leaf.parts)
    if _name(_TargetIdentity(full, leaf.serial, leaf.id, tuple(item.id for item in observed[:-1]))) is None:
        raise _Unsupported()
    return root_nt, tuple(observed), tuple(acl)


def observe_held_install_chain(handles: tuple[int, ...], install_index: int, query_token: int, *,
                               apis_factory=None) -> AccessObservation:
    """Read two snapshots of a previously pinned root→installation→EXE chain.

    The Python owner must independently establish the installation boundary,
    keep every handle live, and enforce local no-reparse opens of each original
    component, including the root. A resolved handle cannot tell if a reparse
    point was followed before it was opened. This is not launch permission.
    """
    if (type(handles) is not tuple or not 3 <= len(handles) <= 24
            or any(not _held(handle) for handle in handles) or len(set(handles)) != len(handles)
            or not _held(query_token) or query_token in handles
            or type(install_index) is not int or not 1 <= install_index < len(handles) - 1):
        return AccessObservation.UNAVAILABLE
    try:
        native = _windows_apis() if apis_factory is None else apis_factory()
        first = _snapshot(native, handles, install_index, query_token)
        if first is None:
            return AccessObservation.MUTATION_ALLOWED
        second = _snapshot(native, handles, install_index, query_token)
        if second is None:
            return AccessObservation.MUTATION_ALLOWED
        return AccessObservation.NO_MUTATION_RIGHT_OBSERVED if first == second else AccessObservation.CHAIN_CHANGED
    except _Unsupported:
        return AccessObservation.CHAIN_UNSUPPORTED
    except (_Unavailable, AttributeError, OSError, RuntimeError, TypeError, ValueError, C.ArgumentError):
        return AccessObservation.UNAVAILABLE
