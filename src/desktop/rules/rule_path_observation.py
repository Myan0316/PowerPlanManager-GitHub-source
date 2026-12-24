"""Bounded, held evidence for exact-path rules; no process or plan writes."""
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as w
import ntpath

from core.platform import system_power
from core.rules.rule_conditions import ConditionSnapshot, observe_supply, saved_conditions
from core.scheduling import processes
from desktop.platform.ordinary_process_identity import eligible_path
from desktop.rules import rule_profile_win_token as token
from desktop.rules.rule_path_binding import (
    PinnedLocalExecutable, ordinary_caller, _CLEANUP_UNKNOWN, _FAILURE,
)

_LIMIT = 32


def _require(value):
    if not value:
        raise ValueError("Relevant exact-path process evidence is unavailable.")


def _creation(api, handle, pid):
    _require(api.pid(handle) == pid and api.wait(handle, 0) == 0x102)
    times = [w.FILETIME() for _ in range(4)]
    _require(api.times(handle, *(C.byref(t) for t in times)))
    created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    _require(created > 0 and api.wait(handle, 0) == 0x102)
    return created


class _Eligibility:
    def __init__(self, apis, foreground):
        self.apis, self.foreground = apis, foreground
        k, word, integer, handle = apis.kernel, C.c_uint32, C.c_int32, C.c_void_p

        def bind(name, result, *args):
            fn = getattr(k, name)
            fn.restype, fn.argtypes = result, args
            return fn

        self.critical = bind("IsProcessCritical", integer, handle, C.POINTER(integer))
        self.information = bind("GetProcessInformation", integer, handle, integer, handle, word)
        self.system = bind("GetSystemWindowsDirectoryW", word, C.c_wchar_p, word)
        self.drive = bind("GetDriveTypeW", word, C.c_wchar_p)

    def path(self, handle, caller, pid):
        return eligible_path(self.apis, handle, caller, pid, read_critical=self.critical,
                             information=self.information, read_system=self.system, drive=self.drive,
                             process_image=self.foreground.image)


def _close(api, handle):
    try:
        closed = bool(api.close(handle))
    except Exception:
        closed = False
    if not closed:
        _CLEANUP_UNKNOWN.set()
        raise OSError("Relevant process handle closure was not confirmed.")


def _close_image(image):
    if not image.close():
        raise OSError("Relevant executable handle closure was not confirmed.")


@contextmanager
def hold_exact_inputs(rules, api):
    """Hold relevant normal-user process and file identities until caller exits."""
    from desktop.rules.rule_observations import RuleObservation

    _require(not _CLEANUP_UNKNOWN.is_set())
    conditions = saved_conditions(rules)
    needs_supply = any(value.power != "any" for value in conditions.values())
    focus_names = {m.name for r in rules if r.condition and r.condition.app_match == "foreground" for m in r.matches}
    paths = {}
    for rule in rules:
        for match in rule.matches:
            if match.path is not None:
                _require(match.binding is not None and
                         (match.path not in paths or paths[match.path] == match.binding))
                paths[match.path] = match.binding
    _require(0 < len(paths) <= 16)
    names = {ntpath.basename(path) for path in paths}
    all_watched = {match.name for rule in rules for match in rule.matches}
    apis = token._windows_apis()
    caller = ordinary_caller(apis)
    _require(caller is not None)
    eligibility = _Eligibility(apis, api)
    before = observe_supply(system_power.read()) if needs_supply else None
    front = api.current() if focus_names else None
    pids = processes._snapshot()
    relevant = {pid: name for pid, name in pids.items() if name in names}
    _require(len(relevant) <= _LIMIT)
    rows = [{"name": name} for name in sorted(set(pids.values()) - names)]
    held, signatures = {}, []

    with ExitStack() as stack:
        for pid, name in sorted(relevant.items()):
            handle = api.open(0x1000 | 0x100000, False, pid)
            _require(handle)
            stack.callback(_close, api, handle)
            created = _creation(api, handle, pid)
            path = eligibility.path(handle, caller, pid)
            _require(type(path) is str and ntpath.basename(path).lower() == name)
            image = PinnedLocalExecutable(apis.kernel, path)
            stack.callback(_close_image, image)
            normalized = ntpath.normcase(path)
            _require(image.matches_process(handle))
            if normalized in paths:
                _require(paths[normalized] == (image.path, image.fingerprint))
            held[pid] = (handle, created, path, image)
            signatures.append((pid, created, normalized, image.fingerprint))
            rows.append({"name": name, "path": normalized})

        focused, focus_path, instance, focus_handle = None, None, None, None
        state = "unknown"
        if focus_names:
            _require(front is not None and pids.get(front[2]) is not None and api.current() == front)
            name = pids[front[2]]
            if name not in focus_names:
                state = "other"
            else:
                if front[2] in held:
                    handle, created, path, _ = held[front[2]]
                    focus_path = ntpath.normcase(path)
                else:
                    handle = api.open(0x1000 | 0x100000, False, front[2])
                    _require(handle)
                    stack.callback(_close, api, handle)
                    created = _creation(api, handle, front[2])
                instance = api.identify(handle, front, name)
                _require(instance == (*front, created))
                focus_handle = handle
                focused, state = name, "app"

        # A second supply sample must agree with the first. Capture a fixed
        # view of all watched name members after holding any selected PIDs.
        after = observe_supply(system_power.read()) if needs_supply else None
        _require(before == after)
        relevant_names = frozenset(name for name in pids.values() if name in all_watched)

        def verify():
            _require(ordinary_caller(apis) == caller)
            for pid, (handle, created, path, image) in held.items():
                _require(_creation(api, handle, pid) == created
                         and eligibility.path(handle, caller, pid) == path
                         and image.matches_process(handle))
            latest = processes._snapshot()
            _require({pid:name for pid, name in latest.items() if name in names} == relevant
                     and frozenset(name for name in latest.values() if name in all_watched) == relevant_names)
            if focus_names:
                _require(api.current() == front)
                if instance is not None:
                    _require(api.identify(focus_handle, front, focused) == instance)
            if needs_supply:
                _require(observe_supply(system_power.read()) == after)
            if focus_names:
                _require(api.current() == front)
            if focus_handle is not None:
                _require(api.wait(focus_handle, 0) == 0x102)
            # No external process or file write is made; these observations
            # are not an atomic OS CAS. All relevant handles remain held.
            _require(all(api.wait(item[0], 0) == 0x102 for item in held.values()))
            return True

        verify()
        evidence = (ConditionSnapshot(state, focused, after.source if after else None,
                                      after.battery_present if after else None, focus_path)
                    if conditions else None)
        yield RuleObservation(tuple(rows), evidence, instance, tuple(signatures)), verify
