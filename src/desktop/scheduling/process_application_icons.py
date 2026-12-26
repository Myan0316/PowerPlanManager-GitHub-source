"""Bounded PNG icons for current, verified ordinary local process applications.

No frontend paths, no executable loading/launch, no shell handlers or network.
ExtractIconExW reads icon resources from the already-pinned fixed-local EXE.
Resource conversion and cleanup are separately testable without Windows.
"""
import base64
from collections import OrderedDict
from contextlib import contextmanager
import ctypes as C
import ntpath
import re
import struct
from threading import Lock
import zlib

from core.scheduling.process_metrics import (
    FILETIME, _ft_to_int, _WindowsMetrics, PROCESS_QUERY_AND_WAIT,
)
from desktop.rules.rule_path_binding import PinnedLocalExecutable, _CLEANUP_UNKNOWN as _PIN_CLEANUP
from desktop.scheduling.local_initial_affinity_image import _Rejected, _CleanupUnconfirmed as _ImageCleanup
from desktop.scheduling.process_instance_observation import ProcessInstanceObserver

_SIZE = 32  # fixed raster, independent of renderer/device DPI request
_MAX_BATCH = 8
_CACHE_LIMIT = 128
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_PREFIX = "data:image/png;base64,"
_FAILURE = (AttributeError, OSError, RuntimeError, TypeError, ValueError, _Rejected, C.ArgumentError)
_P, _U32, _I32 = C.c_void_p, C.c_uint32, C.c_int32


class _CleanupUnconfirmed(OSError):
    pass


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png_from_backgrounds(black, white):
    """Recover alpha from premultiplied BGR compositing on two backgrounds."""
    if len(black) != _SIZE * _SIZE * 4 or len(white) != len(black):
        raise ValueError("invalid image length")
    rows = bytearray()
    for y in range(_SIZE):
        rows.append(0)
        for x in range(_SIZE):
            i = (y * _SIZE + x) * 4
            bgr = black[i:i + 3]
            diffs = [white[i + k] - bgr[k] for k in range(3)]
            # Legacy XOR/inverse icons do not describe a stable alpha image.
            if min(diffs) < 0 or max(diffs) - min(diffs) > 2:
                raise ValueError("unsupported icon composition")
            alpha = 255 - round(sum(diffs) / 3)
            if alpha == 0:
                rows.extend((0, 0, 0, 0))
            else:
                rows.extend(tuple(min(255, round(c * 255 / alpha)) for c in reversed(bgr)) + (alpha,))
    data = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", _SIZE, _SIZE, 8, 6, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b""))
    if len(data) > 8192:
        raise ValueError("icon oversized")
    return _PREFIX + base64.b64encode(data).decode("ascii")


def _bind(lib, name, result, *args):
    proc = getattr(lib, name)
    proc.argtypes, proc.restype = args, result
    return proc


class _IconResources:
    def __init__(self):
        shell = C.WinDLL("shell32.dll", winmode=0x800)
        user = C.WinDLL("user32.dll", winmode=0x800)
        gdi = C.WinDLL("gdi32.dll", winmode=0x800)
        self.extract = _bind(shell, "ExtractIconExW", _U32, C.c_wchar_p, _I32, C.POINTER(_P),
                             C.POINTER(_P), _U32)
        self.destroy = _bind(user, "DestroyIcon", _I32, _P)
        self.draw = _bind(user, "DrawIconEx", _I32, _P, _I32, _I32, _P, _I32, _I32, _U32, _P, _U32)
        self.create_dc = _bind(gdi, "CreateCompatibleDC", _P, _P)
        self.delete_dc = _bind(gdi, "DeleteDC", _I32, _P)
        self.create_dib = _bind(gdi, "CreateDIBSection", _P, _P, _P, _U32, C.POINTER(_P), _P, _U32)
        self.select = _bind(gdi, "SelectObject", _P, _P, _P)
        self.delete = _bind(gdi, "DeleteObject", _I32, _P)
        self.flush = _bind(gdi, "GdiFlush", _I32)

    def render(self, path):
        icon = _P()
        try:
            count = self.extract(path, 0, C.byref(icon), None, 1)
            if count != 1 or not icon.value:
                raise ValueError("icon unavailable")
            return self._raster(icon)
        finally:
            if icon.value:
                try:
                    closed = self.destroy(icon) == 1
                except Exception:
                    closed = False
                if not closed:
                    raise _CleanupUnconfirmed("icon cleanup unconfirmed")

    def _raster(self, icon):
        dc = self.create_dc(None)
        if not dc:
            raise OSError("icon raster unavailable")
        bitmap = old = None
        bits = _P()
        try:
            info = C.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, _SIZE, -_SIZE,
                                                       1, 32, 0, 0, 0, 0, 0, 0))
            bitmap = self.create_dib(dc, info, 0, C.byref(bits), None, 0)
            if not bitmap or not bits.value:
                raise OSError("icon bitmap unavailable")
            selected = self.select(dc, bitmap)
            if not selected or selected == _P(-1).value:
                raise OSError("icon bitmap selection unavailable")
            old = selected
            backgrounds = []
            for fill in (0, 255):
                C.memset(bits, fill, _SIZE * _SIZE * 4)
                if self.draw(dc, 0, 0, icon, _SIZE, _SIZE, 0, None, 3) != 1 or self.flush() != 1:
                    raise OSError("icon raster unavailable")
                backgrounds.append(C.string_at(bits, _SIZE * _SIZE * 4))
            return _png_from_backgrounds(*backgrounds)
        finally:
            # Continue each independent cleanup even if an earlier one fails.
            closed = True
            for operation, args in ((self.select, (dc, old)) if old else (None, ()),
                                    (self.delete, (bitmap,)) if bitmap else (None, ()),
                                    (self.delete_dc, (dc,))):
                if operation:
                    try:
                        result = operation(*args)
                        closed = bool(result and result != _P(-1).value) and closed
                    except Exception:
                        closed = False
            if not closed:
                raise _CleanupUnconfirmed("icon raster cleanup unconfirmed")


