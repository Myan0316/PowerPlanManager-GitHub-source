"""Local process reads and a separately gated manual priority round."""

import ctypes
from dataclasses import dataclass, field
from ctypes import wintypes
from itertools import islice
import ntpath
from threading import Event, Lock, Timer
from time import monotonic
from uuid import uuid4

from core.scheduling import processes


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


@dataclass
class _ManualSelection:
    view: str
    index: int
    round: object
    revoked: Event = field(repr=False)
    applied: bool = False
    kind: str = "priority"
    request: tuple | None = None


_MANUAL_UNCERTAIN = {"write_unconfirmed", "cleanup_unconfirmed", "write_cleanup_unconfirmed"}
_MANUAL_KNOWN = {"cancelled", "changed_or_unavailable", "confirmation_unavailable", "unavailable"} | _MANUAL_UNCERTAIN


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
        self._manual = self._manual_busy = None
        self._manual_used = set()
        self._manual_uncertain = False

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
        self._drop_manual()
        self._manual_used.clear()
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
                return {"status": "ready", "view": view, "choices": choices, "limit": LIMIT,
                        "manual_priority": self._manual_state(),
                        "manual_hard_affinity": self._manual_state("affinity"),
                        "manual_cpu_sets": self._manual_state("cpu_sets")}
            except Exception:
                self._clear()
                return self._unavailable()

    def _manual_state(self, kind="priority"):
        from desktop.scheduling import local_manual_affinity as affinity, local_manual_priority as priority
        from desktop.scheduling import local_manual_cpu_sets as sets

        if self._manual_uncertain or priority._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            return "restart_required"
        enabled = {"affinity": affinity._ENABLE_MANUAL_AFFINITY, "priority": priority._ENABLE_MANUAL_PRIORITY,
                   "cpu_sets": sets._ENABLE_MANUAL_CPU_SETS}.get(kind, False)
        return "local_confirmation" if enabled else "read_only"

    def _drop_manual(self):
        binding, self._manual = self._manual, None
        if binding is None:
            return
        binding.revoked.set()
        try:
            closed = binding.round.close() is True
        except Exception:
            closed = False
        if not closed:
            self._manual_uncertain = True

    def abandon_manual(self, view, index, *, scope=None):
        """Release the selected round without attempting any priority change."""
        with self._lock:
            binding = self._manual
            if (binding and type(view) is str and type(index) is int and self._view
                    and self._view[2] is scope and (view, index) == (binding.view, binding.index)):
                self._drop_manual()
            return {"status": "restart_required" if self._manual_uncertain else "closed"}

    def _combination_ready(self, view, index, kind, *, scope, allowed):
        from desktop.scheduling import local_manual_priority as manual

        with self._lock:
            if not (self._manual_state(kind) == "local_confirmation" and allowed() is True
                    and not self._cleanup_unknown and self._manual is None and self._manual_busy is None
                    and self._view is not None and self._view[0] == view and self._view[2] is scope
                    and self._clock() < self._view[1] and type(index) is int and 0 <= index < len(self._rows)
                    and self._rows[index][3] is not None and self._rows[index][3] not in self._manual_used):
                return False
            _, handle, row, identity = self._rows[index]
            try:
                # Mere query access does not establish ordinary write-target
                # eligibility. Borrow the existing read handle before the
                # power step, without opening a CPU write handle or slot.
                native = manual._Native()
                caller = native.caller()
                if (caller is None or native.identity(handle, row) != identity
                        or not (path := native.eligible(handle, caller, identity[0]))):
                    return False
                return (native.caller() == caller and native.eligible(handle, caller, identity[0]) == path
                        and native.identity(handle, row) == identity and allowed() is True
                        and self._clock() < self._view[1]
                        and self._manual_state(kind) == "local_confirmation")
            except Exception:
                return False

    def change_manual(self, view, index, *, restore, expected_image=None, apply_guard=None,
                      apply_final_check=None, scope=None, allowed=lambda: True):
        """One local selected-window action. The renderer supplies no PID or value."""
        from desktop.scheduling import local_manual_priority as manual

        request = None if restore or apply_guard is None else (expected_image, apply_guard, apply_final_check)

        def prepare(handle, row, identity, gate):
            if request is None:
                return manual._prepare_native_round(handle, row, identity, gate)
            options = {"expected_image": expected_image, "apply_guard": apply_guard}
            if apply_final_check is not None:
                options["apply_final_check"] = apply_final_check
            return manual._prepare_native_round(handle, row, identity, gate, **options)

        return self._change_manual(view, index, restore, scope, allowed, "priority", request, prepare)

    def change_affinity(self, view, index, *, restore, original=None, selected=None, expected_topology=None,
                        expected_image=None, apply_guard=None, apply_final_check=None, scope=None, allowed=lambda: True):
        """Consume coordinates, not a PID, raw handle, or caller-issued mask."""
        from desktop.scheduling import local_manual_affinity as affinity

        request = None
        if not restore:
            try:
                before, after = affinity._mask(original), affinity._mask(selected)
            except ValueError:
                return dict(_UNKNOWN)
            if before == after or after & ~before:
                return dict(_UNKNOWN)
            request = before, after, expected_topology, expected_image, apply_guard, apply_final_check

        def prepare(handle, row, identity, gate):
            reviewed = {}
            if expected_topology is not None:
                reviewed["expected_topology"] = expected_topology
            if expected_image is not None:
                reviewed["expected_image"] = expected_image
            if apply_guard is not None:
                reviewed["apply_guard"] = apply_guard
            if apply_final_check is not None:
                reviewed.update(apply_final_check=apply_final_check, final_observe=True, final_identity=True)
            return affinity._prepare_native_round(handle, row, identity, *request[:2], gate, **reviewed)

        return self._change_manual(view, index, restore, scope, allowed, "affinity", request, prepare)

    def prepare_cpu_sets(self, view, index, *, scope=None, allowed=lambda: True):
        from desktop.scheduling import local_manual_cpu_sets as sets

        if self._manual_state("cpu_sets") != "local_confirmation":
            return {"status": self._manual_state("cpu_sets")}

        def read(api, handle):
            # _observe pins the chosen handle and verifies its identity and
            # visibility before and after this explicit read.
            _, _, row, observed = self._rows[index]
            try:
                return sets.preview(handle, row, observed)
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
                return dict(_UNKNOWN)

        return self._observe(view, index, read, scope=scope, allowed=allowed)

    def change_cpu_sets(self, view, index, *, restore, signature=None, selected=None,
                        expected_topology=None, expected_image=None, apply_guard=None, apply_final_check=None,
                        scope=None, allowed=lambda: True):
        from desktop.scheduling import local_manual_cpu_sets as sets

        try:
            parsed = None if restore else sets._request(signature, selected)
            request = None if restore else (*parsed, expected_topology, expected_image, apply_guard, apply_final_check)
        except ValueError:
            return dict(_UNKNOWN)

        def prepare(handle, row, identity, gate):
            reviewed = {}
            if expected_topology is not None:
                reviewed["expected_topology"] = expected_topology
            if expected_image is not None:
                reviewed["expected_image"] = expected_image
            if apply_guard is not None:
                reviewed["apply_guard"] = apply_guard
            if apply_final_check is not None:
                reviewed["apply_final_check"] = apply_final_check
            return sets._prepare_native_round(handle, row, identity, parsed, gate, **reviewed)

        return self._change_manual(view, index, restore, scope, allowed, "cpu_sets", request, prepare)

    def _change_manual(self, view, index, restore, scope, allowed, kind, request, prepare):
        from core.scheduling.process_priority import ProcessIdentity

        with self._lock:
            capability = self._manual_state(kind)
            if capability != "local_confirmation":
                return {"status": capability}
            if (not allowed() or self._cleanup_unknown or self._manual_busy is not None
                    or not self._view or type(view) is not str or view != self._view[0]
                    or scope is not self._view[2] or type(index) is not int or not 0 <= index < len(self._rows)):
                return dict(_UNKNOWN)
            deadline = self._view[1]
            if self._clock() >= deadline:
                self._clear()
                return {"status": "restart_required" if self._manual_uncertain else "expired"}
            binding = self._manual
            if binding is None:
                if restore:
                    return dict(_UNKNOWN)
                _, held_read, row, observed = self._rows[index]
                if observed is None or observed in self._manual_used:
                    return dict(_UNKNOWN)
                revoke = Event()
                try:
                    # The scan lock pins the borrowed read handle only during
                    # admission. The modal dialog uses its own retained handle.
                    controller = prepare(
                        held_read, row, ProcessIdentity(*observed),
                        lambda: allowed() and not revoke.is_set() and self._clock() < deadline,
                    )
                except Exception:
                    return {"status": "restart_required" if self._manual_state(kind) == "restart_required"
                            else "unavailable"}
                if controller is None:
                    return {"status": "restart_required" if self._manual_state(kind) == "restart_required"
                            else "unavailable"}
                binding = self._manual = _ManualSelection(view, index, controller, revoke, kind=kind, request=request)
                self._manual_used.add(observed)
            if ((binding.view, binding.index, binding.kind) != (view, index, kind)
                    or binding.applied is not restore or (not restore and binding.request != request)):
                return dict(_UNKNOWN)
            self._manual_busy = binding
        result = "write_unconfirmed"  # No successful receipt on exceptions.
        try:
            outcome = binding.round.restore() if restore else binding.round.apply()
            if type(outcome) is str and (outcome in _MANUAL_KNOWN
                                          or outcome == ("restored" if restore else "applied")):
                result = outcome
        except Exception:
            pass
        finally:
            with self._lock:
                self._manual_busy = None
                if result in _MANUAL_UNCERTAIN:
                    self._manual_uncertain = True
                if self._manual is binding:
                    if result == "applied":
                        binding.applied = True
                    elif result != "cancelled":
                        self._drop_manual()
                elif result == "applied":
                    result = "applied_session_closed"
                if self._manual_uncertain and result not in _MANUAL_UNCERTAIN:
                    result = "restart_required"
        return {"status": result}

    def observe(self, view, index, *, scope=None, allowed=lambda: True):
        def priority(api, handle):
            value = _PRIORITIES.get(api.priority(handle))
            return {"status": "available", "priority": value} if value else None

        return self._observe(view, index, priority, scope=scope, allowed=allowed)

    def observe_cpu_sets(self, view, index, *, scope=None, allowed=lambda: True):
        from core.scheduling.process_default_cpu_sets import observe_defaults

        return self._observe(view, index, lambda _api, handle: observe_defaults(handle),
                             scope=scope, allowed=allowed)

    def observe_hard_affinity(self, view, index, *, scope=None, allowed=lambda: True):
        from core.scheduling.process_hard_affinity import observe_hard_affinity

        return self._observe(view, index, lambda _api, handle: observe_hard_affinity(handle),
                             scope=scope, allowed=allowed)

    def _group_target_identity(self, view, index, *, scope, allowed):
        # Private native owner evidence only; never a bridge result.
        return self._observe(view, index, lambda _api, _handle: self._rows[index][3],
                             scope=scope, allowed=allowed)

    def observe_scheduling_preset_target(self, view, index, *, scope, allowed, with_application=False,
                                         with_cpu_sets=False):
        """Bind one read-only local preset to the native selected-window snapshot."""
        from core.scheduling.cpu_topology import get_cpu_topology
        from core.scheduling.process_hard_affinity import observe_hard_affinity
        from core.scheduling.scheduling_presets import topology_key

        def snapshot(api, handle):
            first = get_cpu_topology()
            if first.get("status") != "available" or len(first["groups"]) != 1:
                return dict(_UNKNOWN)
            mask = observe_hard_affinity(handle)
            priority = _PRIORITIES.get(api.priority(handle))
            fresh = get_cpu_topology()
            if first != fresh or mask.get("status") != "available":
                return dict(_UNKNOWN)
            topology, active = topology_key(fresh)
            numbers = mask["allowed_logical_processors"]
            if not numbers or not set(numbers) <= set(active):
                return dict(_UNKNOWN)
            result = {"status": "available", "topology": topology, "allowed": numbers, "priority": priority}
            if with_cpu_sets:
                from desktop.scheduling import local_manual_cpu_sets as sets

                _, _, row, identity = self._rows[index]
                soft = sets.preview(handle, row, identity, preset_evidence=True)
                if (soft.get("status") != "available" or soft["topology"] != topology
                        or soft["mask"] != sum(1 << n for n in numbers)):
                    return dict(_UNKNOWN)
                result.update(cpu_set_available=soft["available"], cpu_set_selected=soft["selected"],
                              cpu_set_snapshot=soft["snapshot"])
            if with_application:
                from desktop.scheduling.scheduling_application_identity import observe_selected_application

                _, _, row, identity = self._rows[index]
                proof = observe_selected_application(handle, row, identity)
                if proof is None:
                    return dict(_UNKNOWN)
                result["executable"], result["native_path"] = proof
            return result

        return self._observe(view, index, snapshot, scope=scope, allowed=allowed, include_app=True)

    def _observe(self, view, index, read, *, scope=None, allowed=lambda: True, include_app=False):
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
                if not allowed():
                    return self._unavailable()
                if include_app and result.get("status") == "available":
                    return {**result, "app": row[3]}
                return result
            self._rows[index] = (api, None, row, None)
            self._release(api, handle)
            if self._cleanup_unknown:
                self._clear()
            return self._unavailable()
