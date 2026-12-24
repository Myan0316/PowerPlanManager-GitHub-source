"""Private native input to saved rule conditions; never focuses a window.

Only a foreground executable that a saved rule explicitly names needs an
extra read-only process query. Titles, document URLs and paths are neither
exposed nor retained. Window, process and supply observations are sequential,
not a Windows-wide transaction; callers must take a fresh sample before writes.
"""
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
from contextlib import contextmanager
import ntpath
from threading import Lock

from core.common.app_settings import validate_process_name
from core.platform import system_power
from core.rules.rule_conditions import ConditionSnapshot, observe_supply, saved_conditions
from core.scheduling import processes


@dataclass(frozen=True)
class RuleObservation:
    rows: tuple | None
    conditions: ConditionSnapshot | None
    focused_instance: tuple | None = None
    path_signature: tuple | None = None


def process_rows(names):
    if type(names) is not set or any(type(name) is not str or not name for name in names):
        raise ValueError("Complete process-name observation unavailable.")
    return tuple({"name": name} for name in sorted(names))


class _Foreground:
    def __init__(self):
        user = ctypes.WinDLL("user32.dll", winmode=0x800, use_last_error=True)
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        handle, word, times = w.HANDLE, w.DWORD, ctypes.POINTER(w.FILETIME)

        def bind(dll, name, result, *args):
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = args, result
            return fn

        self.window = bind(user, "GetForegroundWindow", w.HWND)
        self.owner = bind(user, "GetWindowThreadProcessId", word, w.HWND, ctypes.POINTER(word))
        self.open = bind(kernel, "OpenProcess", handle, word, w.BOOL, word)
        self.close = bind(kernel, "CloseHandle", w.BOOL, handle)
        self.pid = bind(kernel, "GetProcessId", word, handle)
        self.wait = bind(kernel, "WaitForSingleObject", word, handle, word)
        self.times = bind(kernel, "GetProcessTimes", w.BOOL, handle, times, times, times, times)
        self.image = bind(kernel, "QueryFullProcessImageNameW", w.BOOL, handle, word,
                          w.LPWSTR, ctypes.POINTER(word))

    def current(self):
        hwnd = self.window()
        if not hwnd:
            return None
        pid = w.DWORD()
        thread = self.owner(hwnd, ctypes.byref(pid))
        return (hwnd, thread, pid.value) if thread and pid.value else None

    def identify(self, handle, window, expected):
        if self.pid(handle) != window[2] or self.wait(handle, 0) != 0x102:
            return None
        times = [w.FILETIME() for _ in range(4)]
        if not self.times(handle, *(ctypes.byref(value) for value in times)):
            return None
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        image = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(image))
        if (not created or not self.image(handle, 0, image, ctypes.byref(size))
                or not 0 < size.value < len(image) or ntpath.basename(image.value).lower() != expected):
            return None
        if self.current() != window or self.wait(handle, 0) != 0x102:
            return None
        return (*window, created)


class RuleConditionReader:
    """Capture the condition and application rows from the same bounded poll."""

    def __init__(self, native=_Foreground):
        self._native = native
        self._lock = Lock()
        self._cleanup_unconfirmed = False

    def _front(self, watched):
        api = self._native()
        before = api.current()
        pids = processes._snapshot()
        names = process_rows(set(pids.values()))
        if before is None or api.current() != before or before[2] not in pids:
            return names, "unknown", None, None
        name = pids[before[2]]
        if name not in watched:
            return names, "other", None, None
        # Existing filename matches are intentionally distinct from exact
        # path matching. Only query this single foreground candidate, never
        # open unrelated processes or use a process's memory.
        name = validate_process_name(name)
        handle = api.open(0x1000 | 0x100000, False, before[2])
        if not handle:
            return names, "unknown", None, None
        try:
            instance = api.identify(handle, before, name)
        finally:
            # A close that cannot be proved is not a valid condition, and no
            # further handles are opened for this reader after that failure.
            try:
                closed = bool(api.close(handle))
            except Exception:
                closed = False
            if not closed:
                self._cleanup_unconfirmed = True
                raise OSError("Foreground observation handle closure was not confirmed.")
        return ((names, "app", name, instance) if instance is not None
                else (names, "unknown", None, None))

    def read(self, rules, scan=None):
        if any(match.path is not None for rule in rules for match in rule.matches):
            try:
                with self.hold_paths(rules) as (sample, _):
                    return sample
            except Exception:
                # Exact-path uncertainty must never fall back to basename.
                return RuleObservation(None, ConditionSnapshot())
        conditions = saved_conditions(rules)
        scan = scan or (lambda: process_rows(processes.process_names()))
        needs_supply = any(rule.power != "any" for rule in conditions.values())
        watched = {match.name for rule in rules if rule.condition is not None
                   and rule.condition.app_match == "foreground" for match in rule.matches}
        if not self._lock.acquire(blocking=False):
            return RuleObservation(None, ConditionSnapshot())
        try:
            if self._cleanup_unconfirmed:
                return RuleObservation(None, ConditionSnapshot())
            before = observe_supply(system_power.read()) if needs_supply else None
            front, name, instance = "unknown", None, None
            try:
                if watched:
                    rows, front, name, instance = self._front(watched)
                else:
                    rows = scan()
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError, ctypes.ArgumentError):
                # A failed native call is not a confirmed absence.
                rows = None
            if needs_supply:
                after = observe_supply(system_power.read())
                source, battery = ((after.source, after.battery_present) if before == after else (None, None))
            else:
                source, battery = None, None
            evidence = ConditionSnapshot(front, name, source, battery) if conditions else None
            return RuleObservation(rows, evidence, instance)
        finally:
            self._lock.release()

    @contextmanager
    def hold_paths(self, rules):
        """Native exact evidence and held process/image leases for final dispatch."""
        from desktop.rules.rule_path_observation import hold_exact_inputs

        if not self._lock.acquire(blocking=False):
            raise ValueError("Rule path observation is busy.")
        try:
            if self._cleanup_unconfirmed:
                raise ValueError("Foreground observation cleanup is unconfirmed.")
            with hold_exact_inputs(rules, self._native()) as value:
                yield value
        finally:
            self._lock.release()


# A read-only preview has its own independent latch and never gains writer
# authority. Reopening a preview does not forget an unconfirmed native close.
preview_observer = RuleConditionReader()
