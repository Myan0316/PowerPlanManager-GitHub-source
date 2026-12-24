"""One UI and rule engine per user, logon session and data directory."""
import ctypes
from ctypes import wintypes
import hashlib
import os
import threading

from core.platform import elevation
from core.common import paths


class Instance:
    def __init__(self, login=False):
        self.login = login
        self.primary = False
        self._thread = None
        self._stop = threading.Event()
        self._kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        self._kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL,
                                              wintypes.LPCWSTR]
        self._kernel.CreateEventW.restype = wintypes.HANDLE
        self._kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel.SetEvent.restype = wintypes.BOOL
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.WaitForSingleObject.restype = wintypes.DWORD

    def __enter__(self):
        identity = elevation.current_identity()
        profile = os.path.normcase(str(paths.data_directory().resolve()))
        key = f'{identity["sid"]}/{identity["session"]}/{profile}'
        name = "Local\\PowerPlanManager-" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        # The auto-reset event is both the atomic ownership marker and an
        # activation signal. It carries no arguments or executable actions.
        ctypes.set_last_error(0)
        self.handle = self._kernel.CreateEventW(None, False, False, name)
        code = ctypes.get_last_error()
        if not self.handle:
            raise ctypes.WinError(code)
        self.primary = code != 183  # ERROR_ALREADY_EXISTS
        if not self.primary and not self.login and not self._kernel.SetEvent(self.handle):
            error = ctypes.WinError(ctypes.get_last_error())
            elevation.close_handle(self.handle)
            raise error
        return self

    def listen(self, show):
        if not self.primary or self._thread:
            return

        def receive():
            while self._kernel.WaitForSingleObject(self.handle, 0xFFFFFFFF) == 0:
                if self._stop.is_set():
                    return
                show()

        self._thread = threading.Thread(target=receive, name="WindowActivation", daemon=True)
        self._thread.start()

    def __exit__(self, *_):
        if self._thread:
            self._stop.set()
            self._kernel.SetEvent(self.handle)
            self._thread.join(2)
        elevation.close_handle(self.handle)

