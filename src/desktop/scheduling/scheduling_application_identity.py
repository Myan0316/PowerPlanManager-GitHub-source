"""Ordinary local executable binding for explicitly selected process windows.

The proof is the OS-reported image path and the current pinned fixed-NTFS
executable at that path, not publisher trust, loaded executable bytes, DLL
provenance, or authority to write the process.
"""

import ctypes as C
from hashlib import sha256
import json

from desktop.scheduling import local_initial_affinity_image as image


class _Basic(C.Structure):
    _fields_ = [("created", C.c_int64), ("accessed", C.c_int64),
                ("written", C.c_int64), ("changed", C.c_int64), ("attributes", C.c_uint32)]


def _fingerprint(k, selected, process):
    path, size = C.create_unicode_buffer(512), C.c_uint32(512)
    proof = selected.proof
    image._require(k.QueryFullProcessImageNameW(process, 1, path, C.byref(size)) == 1
                   and 0 < size.value < len(path) and path[size.value] == "\0"
                   and path[:size.value] == proof.native_path)
    stamp = _Basic()
    image._require(k.GetFileInformationByHandleEx(selected.handles[-1], 0, C.byref(stamp), C.sizeof(stamp)) == 1
                   and min(stamp.created, stamp.written, stamp.changed) > 0)
    # The kernel device spelling is checked above, but may be renumbered
    # across boots; the canonical volume GUID and file IDs are persisted.
    value = (proof.dos, proof.volume_path,
             tuple((volume, file_id.hex()) for volume, file_id in proof.identities),
             (stamp.created, stamp.written, stamp.changed))
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


class ApplicationImage:
    def __init__(self, native, process, path):
        self._k = native._apis.kernel
        image._bind_readonly_kernel(self._k)
        try:
            self._selected = image._open_image(self._k, path, require_close=True)
        except image._CleanupUnconfirmed:
            from desktop.scheduling.local_manual_priority import _NATIVE_CLEANUP_UNCONFIRMED

            _NATIVE_CLEANUP_UNCONFIRMED.set()
            raise
        self._closed = None
        try:
            self.fingerprint = _fingerprint(self._k, self._selected, process)
            image._require(self.verify(process))
        except BaseException:
            if not self.close():
                raise OSError("application image handle cleanup unconfirmed") from None
            raise

    def verify(self, process):
        if self._closed is not None:
            return False
        try:
            image._unchanged(self._k, self._selected)
            return _fingerprint(self._k, self._selected, process) == self.fingerprint
        except (image._Rejected, AttributeError, OSError, TypeError, ValueError, C.ArgumentError):
            return False

    def close(self):
        if self._closed is None:
            self._closed = image._close(self._k, self._selected.handles)
            if not self._closed:
                from desktop.scheduling.local_manual_priority import _NATIVE_CLEANUP_UNCONFIRMED

                _NATIVE_CLEANUP_UNCONFIRMED.set()
        return self._closed


def observe_selected_application(handle, row, identity):
    """Observe and close an executable proof; caller pins the selected handle."""
    from desktop.scheduling import local_manual_priority as manual

    try:
        native = manual._Native()
        caller = native.caller()
        if caller is None or native.identity(handle, row) != identity:
            return None
        path = native.eligible(handle, caller, identity[0])
        if path is None:
            return None
        selected = ApplicationImage(native, handle, path)
        try:
            ok = (native.caller() == caller and native.identity(handle, row) == identity
                  and native.eligible(handle, caller, identity[0]) == path and selected.verify(handle))
        finally:
            closed = selected.close()
        return (selected.fingerprint, path) if ok and closed else None
    except (image._Rejected, AttributeError, OSError, TypeError, ValueError, C.ArgumentError):
        return None

# Imported only after the native manual writer module defines its base.
from desktop.scheduling import local_manual_priority as _manual


class PinnedWriter(_manual._HeldWriter):
    """Existing writer with an optional exact application image lease."""

    def __init__(self, *args, application=None):
        super().__init__(*args)
        self._bound_image = application
        self._image_closed = True

    def _image_live(self):
        return self._bound_image is None or self._bound_image.verify(self._handle)

    def still_same(self):
        h = self._handle
        return (h is not None and self.native.identity(h, self._row) == self._identity
                and self.native.caller() == self._caller)

    def observe(self):
        return super().observe() if self._handle is not None and self._image_live() else None

    def close(self):
        application, self._bound_image = self._bound_image, None
        if application is not None:
            self._image_closed = False
            try:
                self._image_closed = application.close() is True
            finally:
                if not self._image_closed:
                    _manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                process_closed = super().close()
        else:
            process_closed = super().close()
        return process_closed and self._image_closed
