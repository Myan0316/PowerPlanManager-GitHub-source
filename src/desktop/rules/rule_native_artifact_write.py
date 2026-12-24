"""Create and verify only fresh v2 genesis files inside a pinned NTFS profile."""

from contextlib import contextmanager
import ctypes as C
from dataclasses import dataclass

from core.rules.rule_v2_evidence import MAX_JOURNAL_BYTES, MAX_MARKER_BYTES
from core.rules.rule_write_journal import FILENAME as JOURNAL
from desktop.rules.rule_native_profile import _bind, _bounded_text, _needed, _ONLY_PLAIN
from desktop.rules.rule_profile_win_directory import _AttributeTagInfo, _FileIdInfo
from desktop.rules.rule_profile_win_system_path import _handle_valid, _NAME_NOT_FOUND
from desktop.rules.rule_startup_guard import PROVENANCE_FILENAME as MARKER


_LIMIT = {MARKER: MAX_MARKER_BYTES, JOURNAL: MAX_JOURNAL_BYTES}
_HANDLE, _U32, _I32, _I64 = C.c_void_p, C.c_uint32, C.c_int32, C.c_int64
_READ = 0x80120000  # GENERIC_READ | READ_CONTROL | SYNCHRONIZE
_WRITE = _READ | 0x40000000


class _Standard(C.Structure):
    _fields_ = [("allocation", _I64), ("length", _I64), ("links", _U32),
                ("pending", C.c_uint8), ("directory", C.c_uint8)]


@dataclass(frozen=True, repr=False)
class NativeGenesisRead:
    marker: bytes
    journal: bytes


class NativeGenesisFiles:
    """No overwrite, unlink, pathname re-open, v1 fallback or auto repair."""

    def __init__(self, profile):
        self.profile = profile
        k = profile.windows.kernel
        dwptr, offset = C.POINTER(_U32), C.POINTER(_I64)
        self._info = _bind(k, "GetFileInformationByHandleEx", _I32, _HANDLE, _I32, _HANDLE, _U32)
        self._seek = _bind(k, "SetFilePointerEx", _I32, _HANDLE, _I64, offset, _U32)
        self._read = _bind(k, "ReadFile", _I32, _HANDLE, _HANDLE, _U32, dwptr, _HANDLE)
        self._write = _bind(k, "WriteFile", _I32, _HANDLE, _HANDLE, _U32, dwptr, _HANDLE)
        self._flush = _bind(k, "FlushFileBuffers", _I32, _HANDLE)

    @contextmanager
    def _open_file(self, name, *, create=False, before_create=None):
        _needed(name in _LIMIT)
        self.profile.verify()
        status, handle, completed = self.profile.windows.open_relative(
            self.profile.leaf, name, access=_WRITE if create else _READ,
            share=0 if create else 1, create=create, file=True, before_create=before_create)
        if not create and status == _NAME_NOT_FOUND and handle is None:
            yield None
            return
        _needed(status == 0 and _handle_valid(handle) and handle not in self.profile.system.handles)
        try:
            _needed(completed is True)
            yield handle
        finally:
            _needed(self.profile.windows.close(handle) == 1)

    def _check(self, name, handle):
        self.profile.verify()
        tag, file_id, standard = _AttributeTagInfo(), _FileIdInfo(), _Standard()
        for kind, out in ((9, tag), (18, file_id), (1, standard)):
            _needed(self._info(handle, kind, C.byref(out), C.sizeof(out)) == 1)
        _needed(not tag.attributes & (_ONLY_PLAIN | 0x10 | 0x40) and not tag.tag
                and standard.links == 1 and standard.pending == standard.directory == 0
                and 0 <= standard.length <= _LIMIT[name])
        current = _bounded_text(lambda out: self.profile.windows.final(handle, out, len(out), 1))
        _needed(current == self.profile.directory + "\\" + name
                and file_id.volume_serial == self.profile.snapshot.known_folder.child.volume_serial
                and any(file_id.file_id))
        acl = self.profile.windows.descriptor(handle, self.profile.caller.sid)
        return (bytes(file_id.file_id), acl), standard.length

    def absent(self):
        # An empty, malformed or inaccessible file is not an absent file.
        for name in _LIMIT:
            with self._open_file(name) as handle:
                if handle is not None:
                    return False
        return True

    def _read_exact(self, name, handle):
        identity, length = self._check(name, handle)
        _needed(length > 0 and self._seek(handle, 0, None, 0) == 1)
        raw, count = C.create_string_buffer(length), _U32()
        _needed(self._read(handle, raw, length, C.byref(count), None) == 1 and count.value == length)
        _needed(self._check(name, handle) == (identity, length))
        return identity, raw.raw

    def create(self, name, raw, verify, still_consented):
        _needed(name in _LIMIT and type(raw) is bytes and 0 < len(raw) <= _LIMIT[name])
        # The registry's already-flushed provisioning anchor is the only
        # publication guard. A crash can leave a partial *unarmed* name;
        # it is deliberately not removed, replaced, retried or treated new.
        verify()
        with self._open_file(name, create=True, before_create=still_consented) as handle:
            identity, length = self._check(name, handle)
            _needed(length == 0)
            verify()
            buffer, count = C.create_string_buffer(raw), _U32()
            still_consented()
            _needed(self._write(handle, buffer, len(raw), C.byref(count), None) == 1
                    and count.value == len(raw))
            _needed(self._flush(handle) == 1)
            _needed(self._read_exact(name, handle) == (identity, raw))
        return identity

    @contextmanager
    def hold_verified(self, leaves=None):
        """Independently reopen both exact objects and deny writes/deletes."""
        with self._open_file(MARKER) as marker, self._open_file(JOURNAL) as journal:
            _needed(marker is not None and journal is not None and marker != journal)
            m, m_raw = self._read_exact(MARKER, marker)
            j, j_raw = self._read_exact(JOURNAL, journal)
            _needed(m[0] != j[0] and (leaves is None or (m, j) == leaves))
            yield NativeGenesisRead(m_raw, j_raw)
            _needed(self._read_exact(MARKER, marker) == (m, m_raw)
                    and self._read_exact(JOURNAL, journal) == (j, j_raw))
