"""Verify a user-picked local EXE, not a protected installer or trusted publisher.

Share-denying handles and repeated native observations narrow ordinary races.
They do not bind a later CreateProcessW call cryptographically or atomically
to a file handle. This ordinary-user path does not assure DLL provenance.
"""

import ctypes as C
from dataclasses import dataclass, field
import re

_U32, _BOOL, _P = C.c_uint32, C.c_int32, C.c_void_p
_GUID_ROOT = re.compile(r"\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\", re.I | re.ASCII)
_NT_ROOT = re.compile(r"\\Device\\HarddiskVolume[1-9][0-9]{0,9}\\", re.I | re.ASCII)
_DOS_PATH = re.compile(r"([a-zA-Z]:\\)(.+)")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I | re.ASCII)
_CAPACITY = 512
_DIRECTORY, _REPARSE = 0x10, 0x400
_OFFLINE, _RECALL_ATTRIBUTES, _RECALL_DATA = 0x1000, 0x40000, 0x400000
_DISALLOWED_ATTRIBUTES = _REPARSE | _OFFLINE | _RECALL_ATTRIBUTES | _RECALL_DATA


def _bind_readonly_kernel(k):
    """Bind only the native queries needed for local executable identity.

    The file handle is opened for reading; SetFilePointerEx moves that
    handle's read position. No process creation, affinity writes, or
    launcher-specific DLL search policy is available through this binder.
    """
    _W = C.c_wchar_p
    pu = C.POINTER(_U32)
    for name, result, args in (
        ("CreateFileW", _P, (_W, _U32, _U32, _P, _U32, _U32, _P)),
        ("GetFileType", _U32, (_P,)),
        ("GetDriveTypeW", _U32, (_W,)),
        ("GetVolumeInformationByHandleW", _BOOL, (_P, _W, _U32, pu, pu, pu, _W, _U32)),
        ("GetFinalPathNameByHandleW", _U32, (_P, _W, _U32, _U32)),
        ("GetFileInformationByHandleEx", _BOOL, (_P, _BOOL, _P, _U32)),
        ("SetFilePointerEx", _BOOL, (_P, C.c_int64, C.POINTER(C.c_int64), _U32)),
        ("ReadFile", _BOOL, (_P, _P, _U32, pu, _P)),
        ("QueryFullProcessImageNameW", _BOOL, (_P, _U32, _W, pu)),
    ):
        proc = getattr(k, name)
        proc.restype, proc.argtypes = result, args


class _Rejected(Exception):
    """One of the required observations was unavailable or unsupported."""


class _CleanupUnconfirmed(OSError):
    """A failed open could not account for all image handles."""


class _Tag(C.Structure):
    _fields_ = [("attributes", _U32), ("tag", _U32)]


class _Id(C.Structure):
    _fields_ = [("volume", C.c_uint64), ("value", C.c_uint8 * 16)]


@dataclass(frozen=True, repr=False)
class _Proof:
    dos: str
    volume_path: str
    native_path: str
    identities: tuple


@dataclass(repr=False)
class _Image:
    proof: _Proof
    handles: list = field(default_factory=list)


def _require(ok):
    if not ok:
        raise _Rejected()


def _owned(handle):
    return type(handle) is int and 0 < handle < _P(-16).value


def _split(path):
    if type(path) is not str or not 0 < len(path.encode("utf-16-le", "surrogatepass")) // 2 < 260:
        return None
    match = _DOS_PATH.fullmatch(path)
    if match is None:
        return None
    root, tail = match.groups()
    parts = tuple(tail.split("\\"))
    if (not 1 <= len(parts) <= 24 or not 4 < len(parts[-1]) <= 128
            or not parts[-1].lower().endswith(".exe")):
        return None
    for part in parts:
        if (not 0 < len(part) <= 255 or part.endswith((" ", ".")) or any(
                not char.isprintable() or char in '<>:"/|?*' for char in part)
                or _RESERVED.fullmatch(part.split(".", 1)[0].rstrip(" "))):
            return None
    return root.upper(), parts


def _only_unnamed_stream(raw):
    # FILE_STREAM_INFO contains 24 fixed bytes, then UTF-16LE name bytes.
    # Reject *all* named streams, including a Zone.Identifier stream even
    # when empty. Successful enumeration of exactly the positive-size
    # unnamed data stream is required (no 'not found means safe' fallback).
    name = "::$DATA".encode("utf-16-le")
    return (len(raw) >= 24 + len(name) and raw[:4] == b"\0" * 4
            and int.from_bytes(raw[4:8], "little") == len(name)
            and int.from_bytes(raw[8:16], "little", signed=True) > 0
            and int.from_bytes(raw[16:24], "little", signed=True) >= 0
            and raw[24:24 + len(name)] == name)


def _final(k, handle, mode):
    buffer = C.create_unicode_buffer(_CAPACITY)
    count = k.GetFinalPathNameByHandleW(handle, buffer, len(buffer), mode)
    _require(0 < count < len(buffer) and buffer[count] == "\0")
    return buffer[:count]


