"""Unexposed manual Normal→Below Normal→Normal transaction on one held process.

The real writer checks immediately before setting and reads back afterward.
SetPriorityClass is not compare-and-set: a concurrent external change can
race this check. This path does not implement or replace the stricter
RetainedPriorityPort. There is no automatic restore, retry, PID route or UI
caller; release remains gated pending ordinary Windows validation.
"""

from contextlib import nullcontext
import ctypes as C
from math import isfinite
import ntpath
from threading import Event, Lock, Timer
from time import monotonic

from core.scheduling.process_priority import Priority, ProcessIdentity
from desktop.scheduling.app_priority_inspector import _Windows as _ReadWindows
from desktop.scheduling import local_initial_affinity_token as admission
from desktop.rules import rule_profile_win_interactive as interactive
from desktop.rules import rule_profile_win_token as token

_ENABLE_MANUAL_PRIORITY = False
_NATIVE_ROUND = Lock()
_NATIVE_CLEANUP_UNCONFIRMED = Event()
_U32, _I32, _P, _W = C.c_uint32, C.c_int32, C.c_void_p, C.c_wchar_p
_PRIORITY = {Priority.NORMAL: 0x20, Priority.BELOW_NORMAL: 0x4000}
_FROM_CLASS = {value: key for key, value in _PRIORITY.items()}
_WRITE_ACCESS = 0x100000 | 0x1000 | 0x0200  # synchronize, query-limited, set-information
_ROUND_SECONDS = 60


def _owned(handle):
    return type(handle) is int and 0 < handle < _P(-16).value


