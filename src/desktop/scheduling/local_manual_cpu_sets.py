"""Release-gated process-default CPU Sets, not thread placement or exclusivity.

Windows has no compare-and-set API. Recheck the chosen instance, assignment
and topology on the held handle before one dispatch and read back afterward.
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-setprocessdefaultcpusets
"""
import ctypes as C
from dataclasses import dataclass, replace
from hashlib import sha256
import re
import struct

from core.scheduling import cpu_set_map, cpu_topology, process_default_cpu_sets as defaults
from core.scheduling import process_hard_affinity as affinity
from core.scheduling.process_priority import ProcessIdentity
from desktop.scheduling import local_manual_priority as manual
from desktop.scheduling.scheduling_application_identity import ApplicationImage, PinnedWriter

_ENABLE_MANUAL_CPU_SETS = False  # Requires ordinary Windows desktop acceptance.
_WRITE_ACCESS = 0x100000 | 0x1000 | 0x2000  # synchronize, query/set limited information


def _request(signature, selected):
    if (type(signature) is not str or re.fullmatch("[0-9a-f]{64}", signature) is None
            or type(selected) is not list or not 1 <= len(selected) <= 64
            or any(type(n) is not int or not 0 <= n < 64 for n in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("invalid CPU Set selection")
    return signature, tuple(sorted(selected))


def _mapping(raw, system):
    by_home = cpu_set_map._parse_records(raw)
    if by_home.keys() != {(0, n) for n in range(64) if system & (1 << n)}:
        raise ValueError("incomplete group-0 CPU Set mapping")
    # The shared parser first validates each size and uniqueness. Exclude any
    # flagged set from a write, including parked, reserved, and future flags.
    unflagged = set()
    offset = 0
    while offset < len(raw):
        size, kind = struct.unpack_from("<II", raw, offset)
        if kind == 0 and raw[offset + 19] == 0:
            unflagged.add(struct.unpack_from("<I", raw, offset + 8)[0])
        offset += size
    return tuple(sorted((number, set_id) for (_, number), set_id in by_home.items())), frozenset(unflagged)


@dataclass(frozen=True)
class _State:
    ids: tuple
    mask: int
    topology: dict
    mapping: tuple

    def signature(self):
        # Staleness witness only; never an authority token. The retained
        # inspector view and the actual native prompt supply local admission.
        return sha256(repr(self).encode("utf-8")).hexdigest()

    def numbers(self):
        return tuple(number for number, key in self.mapping if key in self.ids)


def _snapshot(handle, reader, read_topology, read_ids, read_records):
    allowed, system, topology = affinity._checked_snapshot(handle, reader, read_topology)
    source = defaults._ids(read_ids(handle))
    first, first_flags = _mapping(read_records(handle), system)
    second, second_flags = _mapping(read_records(handle), system)
    fresh = affinity._checked_snapshot(handle, reader, read_topology)
    if fresh != (allowed, system, topology) or first != second or defaults._ids(read_ids(handle)) != source:
        raise ValueError("CPU Set snapshot changed")
    eligible = frozenset(key for number, key in first
                         if allowed & (1 << number) and key in first_flags and key in second_flags)
    if not source <= eligible:
        raise ValueError("original CPU Sets are not currently safe to restore")
    return _State(tuple(sorted(source)), allowed, topology, first), eligible


class _Native(manual._Native):
    def __init__(self):
        super().__init__()
        self._affinity = affinity._Windows()
        self._read_ids = defaults._windows_reader()
        k = self._apis.kernel
        ptr = C.POINTER(manual._U32)
        self._read_sets = manual._bind(k, "GetSystemCpuSetInformation", manual._I32,
                                       manual._P, manual._U32, ptr, manual._P, manual._U32)
        self._set_sets = manual._bind(k, "SetProcessDefaultCpuSets", manual._I32,
                                      manual._P, ptr, manual._U32)

    def _records(self, handle):
        def query(buffer):
            capacity = 0 if buffer is None else len(buffer)
            target = None if buffer is None else (C.c_ubyte * capacity).from_buffer(buffer)
            size = manual._U32()
            ok = self._read_sets(target, capacity, C.byref(size), handle, 0)
            return bool(ok), 0 if ok else C.get_last_error(), size.value

        return cpu_set_map._collect_records(query)

    def snapshot(self, handle):
        return _snapshot(handle, self._affinity, cpu_topology.get_cpu_topology, self._read_ids, self._records)

    def write(self, handle, ids):
        values = (manual._U32 * len(ids))(*ids) if ids else None
        return self._set_sets(handle, values, len(ids)) == 1

    def confirm_sets(self, path, phase, before, after):
        user = C.WinDLL("user32.dll", winmode=0x800)
        show = manual._bind(user, "MessageBoxW", manual._I32, manual._P,
                            manual._W, manual._W, manual._U32)
        title = "恢复原默认 CPU Set" if phase == "restore" else "设置进程默认 CPU Set"
        labels = lambda numbers: "、".join(map(str, numbers)) if numbers else "未设置"
        answer = show(None, (f"{title}？\n\n{path}\n\n组 0：{labels(before)} → {labels(after)}\n\n"
                            "这是进程的软调度选择，不独占核心，不保证线程实际运行位置。"
                            "\n线程显式选择和硬亲和性不变。其他程序可能同时修改。"
                            "\n只尝试一次；离开或超时不会自动恢复。"),
                      "本机进程默认 CPU Set 确认", 0x4 | 0x30 | 0x100 | 0x10000)
        return True if answer == 6 else False if answer == 7 else None


def _guarded_snapshot(native, handle, row, expected, caller, path):
    if (native.caller() != caller or native.identity(handle, row) != expected
            or native.eligible(handle, caller, expected[0]) != path):
        raise ValueError("ordinary target no longer available")
    snap = native.snapshot(handle)
    if native.identity(handle, row) != expected:
        raise ValueError("target changed while reading CPU Sets")
    return snap


def preview(handle, row, expected, *, native=_Native, preset_evidence=False):
    port = native()
    caller = port.caller()
    if caller is None or not (path := port.eligible(handle, caller, expected[0])):
        raise ValueError("target admission failed")
    snapshot, eligible = _guarded_snapshot(port, handle, row, expected, caller, path)
    available = [number for number, key in snapshot.mapping if key in eligible]
    if not available:
        raise ValueError("no eligible CPU Sets")
    result = {"status": "available", "snapshot": snapshot.signature(),
              "available": available, "selected": list(snapshot.numbers())}
    if preset_evidence:
        from core.scheduling.scheduling_presets import topology_key
        result.update(topology=topology_key(snapshot.topology)[0], mask=snapshot.mask)
    return result


class _HeldSets(PinnedWriter):
    def __init__(self, native, handle, row, identity, caller, path, original, wanted, application=None):
        super().__init__(native, handle, row, identity, caller, path, application=application)
        self.original = original
        self.applied = replace(original, ids=wanted)
        self._required = frozenset(original.ids) | frozenset(wanted)

    def observe(self):
        if self._handle is None or not self._image_live():
            return None
        try:
            state, eligible = _guarded_snapshot(self.native, self._handle, self._row,
                                                 self._identity, self._caller, self._path)
            return state if self._required <= eligible else None
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            return None

    def confirm(self, phase):
        a, b = (self.applied, self.original) if phase == "restore" else (self.original, self.applied)
        return self.native.confirm_sets(self._path, phase, a.numbers(), b.numbers())

    def set_value(self, state):
        return self._handle is not None and self.native.write(self._handle, state.ids) is True


def _open_one(native, held_read, row, identity, request, allowed, *, expected_topology=None, expected_image=None):
    if (type(identity) is not ProcessIdentity or not manual._owned(held_read)
            or type(row) is not tuple or len(row) != 5 or row[2] != identity.pid
            or allowed() is not True):
        return None
    expected = identity.pid, identity.creation_marker
    caller = native.caller()
    if caller is None or native.identity(held_read, row) != expected:
        return None
    path = native.eligible(held_read, caller, identity.pid)
    if not path:
        return None
    state, eligible = _guarded_snapshot(native, held_read, row, expected, caller, path)
    signature, chosen = request
    mapped = dict(state.mapping)
    if signature != state.signature() or any(n not in mapped for n in chosen):
        return None
    want = tuple(sorted(mapped[n] for n in chosen))
    if want == state.ids or not set(want) <= eligible or allowed() is not True:
        return None
    if expected_topology is not None:
        from core.scheduling.scheduling_presets import topology_key
        if topology_key(state.topology)[0] != expected_topology:
            return None
    application = None
    try:
        if expected_image is not None:
            application = ApplicationImage(native, held_read, path)
            if application.fingerprint != expected_image or allowed() is not True:
                return None
        handle = native.open(_WRITE_ACCESS, False, identity.pid)
        if not manual._owned(handle) or handle == held_read:
            return None
        port = _HeldSets(native, handle, row, expected, caller, path, state, want, application)
        application = None
        try:
            if (native.identity(held_read, row) == expected and port.observe() == state
                    and allowed() is True):
                return port
        except BaseException:
            if not port.close():
                raise OSError("manual CPU Set handle release unconfirmed")
            raise
        if not port.close():
            raise OSError("manual CPU Set handle release unconfirmed")
        return None
    finally:
        if application is not None and not application.close():
            raise OSError("manual CPU Set image release unconfirmed")


def _prepare_native_round(held_read, row, identity, request, allowed, *, expected_topology=None,
                          expected_image=None, apply_guard=None, apply_final_check=None):
    # Share the single exact native write slot and process-wide cleanup fence
    # with priority and hard affinity until this retained handle is released.
    if (not _ENABLE_MANUAL_CPU_SETS or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
            or not manual._NATIVE_ROUND.acquire(blocking=False)):
        return None
    port = None
    try:
        if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            return None
        port = _open_one(_Native(), held_read, row, identity, request, allowed,
                         expected_topology=expected_topology, expected_image=expected_image)
        if port is None:
            return None
        port._release_slot = manual._NATIVE_ROUND.release
        return manual._ManualRound(port, allowed, original=port.original, applied=port.applied,
                                   apply_guard=apply_guard, final_identity=apply_guard is not None,
                                   final_observe=apply_guard is not None, apply_final_check=apply_final_check)
    except BaseException:
        if port is not None and not port.close():
            raise OSError("manual CPU Set handle release unconfirmed")
        raise
    finally:
        if port is None:
            manual._NATIVE_ROUND.release()
