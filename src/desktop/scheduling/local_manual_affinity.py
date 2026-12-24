"""A release-gated, explicitly confirmed restriction of one live process mask.

Windows has no compare-and-set affinity operation. We check the same
process and exact topology immediately before one dispatch and read back
afterward. Restore covers the process mask only, not child or thread state.
https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-setprocessaffinitymask
"""

import ctypes as C

from core.scheduling import cpu_topology, process_hard_affinity as affinity
from core.scheduling.process_priority import ProcessIdentity
from desktop.scheduling import local_manual_priority as manual

_ENABLE_MANUAL_AFFINITY = False  # Requires an ordinary Windows desktop acceptance.


def _mask(numbers):
    if (type(numbers) is not list or not 1 <= len(numbers) <= 64
            or any(type(n) is not int or not 0 <= n < 64 for n in numbers)
            or len(set(numbers)) != len(numbers)):
        raise ValueError("invalid logical processor coordinates")
    return sum(1 << n for n in numbers)


def _numbers(mask):
    return "、".join(str(n) for n in range(64) if mask & (1 << n))


class _Native(manual._Native):
    def __init__(self):
        super().__init__()
        self._affinity = affinity._Windows()
        self._set_mask = manual._bind(self._apis.kernel, "SetProcessAffinityMask",
                                      manual._I32, manual._P, C.c_size_t)

    def snapshot(self, handle):
        try:
            return affinity._checked_snapshot(handle, self._affinity, cpu_topology.get_cpu_topology)
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            return None

    def ask_affinity(self, target, phase, before, after):
        user = C.WinDLL("user32.dll", winmode=0x800)
        show = manual._bind(user, "MessageBoxW", manual._I32, manual._P,
                            manual._W, manual._W, manual._U32)
        intent = "恢复原进程掩码" if phase == "restore" else "限制此进程可用的逻辑处理器"
        answer = show(None, (f"{intent}？\n\n{target}\n\n组 0：{_numbers(before)} → {_numbers(after)}\n\n"
                            "只尝试一次。不是独占核心，不是逐线程分配。新子进程可能继承。"
                            "\n只恢复本进程掩码；不会恢复子进程或单独的线程限制。"
                            "\n其他程序可同时更改。离开或超时不会自动恢复。"),
                      "本机进程硬亲和性确认", 0x4 | 0x30 | 0x100 | 0x10000)
        return True if answer == 6 else (False if answer == 7 else None)


class _HeldAffinity(manual._HeldWriter):
    def __init__(self, native, handle, row, identity, caller, path, original, chosen, application=None):
        super().__init__(native, handle, row, identity, caller, path)
        self.original = original
        self.applied = (chosen, *original[1:])
        self._application = application
        self._application_closed = True

    def observe(self):
        h = self._handle
        if (h is None or self.native.caller() != self._caller
                or self.native.identity(h, self._row) != self._identity
                or self.native.eligible(h, self._caller, self._identity[0]) != self._path):
            return None
        if self._application is not None and not self._application.verify(h):
            return None
        result = self.native.snapshot(h)
        return result if self.native.identity(h, self._row) == self._identity else None

    def close(self):
        application, self._application = self._application, None
        if application is not None:
            self._application_closed = False
            try:
                self._application_closed = application.close() is True
            finally:
                if not self._application_closed:
                    manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                process_closed = super().close()
        else:
            process_closed = super().close()
        return process_closed and self._application_closed

    def confirm(self, phase):
        before, after = (self.applied, self.original) if phase == "restore" else (self.original, self.applied)
        return self.native.ask_affinity(self._path, phase, before[0], after[0])

    def still_same(self):
        # Final short identity/caller fence after the automatic policy's
        # source and unique-candidate recheck, using the held write handle.
        h = self._handle
        return (h is not None and self.native.identity(h, self._row) == self._identity
                and self.native.caller() == self._caller)

    def exited(self):
        return self._handle is not None and self.native.wait(self._handle, 0) == 0

    def set_value(self, snapshot):
        return self._handle is not None and self.native._set_mask(self._handle, snapshot[0]) == 1


def _open_one(native, held_read, row, identity, original, chosen, allowed, *, expected_topology=None,
              expected_image=None):
    if (type(identity) is not ProcessIdentity or not manual._owned(held_read)
            or type(row) is not tuple or len(row) != 5 or row[2] != identity.pid
            or not 0 < chosen < original or chosen & ~original
            or allowed() is not True):
        return None
    expected = identity.pid, identity.creation_marker
    caller = native.caller()
    if (caller is None or native.identity(held_read, row) != expected
            or not (path := native.eligible(held_read, caller, identity.pid))
            or (snapshot := native.snapshot(held_read)) is None or snapshot[0] != original
            or allowed() is not True):
        return None
    if expected_topology is not None:
        from core.scheduling.scheduling_presets import topology_key

        # A saved preset does not grant permission. Check its topology against
        # the exact fresh snapshot this native writer will carry to confirmation.
        if topology_key(snapshot[2])[0] != expected_topology:
            return None
    application = None
    try:
        if expected_image is not None:
            from desktop.scheduling.scheduling_application_identity import ApplicationImage

            application = ApplicationImage(native, held_read, path)
            if application.fingerprint != expected_image or allowed() is not True:
                return None
        handle = native.open(manual._WRITE_ACCESS, False, identity.pid)
        if not manual._owned(handle) or handle == held_read:
            return None
        port = _HeldAffinity(native, handle, row, expected, caller, path, snapshot, chosen, application)
        application = None  # The same writer round now owns and closes the lease.
        try:
            if (native.identity(held_read, row) == expected and port.observe() == snapshot
                    and allowed() is True):
                return port
        except BaseException:
            if not port.close():
                raise OSError("manual affinity handle release unconfirmed")
            raise
        if not port.close():
            raise OSError("manual affinity handle release unconfirmed")
        return None
    finally:
        if application is not None and not application.close():
            raise OSError("manual affinity image release unconfirmed")


def _prepare_native_round(held_read, row, identity, original, chosen, allowed, *, expected_topology=None,
                          expected_image=None, apply_guard=None, **round_options):
    if (not _ENABLE_MANUAL_AFFINITY or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
            or not manual._NATIVE_ROUND.acquire(blocking=False)):
        return None
    port = None
    try:
        if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            return None
        port = _open_one(_Native(), held_read, row, identity, original, chosen, allowed,
                         expected_topology=expected_topology, expected_image=expected_image)
        if port is None:
            return None
        port._release_slot = manual._NATIVE_ROUND.release
        return manual._ManualRound(port, allowed, original=port.original, applied=port.applied,
                                   apply_guard=apply_guard, **round_options)
    except BaseException:
        if port is not None and not port.close():
            raise OSError("manual affinity handle release unconfirmed")
        raise
    finally:
        if port is None:
            manual._NATIVE_ROUND.release()