class _ManualRound:
    """At most one manual apply and one separately confirmed manual restore."""

    def __init__(self, port, allowed, *, clock=monotonic, timer=Timer,
                 original=Priority.NORMAL, applied=Priority.BELOW_NORMAL, apply_guard=None,
                 apply_decision=None, restore_guard=None, lifetime=_ROUND_SECONDS, final_identity=False,
                 final_observe=False, apply_final_check=None):
        self._port, self._allowed, self._clock = port, allowed, clock
        self._original, self._applied = original, applied
        self._apply_guard, self._restore_guard = apply_guard or nullcontext, restore_guard or nullcontext
        self._apply_decision, self._lifetime = apply_decision, lifetime
        self._final_identity, self._final_observe = final_identity, final_observe
        self._apply_final_check = apply_final_check
        self._lock = Lock()
        self._phase = "apply"
        self._busy = False
        self._released = False
        self._opened = clock()
        if not isfinite(self._opened):
            raise ValueError("invalid manual priority clock")
        self._timer = timer(lifetime, self.close)
        self._timer.daemon = True
        self._timer.start()

    def _close(self):
        # Caller holds the lock. The timer and manual close are release-only.
        if self._phase == "closed":
            return self._released
        self._phase = "closed"
        try:
            self._timer.cancel()
        except Exception:
            pass  # A late timer is read/close-only and cannot reopen the round.
        try:
            self._released = self._port.close() is True
        except Exception:
            self._released = False
        return self._released

    def close(self):
        with self._lock:
            return self._close()

    def _live(self):
        # Scope checking can block on the native owner. Sample the monotonic
        # clock *after* it returns, including just before either dispatch.
        if self._allowed() is not True:
            return False
        now = self._clock()
        return isfinite(now) and self._opened <= now < self._opened + self._lifetime

    def _ending(self, status, *, dispatched=False):
        if self._close():
            return status
        return "write_cleanup_unconfirmed" if dispatched else "cleanup_unconfirmed"

    def _operate(self, phase):
        expected, wanted = ((self._original, self._applied) if phase == "apply"
                            else (self._applied, self._original))
        wrote_maybe = False
        with self._lock:
            if self._phase == "closed" and not self._released:
                return "cleanup_unconfirmed"
            if self._busy or self._phase != phase:
                return "unavailable"
            self._busy = True
        try:
            with self._lock:
                if self._phase != phase or not self._live():
                    return self._ending("unavailable")
                if self._port.observe() != expected:
                    return self._ending("changed_or_unavailable")
            # A dismissal or mode change can close the handle while the
            # modal dialog is active. The prompt itself owns no handle.
            decision = (self._apply_decision() if phase == "apply" and self._apply_decision is not None
                        else self._port.confirm(phase))
            with self._lock:
                if self._phase != phase or not self._live():
                    return self._ending("unavailable")
                if decision is False:
                    return "cancelled"
                if decision is not True:
                    return self._ending("confirmation_unavailable")
                # Only a saved bound application uses the source guard.
                # Restoration is still an undo of this held process round,
                # even if the user has since edited or deleted the preset.
                with (self._apply_guard() if phase == "apply" else self._restore_guard()) as source_current:
                    if self._port.observe() != expected:
                        return self._ending("changed_or_unavailable")
                    if source_current is not None and source_current() is not True:
                        return self._ending("changed_or_unavailable")
                    # Some preset metrics resolve dynamic native identifiers.
                    # A slow locked source check must not leave their earlier
                    # snapshot stale at the dispatch boundary.
                    if self._final_observe and self._port.observe() != expected:
                        return self._ending("changed_or_unavailable")
                    if self._final_identity and self._port.still_same() is not True:
                        return self._ending("changed_or_unavailable")
                    if ((phase == "apply" and self._apply_final_check is not None
                         and self._apply_final_check() is not True) or not self._live()):
                        return self._ending("unavailable")
                    # No external atomic compare-and-set guarantee. One call only.
                    wrote_maybe = True
                    self._phase = "mutation_unconfirmed"
                    if self._port.set_value(wanted) is not True or self._port.observe() != wanted:
                        return self._ending("write_unconfirmed", dispatched=True)
                if phase == "restore":
                    return self._ending("restored", dispatched=True)
                self._phase = "restore"
                return "applied"
        except Exception:
            with self._lock:
                return self._ending("write_unconfirmed" if wrote_maybe else "unavailable",
                                    dispatched=wrote_maybe)
        except BaseException:
            self.close()
            raise
        finally:
            with self._lock:
                self._busy = False

    def watch_applied(self):
        """Read/prove exit or retained applied state; never repeats a write."""
        with self._lock:
            if self._phase != "restore" or self._busy:
                return "unavailable"
            try:
                if self._port.exited() is True:
                    return self._ending("exited")
                if not self._live() or self._port.observe() != self._applied:
                    return self._ending("changed_or_unavailable")
                return "applied"
            except Exception:
                return self._ending("changed_or_unavailable")

    def apply(self):
        return self._operate("apply")

    def restore(self):
        return self._operate("restore")


def _bind(dll, name, result, *types):
    proc = getattr(dll, name)
    proc.restype, proc.argtypes = result, types
    return proc


def _target_token(apis, process, caller):
    handle = _P()
    if apis.advapi.OpenProcessToken(process, token._TOKEN_QUERY, C.byref(handle)) != 1:
        return False
    token._owned(handle, (process,))
    try:
        sid = token._read_sid(apis, handle, token._TOKEN_USER)
        integrity = token._read_sid(apis, handle, token._TOKEN_INTEGRITY)
        session = token._read_dword(apis, handle, token._TOKEN_SESSION)
        elevation = token._read_dword(apis, handle, 18)
        if (sid != caller.sid or integrity != "S-1-16-8192" or session != caller.session
                or elevation not in (1, 3) or token._read_dword(apis, handle, token._TOKEN_TYPE) != 1
                or token._read_dword(apis, handle, token._TOKEN_ELEVATION) != 0
                or token._read_dword(apis, handle, 26) != 0  # TokenUIAccess
                or token._read_dword(apis, handle, 29) != 0):  # TokenIsAppContainer
            return False
        groups, used = token._information(apis, handle, 2, admission._MAX_INFORMATION)
        if not admission._has_safe_groups(groups, used, elevation):
            return False
        allowed = admission._allowed_privileges(apis)
        rights, used = token._information(apis, handle, 3, admission._MAX_INFORMATION)
        return allowed is not None and admission._ordinary_privileges(rights, used, allowed) is not None
    finally:
        token._close(apis, handle)