def _snapshot(k, handles, root, parts):
    _require(len(handles) == len(parts) + 1 and k.GetDriveTypeW(root) == 3)
    root_h = handles[0]
    volume_path = _final(k, root_h, 1)
    native_path = _final(k, root_h, 2)
    _require(_GUID_ROOT.fullmatch(volume_path) and _NT_ROOT.fullmatch(native_path))
    name = C.create_unicode_buffer(32)
    _require(k.GetVolumeInformationByHandleW(root_h, None, 0, None, None, None, name, len(name)) == 1
             and name.value == "NTFS")
    identities = []
    for index, handle in enumerate(handles):
        _require(_owned(handle) and k.GetFileType(handle) == 1)  # FILE_TYPE_DISK
        tag, identity = _Tag(), _Id()
        _require(k.GetFileInformationByHandleEx(handle, 9, C.byref(tag), C.sizeof(tag)) == 1
                 and not tag.tag and not (tag.attributes & _DISALLOWED_ATTRIBUTES)
                 and bool(tag.attributes & _DIRECTORY) == (index < len(parts)))
        _require(k.GetFileInformationByHandleEx(handle, 18, C.byref(identity), C.sizeof(identity)) == 1)
        value = (identity.volume, bytes(identity.value))
        _require(value[0] and any(value[1]) and value not in identities
                 and (not identities or value[0] == identities[0][0]))
        identities.append(value)
        suffix = "\\".join(parts[:index])
        # Exact normalized spelling is intentionally conservative: aliases,
        # shortened names and drive substitutions need not work.
        _require(_final(k, handle, 0) == "\\\\?\\" + root + suffix
                 and _final(k, handle, 1) == volume_path + suffix
                 and _final(k, handle, 2) == native_path + suffix)
    tail = "\\".join(parts)
    return _Proof(root + tail, volume_path + tail, native_path + tail, tuple(identities))


def _read_at(k, handle, offset, size):
    buffer, count = C.create_string_buffer(size), _U32()
    _require(k.SetFilePointerEx(handle, offset, None, 0) == 1
             and k.ReadFile(handle, buffer, size, C.byref(count), None) == 1 and count.value == size)
    return buffer.raw


def _image_supported(k, handle):
    streams = C.create_string_buffer(4096)
    _require(k.GetFileInformationByHandleEx(handle, 7, streams, len(streams)) == 1
             and _only_unnamed_stream(streams.raw))
    das = _read_at(k, handle, 0, 64)
    offset = int.from_bytes(das[60:64], "little")
    _require(das[:2] == b"MZ" and 64 <= offset <= 1024 * 1024)
    header = _read_at(k, handle, offset, 26)
    machine = int.from_bytes(header[4:6], "little")
    optional_size = int.from_bytes(header[20:22], "little")
    flags = int.from_bytes(header[22:24], "little")
    magic = int.from_bytes(header[24:26], "little")
    _require(header[:4] == b"PE\0\0" and optional_size >= 96
             and (machine, magic) in {(0x014C, 0x010B), (0x8664, 0x020B)}
             and flags & 0x0002 and not flags & 0x2000)  # executable image, not DLL


def _close(k, handles):
    ok = True
    while handles:
        handle = handles.pop()
        try:
            ok = (k.CloseHandle(handle) == 1) and ok
        except (OSError, C.ArgumentError):
            ok = False
    return ok


def _reject_reparse_before_descending(k, handle):
    tag = _Tag()
    _require(k.GetFileInformationByHandleEx(handle, 9, C.byref(tag), C.sizeof(tag)) == 1
             and not tag.tag and not tag.attributes & _DISALLOWED_ATTRIBUTES
             and tag.attributes & _DIRECTORY)


def _open_image(k, path, *, require_close=False):
    parsed = _split(path)
    if parsed is None:
        raise _Rejected()
    root, parts = parsed
    _require(k.GetDriveTypeW(root) == 3)  # removable, remote and unknown rejected
    handles = []
    try:
        for index in range(len(parts) + 1):
            directory = index < len(parts)
            spelling = root + "\\".join(parts[:index])
            # Reparse points are opened, never traversed deliberately.
            # Parent directories deny DELETE; the EXE also denies WRITE.
            handle = k.CreateFileW(spelling, 0x80 if directory else 0x80000000,
                                   3 if directory else 1, None, 3,
                                   0x00200000 | (0x02000000 if directory else 0), None)
            _require(_owned(handle) and handle not in handles)
            handles.append(handle)
            if directory:
                _reject_reparse_before_descending(k, handle)
        proof = _snapshot(k, handles, root, parts)
        _image_supported(k, handles[-1])
        return _Image(proof, handles)
    except BaseException:
        if not _close(k, handles) and require_close:
            raise _CleanupUnconfirmed() from None
        raise


def _unchanged(k, image):
    root, parts = _split(image.proof.dos)
    _require(_snapshot(k, image.handles, root, parts) == image.proof)
    _image_supported(k, image.handles[-1])