class _Native:
    def __init__(self):
        self.api = _WindowsMetrics()
        self.observer = ProcessInstanceObserver()
        self.resources = _IconResources()

    def _creation(self, handle, pid):
        if self.api.pid(handle) != pid or self.api.wait(handle, 0) != 0x102:
            return None
        values = [FILETIME() for _ in range(4)]
        if not self.api.times(handle, *(C.byref(value) for value in values)):
            return None
        created = _ft_to_int(values[0])
        return created if created > 0 and self.api.wait(handle, 0) == 0x102 else None

    def _same(self, handle, expected):
        return (self.observer.valid()
                and self._creation(handle, expected.pid) == expected.creation
                and self.observer.target(handle, expected.pid, ntpath.basename(expected.application.path))
                    == expected.application
                and self._creation(handle, expected.pid) == expected.creation)

    @contextmanager
    def hold(self, expected):
        handle = self.api.open(PROCESS_QUERY_AND_WAIT, False, expected.pid)
        if not handle:
            raise ValueError("instance unavailable")
        image = None
        try:
            if not self._same(handle, expected):
                raise ValueError("instance unavailable")
            image = PinnedLocalExecutable(self.observer._apis.kernel, expected.application.path)
            def verify():
                return self._same(handle, expected) and image.matches_process(handle)
            if not verify():
                raise ValueError("application unavailable")
            yield image.fingerprint, lambda: self.resources.render(image.path), verify
        finally:
            closed = True
            try:
                if image is not None:
                    closed = image.close() is True
            except Exception:
                closed = False
            finally:
                try:
                    closed = bool(self.api.close(handle)) and closed
                except Exception:
                    closed = False
            if not closed:
                raise _CleanupUnconfirmed("application handle cleanup unconfirmed")


class ProcessApplicationIcons:
    """Serial bounded icon batches; verified file version keys only, never paths in replies."""
    def __init__(self, *, native=_Native):
        self._native = native
        self._lock = Lock()
        self._cache = OrderedDict()
        self._cleanup_unknown = False

    def get(self, targets, *, sampler, allowed):
        if (type(targets) is not list or not 1 <= len(targets) <= _MAX_BATCH
                or any(type(row) is not dict or set(row) != {"application_key","operation_token","snapshot_version"}
                       or type(row["application_key"]) is not str or not _HEX64.fullmatch(row["application_key"])
                       or any(type(row[k]) is not str or not _HEX32.fullmatch(row[k])
                              for k in ("operation_token", "snapshot_version")) for row in targets)
                or len({row["application_key"] for row in targets}) != len(targets)):
            return {"status": "invalid", "icons": []}
        if sampler is None or allowed() is not True:
            return {"status": "unavailable", "icons": []}
        if not self._lock.acquire(blocking=False):
            return {"status": "busy", "icons": []}
        try:
            if self._cleanup_unknown or _PIN_CLEANUP.is_set():
                return {"status": "unavailable", "icons": []}
            icons = []
            port = None
            for target in targets:
                if allowed() is not True:
                    return {"status": "unavailable", "icons": []}
                key = target["application_key"]
                response = {"application_key": key, "status": "unavailable", "data_uri": None}
                icons.append(response)
                ref = target["operation_token"], target["snapshot_version"]
                identity = sampler._observed_instance(*ref)
                if identity is None or sampler._application_key(identity.application) != key:
                    continue
                try:
                    if port is None:
                        port = self._native()
                    with port.hold(identity) as (fingerprint, render, verify):
                        cache_key = (key, fingerprint)
                        icon = self._cache.get(cache_key)
                        if icon is None:
                            icon = render()
                        if (not isinstance(icon, str) or len(icon) > 11000 or not icon.startswith(_PREFIX)
                                or not verify() or sampler._observed_instance(*ref) != identity
                                or allowed() is not True):
                            continue
                    # Cleanup may itself take time. A lost instance or scope
                    # while handles close must not publish/cache its image.
                    if allowed() is not True or sampler._observed_instance(*ref) != identity:
                        continue
                    self._cache[cache_key] = icon
                    self._cache.move_to_end(cache_key)
                    while len(self._cache) > _CACHE_LIMIT:
                        self._cache.popitem(last=False)
                    response.update(status="available", data_uri=icon)
                except (_CleanupUnconfirmed, _ImageCleanup):
                    self._cleanup_unknown = True
                    self._cache.clear()
                    return {"status": "unavailable", "icons": []}
                except _FAILURE:
                    if _PIN_CLEANUP.is_set():
                        self._cleanup_unknown = True
                        self._cache.clear()
                        return {"status": "unavailable", "icons": []}
                    continue
            return {"status": "ready", "icons": icons} if allowed() is True else {"status": "unavailable", "icons": []}
        finally:
            self._lock.release()