class _Native(_ReadWindows):
    def __init__(self):
        super().__init__()
        self._apis = token._windows_apis()
        k = self._apis.kernel
        self._set = _bind(k, "SetPriorityClass", _I32, _P, _U32)
        self._critical = _bind(k, "IsProcessCritical", _I32, _P, C.POINTER(_I32))
        self._information = _bind(k, "GetProcessInformation", _I32, _P, _I32, _P, _U32)
        self._system = _bind(k, "GetSystemWindowsDirectoryW", _U32, _W, _U32)
        self._drive = _bind(k, "GetDriveTypeW", _U32, _W)

    def caller(self):
        ordinary = admission._observe_ordinary(self._apis)
        if ordinary is None:
            return None
        read = interactive.read_interactive_session()
        state = read._observation
        if (read.status is not interactive.InteractiveReadStatus.OBSERVED or state is None
                or state.process_session != ordinary.session or not state.active_session
                or not state.visible_station or not state.input_desktop):
            return None
        return ordinary

    def eligible(self, process, caller, pid):
        k = self._apis.kernel
        session = _U32(0xFFFFFFFF)
        if (pid <= 4 or pid == k.GetCurrentProcessId()
                or k.ProcessIdToSessionId(pid, C.byref(session)) != 1 or session.value != caller.session):
            return None
        critical, protection = _I32(-1), _U32(0xFFFFFFFF)
        if (self._critical(process, C.byref(critical)) != 1 or critical.value != 0
                or self._information(process, 7, C.byref(protection), C.sizeof(protection)) != 1
                or protection.value != 0xFFFFFFFE):  # PROTECTION_LEVEL_NONE
            return None
        if not _target_token(self._apis, process, caller):
            return None
        path, windows = C.create_unicode_buffer(1024), C.create_unicode_buffer(1024)
        size = _U32(len(path))
        length = self._system(windows, len(windows))
        if (self.image(process, 0, path, C.byref(size)) != 1 or not 0 < size.value < len(path)
                or path[size.value] != "\0" or not 3 < length < len(windows) or windows[length] != "\0"):
            return None
        target, root = path[:size.value], windows[:length]
        if not all(ntpath.isabs(item) and item[1:3] == ":\\" and ntpath.normpath(item) == item
                   and all(char.isprintable() for char in item) for item in (target, root)):
            return None
        normalized, system = ntpath.normcase(target), ntpath.normcase(root)
        if (self._drive(target[:3]) != 3 or normalized.startswith(system + "\\")
                or ntpath.basename(normalized).startswith("powerplanmanager")
                or not normalized.endswith(".exe")):
            return None
        return target

    def ask(self, target, phase):
        user = C.WinDLL("user32.dll", winmode=0x800)
        show = _bind(user, "MessageBoxW", _I32, _P, _W, _W, _U32)
        intent = "恢复为「正常」" if phase == "restore" else "降至「低于正常」"
        answer = show(None, (f"将这个正在运行的进程{intent}？\n\n{target}\n\n"
                            "只尝试一次。若其他程序同时改动优先级，结果可能不同。"
                            "\n离开或超时不会自动恢复。"),
                      "本机进程优先级确认", 0x4 | 0x30 | 0x100 | 0x10000)
        return True if answer == 6 else (False if answer == 7 else None)


