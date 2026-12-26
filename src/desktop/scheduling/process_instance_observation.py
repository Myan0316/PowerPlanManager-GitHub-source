"""Local read-only process evidence for the process workbench.

Reuse ordinary admission and same-handle process-image checks. This does not
grant write capability, pin an executable or provide a persistent rule identity.
"""
import ctypes as C
import ntpath
from types import SimpleNamespace

from core.scheduling.process_metrics import ApplicationObservation
from desktop.rules import rule_profile_win_token as token
from desktop.rules.rule_path_binding import ordinary_caller
from desktop.rules.rule_path_observation import _Eligibility


class ProcessInstanceObserver:
    def __init__(self):
        self._apis = token._windows_apis()
        self._caller = ordinary_caller(self._apis)
        if self._caller is not None:
            image = self._apis.kernel.QueryFullProcessImageNameW
            image.argtypes = [C.c_void_p, C.c_uint32, C.c_wchar_p, C.POINTER(C.c_uint32)]
            image.restype = C.c_int32
            self._eligibility = _Eligibility(self._apis, SimpleNamespace(image=image))

    def valid(self):
        return self._caller is not None and ordinary_caller(self._apis) == self._caller

    def target(self, handle, pid, name):
        if self._caller is None:
            return None
        try:
            path = self._eligibility.path(handle, self._caller, pid)
            if path is not None and ntpath.basename(path).lower() == name.lower():
                return ApplicationObservation(ntpath.normcase(path), self._caller.sid, self._caller.session)
        except (token._Rejected, OSError, AttributeError, ValueError, C.ArgumentError):
            return None
        return None
