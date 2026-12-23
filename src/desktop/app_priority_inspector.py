"""Local, on-demand process priority observation for visible applications."""

import ctypes
from ctypes import wintypes
from itertools import islice
import ntpath
from threading import Lock, Timer
from time import monotonic
from uuid import uuid4

from core import processes


LIMIT = 32
_TICKET_LIMIT = 16
_TICKET_LIFETIME = 15
_QUERY_AND_WAIT = 0x1000 | 0x100000  # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
_PRIORITIES = {0x40: "idle", 0x4000: "below_normal", 0x20: "normal",
               0x8000: "above_normal", 0x80: "high", 0x100: "realtime"}
_UNKNOWN = {"status": "unavailable"}


class _Windows:
    def __init__(self):
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        user = ctypes.WinDLL("user32.dll", winmode=0x800, use_last_error=True)
        handle, word = wintypes.HANDLE, wintypes.DWORD
        timeptr = ctypes.POINTER(wintypes.FILETIME)

        def bind(library, name, arguments, result):
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result
            return function

        self.open = bind(kernel, "OpenProcess", [word, wintypes.BOOL, word], handle)
        self.close = bind(kernel, "CloseHandle", [handle], wintypes.BOOL)
        self.wait = bind(kernel, "WaitForSingleObject", [handle, word], word)
        self.pid = bind(kernel, "GetProcessId", [handle], word)
        self.times = bind(kernel, "GetProcessTimes", [handle, timeptr, timeptr, timeptr, timeptr], wintypes.BOOL)
        self.image = bind(kernel, "QueryFullProcessImageNameW", [handle, word, wintypes.LPWSTR,
                                                                ctypes.POINTER(word)], wintypes.BOOL)
        self.priority = bind(kernel, "GetPriorityClass", [handle], word)
        self.window_owner = bind(user, "GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(word)], word)
        self.visible = bind(user, "IsWindowVisible", [wintypes.HWND], wintypes.BOOL)

    def identity(self, handle, row):
        hwnd, thread, pid, name, _ = row
        owner = wintypes.DWORD()
        if (self.wait(handle, 0) != 0x102 or self.pid(handle) != pid or not self.visible(hwnd)
                or self.window_owner(hwnd, ctypes.byref(owner)) != thread or owner.value != pid):
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.times(handle, *(ctypes.byref(t) for t in times)):
            return None
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if not created or not self.image(handle, 0, image, ctypes.byref(size)):
            return None
        if ntpath.basename(image.value).lower() != name or self.wait(handle, 0) != 0x102:
            return None
        return pid, created


class PriorityInspector:
    """Keeps bounded handles for a short local view, never reopens on selection."""

    def __init__(self, *, native=_Windows, enumerate_windows=processes._desktop_windows, clock=monotonic,
                 make_timer=Timer):
        self._native = native
        self._enumerate = enumerate_windows
        self._clock = clock
        self._make_timer = make_timer
        self._lock = Lock()
        self._view = None
        self._timer = None
        self._rows = []
        self._tickets = {}
        self._issued = self._admitted = 0
        self._cleanup_unknown = 0

    def _unavailable(self):
        return {**_UNKNOWN, "reason": "cleanup_unconfirmed"} if self._cleanup_unknown else dict(_UNKNOWN)

    def _release(self, api, handle):
        if not handle:
            return
        try:
            closed = api.close(handle)
        except Exception:
            closed = False
        if not closed:
            # Do not reuse or retry a numeric handle whose close is uncertain;
            # record the unresolved release and prevent any new acquisitions.
            self._cleanup_unknown += 1

    def _clear(self):
        rows, self._rows = self._rows, []
        self._view = None
        timer, self._timer = self._timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass  # a stale callback is still scoped to its own token
        for api, handle, _, _ in rows:
            self._release(api, handle)

    def close(self, view=None):
        with self._lock:
            if view is None:
                self._tickets.clear()
            if view is None or (type(view) is str and self._view and view == self._view[0]):
                self._clear()
            return self._unavailable() if self._cleanup_unknown else {"status": "closed"}

    def prepare(self, *, allowed=lambda: True):
        with self._lock:
            if not allowed() or self._cleanup_unknown:
                return self._unavailable()
            now = self._clock()
            self._tickets = {token: (sequence, deadline) for token, (sequence, deadline) in self._tickets.items()
                             if deadline > now and sequence > self._admitted}
            if len(self._tickets) >= _TICKET_LIMIT:
                return dict(_UNKNOWN)
            self._issued += 1
            token = uuid4().hex
            self._tickets[token] = (self._issued, now + _TICKET_LIFETIME)
            return {"status": "ready", "ticket": token}

    def cancel(self, ticket):
        with self._lock:
            if type(ticket) is str:
                self._tickets.pop(ticket, None)

    def refresh(self, ticket, *, allowed=lambda: True, scope=None):
        with self._lock:
            permit = self._tickets.pop(ticket, None) if type(ticket) is str else None
            if (not allowed() or self._cleanup_unknown or permit is None
                    or permit[0] <= self._admitted or self._clock() >= permit[1]):
                return self._unavailable()
            self._admitted = permit[0]
            self._clear()
            if self._cleanup_unknown:
                return self._unavailable()
            try:
                api = self._native()
                choices = []
                for row in islice(self._enumerate(limit=LIMIT, strict=True), LIMIT):
                    _, _, pid, name, title = row
                    handle = api.open(_QUERY_AND_WAIT, False, pid)
                    try:
                        identity = api.identity(handle, row) if handle else None
                        choices.append({"index": len(self._rows), "name": name, "title": title,
                                        "readable": identity is not None})
                        if handle and identity is None:
                            self._release(api, handle)
                            handle = None
                        self._rows.append((api, handle, row, identity))
                    except Exception:
                        self._release(api, handle)
                        raise
                    if self._cleanup_unknown:
                        self._clear()
                        return self._unavailable()
                view = uuid4().hex
                if not allowed():
                    self._clear()
                    return dict(_UNKNOWN)
                self._view = (view, self._clock() + 60, scope)
                timer = self._make_timer(60, self.close, args=(view,))
                self._timer = timer
                timer.daemon = True
                timer.start()
                return {"status": "ready", "view": view, "choices": choices, "limit": LIMIT}
            except Exception:
                self._clear()
                return self._unavailable()

    def observe(self, view, index, *, scope=None, allowed=lambda: True):
        def priority(api, handle):
            value = _PRIORITIES.get(api.priority(handle))
            return {"status": "available", "priority": value} if value else None

        return self._observe(view, index, priority, scope=scope, allowed=allowed)

    def observe_cpu_sets(self, view, index, *, scope=None, allowed=lambda: True):
        from core.process_default_cpu_sets import observe_defaults

        return self._observe(view, index, lambda _api, handle: observe_defaults(handle),
                             scope=scope, allowed=allowed)

    def _observe(self, view, index, read, *, scope=None, allowed=lambda: True):
        with self._lock:
            if self._cleanup_unknown:
                return self._unavailable()
            if (not allowed() or not self._view or type(view) is not str or view != self._view[0]
                    or (scope is not None and scope is not self._view[2])):
                return dict(_UNKNOWN)
            if self._clock() >= self._view[1]:
                self._clear()
                return self._unavailable()
            if type(index) is not int or not 0 <= index < len(self._rows):
                return dict(_UNKNOWN)
            api, handle, row, identity = self._rows[index]
            if not identity:
                return dict(_UNKNOWN)
            try:
                if api.identity(handle, row) != identity:
                    result = None
                else:
                    result = read(api, handle)
                    if api.identity(handle, row) != identity:
                        result = None
            except (OSError, AttributeError, ValueError):
                result = None
            if self._clock() >= self._view[1]:
                self._clear()
                return self._unavailable()
            if result is not None:
                return result if allowed() else self._unavailable()
            self._rows[index] = (api, None, row, None)
            self._release(api, handle)
            if self._cleanup_unknown:
                self._clear()
            return self._unavailable()