class _HeldWriter:
    def __init__(self, native, handle, row, identity, caller, path):
        self.native, self._handle, self._row = native, handle, row
        self._identity, self._caller, self._path = identity, caller, path
        self._release_slot = None
        self._released = False

    def observe(self):
        h = self._handle
        if (h is None or self.native.caller() != self._caller
                or self.native.identity(h, self._row) != self._identity
                or self.native.eligible(h, self._caller, self._identity[0]) != self._path):
            return None
        result = _FROM_CLASS.get(self.native.priority(h))
        return result if self.native.identity(h, self._row) == self._identity else None

    def confirm(self, phase):
        return self.native.ask(self._path, phase)

    def set_value(self, wanted):
        return self._handle is not None and self.native._set(self._handle, _PRIORITY[wanted]) == 1

    def close(self):
        owned, self._handle = self._handle, None
        if owned is None:
            return self._released
        try:
            self._released = self.native.close(owned) == 1
        finally:
            if not self._released:
                # Do not reopen after uncertain numeric handle cleanup.
                _NATIVE_CLEANUP_UNCONFIRMED.set()
            release, self._release_slot = self._release_slot, None
            if release is not None:
                release()
        return self._released


def _open_one(native, held_read, row, identity, allowed, *, expected_image=None, preset=False):
    """Internal admission after explicit local selection; all parameters trusted."""
    if (type(identity) is not ProcessIdentity or not _owned(held_read)
            or type(row) is not tuple or len(row) != 5 or row[2] != identity.pid
            or allowed() is not True):
        return None
    expected = identity.pid, identity.creation_marker
    caller = native.caller()
    if (caller is None or native.identity(held_read, row) != expected
            or not (path := native.eligible(held_read, caller, identity.pid))
            or native.priority(held_read) != _PRIORITY[Priority.NORMAL]
            or allowed() is not True):
        return None
    application = None
    try:
        if expected_image is not None:
            from desktop.scheduling.scheduling_application_identity import ApplicationImage
            application = ApplicationImage(native, held_read, path)
            if application.fingerprint != expected_image or allowed() is not True:
                return None
        writer = native.open(_WRITE_ACCESS, False, identity.pid)
        if not _owned(writer) or writer == held_read:
            return None
        if preset or application is not None:
            from desktop.scheduling.scheduling_application_identity import PinnedWriter
            port = PinnedWriter(native, writer, row, expected, caller, path, application=application)
            application = None
        else:
            port = _HeldWriter(native, writer, row, expected, caller, path)
        try:
            if (native.identity(held_read, row) == expected and port.observe() is Priority.NORMAL
                    and allowed() is True):
                return port
        except BaseException:
            if not port.close():
                raise OSError("manual priority handle release unconfirmed")
            raise
        if not port.close():
            raise OSError("manual priority handle release unconfirmed")
        return None
    finally:
        if application is not None and not application.close():
            raise OSError("manual priority image release unconfirmed")


def _prepare_native_round(held_read, row, identity, allowed, *, expected_image=None, apply_guard=None, apply_final_check=None):
    """Trusted local desktop selection; no untrusted raw handles or priority values."""
    if (not _ENABLE_MANUAL_PRIORITY or _NATIVE_CLEANUP_UNCONFIRMED.is_set()
            or not _NATIVE_ROUND.acquire(blocking=False)):
        return None
    port = None
    try:
        if _NATIVE_CLEANUP_UNCONFIRMED.is_set():
            return None
        port = _open_one(_Native(), held_read, row, identity, allowed, expected_image=expected_image,
                         preset=apply_guard is not None)
        if port is None:
            return None
        # The one native slot is held until the exact handle is disposed.
        # Timer callbacks may release this primitive Lock from another thread.
        port._release_slot = _NATIVE_ROUND.release
        return _ManualRound(port, allowed, apply_guard=apply_guard, final_identity=apply_guard is not None,
                            final_observe=apply_guard is not None, apply_final_check=apply_final_check)
    except BaseException:
        if port is not None and not port.close():
            raise OSError("manual priority handle release unconfirmed")
        raise
    finally:
        if port is None:
            _NATIVE_ROUND.release()
