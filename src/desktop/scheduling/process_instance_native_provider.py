"""Concrete, release-denied native adapter for the exact-instance coordinator.

Use existing controlled held mode writers. No new SetProcess* binding,
elevation, filename enumeration, or independent writer lease. Ordinary
Windows acceptance is still required before any release flag may change.
"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes
from dataclasses import replace
import ntpath

from core.scheduling.process_metrics import InstanceObservation, PROCESS_QUERY_AND_WAIT, SYSTEM_PROCESS_NAMES
from desktop.rules.rule_runtime_ports import DesktopWriterLease
from desktop.scheduling import local_manual_affinity as hard, local_manual_cpu_sets as soft
from desktop.scheduling import local_manual_priority as manual
from desktop.scheduling.process_instance_preview import _Native as ReadNative, OriginalSettings
from desktop.scheduling.process_instance_transaction import (
    ExistingHeldWriter, ExistingHeldRestorer, _Record, _released, _known, _signature,
    _desired, _restore_desired, _logical,
)
from desktop.scheduling.scheduling_application_identity import ApplicationImage

MAX_NATIVE_TARGETS = 4


class _ExactIdentity:
    """Same-handle instance observation for workbench processes (no HWND assumption)."""

    def __init__(self, expected):
        self.expected = expected
        super().__init__()

    def identity(self, handle, row):
        expected = self.expected
        if (type(row) is not tuple or len(row) != 5 or row != _row(expected)
                or self.pid(handle) != expected.pid or self.wait(handle, 0) != 0x102):
            return None
        values = [wintypes.FILETIME() for _ in range(4)]
        if not self.times(handle, *(C.byref(value) for value in values)):
            return None
        created = (int(values[0].dwHighDateTime) << 32) | int(values[0].dwLowDateTime)
        caller = self.caller()
        if (created != expected.creation or caller is None
                or caller.sid != expected.application.user or caller.session != expected.application.session):
            return None
        path = self.eligible(handle, caller, expected.pid)
        if not path or ntpath.normcase(path) != expected.application.path:
            return None
        return (expected.pid, created) if self.wait(handle, 0) == 0x102 and self.pid(handle) == expected.pid else None


class _ExactHard(_ExactIdentity, hard._Native):
    pass


class _ExactSoft(_ExactIdentity, soft._Native):
    pass


def _row(expected):
    return (None, None, expected.pid, ntpath.basename(expected.application.path).lower(), None)


def _full(reader, handle, expected):
    # The read-only preview's native helper can borrow this held handle.
    # Both mode observations and the exact process identity are rechecked
    # without ever reopening by PID.
    from core.scheduling import cpu_topology
    from core.scheduling.scheduling_presets import topology_key

    if not reader._same(handle, expected):
        return None
    state, eligible = soft._snapshot(handle, reader._affinity, cpu_topology.get_cpu_topology,
                                    reader._read_ids, reader._records)
    if not reader._same(handle, expected):
        return None
    return OriginalSettings(topology_key(state.topology)[0], state.mask, state.mapping, state.ids, eligible)


def _close(native, handle):
    if not manual._owned(handle):
        return
    try:
        closed = native.close(handle) == 1
    except Exception:
        closed = False
    if not closed:
        manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        raise OSError("exact process handle cleanup unconfirmed")


class _UnchangedHeld:
    """No-op row requires only a query/synchronize handle and cannot dispatch."""
    def __init__(self, reader, handle, identity, mode):
        self.reader, self.handle, self.identity, self.mode = reader, handle, identity, mode
        self._closed = None

    def observe(self):
        return _full(self.reader, self.handle, self.identity) if self.handle is not None else None

    def still_same(self):
        return self.handle is not None and self.reader._same(self.handle, self.identity)

    def dispatch(self, requested):
        return False

    def close(self):
        if self._closed is None:
            handle, self.handle = self.handle, None
            try:
                _close(self.reader._api, handle)
                self._closed = True
            except Exception:
                self._closed = False
        return self._closed


class NativeProcessInstanceProvider:
    """Private admitted owner; native prompts and held handles share both leases."""

    def __init__(self, api, *, allowed):
        self.api, self.allowed = api, allowed
        self._leased = self._coordinated = False
        self._ports = {}

    def _locally_admitted(self, mode):
        return (self._leased and self._coordinated and _released(mode)
                and not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                and self.allowed() is True)

    @contextmanager
    def lease(self):
        lease = self.api._session_writer_lease
        if (type(lease) is not DesktopWriterLease or lease.machine_wide is not True
                or not (_released("affinity") or _released("cpu_sets"))
                or self.allowed() is not True or self._leased):
            raise OSError("desktop write admission unavailable")
        with lease.operation() as owned:
            if owned is not True:
                raise OSError("desktop writer busy")
            with self.api._owned_rule_guard(scheduling=True) as app_owned:
                if (app_owned is not True or self.api._scheduling_policy_blocks_handoff()
                        or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                        or not manual._NATIVE_ROUND.acquire(blocking=False)):
                    raise OSError("shared native round unavailable")
                self._leased = True
                try:
                    if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set() or self.allowed() is not True:
                        raise OSError("ordinary local scope unavailable")
                    yield
                finally:
                    self._leased = False
                    # Last-resort ownership fence even if an exception happened
                    # between returning a port and recording it in the batch.
                    # Adapter close caches its one native cleanup attempt.
                    ports, self._ports = self._ports, {}
                    drained = True
                    try:
                        for adapter, *_ in reversed(tuple(ports.values())):
                            if adapter.close() is not True:
                                drained = False
                    finally:
                        manual._NATIVE_ROUND.release()
                    if not drained:
                        manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                        raise OSError("native group cleanup unconfirmed")

    @contextmanager
    def coordinate_lease(self):
        if not self._leased or self._coordinated:
            raise OSError("native coordinate lease unavailable")
        with self.api._process_group_store()._coordinate_native_write():
            self._coordinated = True
            try:
                yield
            finally:
                self._coordinated = False

    def open(self, identity, mode, observed, requested):
        return self._open(identity, mode, observed, requested, None)

    def open_restore(self, record):
        if type(record) is not _Record or record.last is None:
            return None
        return self._open(record.identity, record.mode, record.last, record.original, record)

    def _open(self, identity, mode, observed, requested, record):
        if (not self._locally_admitted(mode) or type(identity) is not InstanceObservation
                or identity.pid <= 4 or identity.creation <= 0 or identity in self._ports
                or ntpath.basename(identity.application.path).lower() in SYSTEM_PROCESS_NAMES
                or len(self._ports) >= MAX_NATIVE_TARGETS or not _known(observed, observed.topology)):
            return None
        if record is None:
            wanted, _ = _desired(observed, mode, tuple(_logical(requested, mode)))
        else:
            wanted = _restore_desired(record, observed)
        if wanted is None or _signature(wanted) != _signature(requested):
            return None
        if record is None and _signature(wanted) == _signature(observed):
            reader = ReadNative()
            handle = reader._api.open(PROCESS_QUERY_AND_WAIT, False, identity.pid)
            if not manual._owned(handle):
                return None
            adapter = _UnchangedHeld(reader, handle, identity, mode)
            transferred = False
            try:
                live = adapter.observe()
                if (not _known(live, observed.topology) or _signature(live) != _signature(observed)
                        or not self._locally_admitted(mode)):
                    return None
                self._ports[identity] = (adapter, tuple(_logical(observed, mode)),
                                         tuple(_logical(requested, mode)), "unchanged")
                transferred = True
                return adapter
            finally:
                if not transferred:
                    adapter.close()
        native = (_ExactHard if mode == "affinity" else _ExactSoft)(identity)
        reader = ReadNative()
        read = lambda handle, expected: _full(reader, handle, expected)
        expected = identity.pid, identity.creation
        row = _row(identity)
        held_read = native.open(PROCESS_QUERY_AND_WAIT, False, identity.pid)
        if not manual._owned(held_read):
            return None
        application = writer = adapter = None
        held_write = None
        try:
            caller = native.caller()
            path = native.eligible(held_read, caller, identity.pid) if caller is not None else None
            original = read(held_read, identity)
            if (native.identity(held_read, row) != expected or caller is None
                    or not path or ntpath.normcase(path) != identity.application.path
                    or not _known(original, observed.topology) or _signature(original) != _signature(observed)
                    or not self._locally_admitted(mode)):
                return None
            application = ApplicationImage(native, held_read, path)
            # Only existing ordinary query/set mode access, pinned exact identity.
            access = manual._WRITE_ACCESS if mode == "affinity" else soft._WRITE_ACCESS
            held_write = native.open(access, False, identity.pid)
            if not manual._owned(held_write) or held_write == held_read:
                held_write = None
                return None
            live = read(held_write, identity)
            if (native.identity(held_write, row) != expected or not application.verify(held_write)
                    or not _known(live, observed.topology) or _signature(live) != _signature(observed)
                    or not self._locally_admitted(mode)):
                return None
            if record is None:
                refreshed, _ = _desired(live, mode, tuple(_logical(wanted, mode)))
            else:
                refreshed = _restore_desired(record, live)
            if refreshed is None or _signature(refreshed) != _signature(wanted):
                return None
            if mode == "affinity":
                snap = native.snapshot(held_write)
                if snap is None or snap[0] != live.mask:
                    return None
                first, chosen = ((snap, wanted.mask) if record is None
                                 else ((record.original.mask, *snap[1:]), record.last.mask))
                writer = hard._HeldAffinity(native, held_write, row, expected, caller, path,
                                            first, chosen, application)
            else:
                state, eligible = native.snapshot(held_write)
                if (state.ids != live.ids or state.mask != live.mask or state.mapping != live.mapping
                        or not set(wanted.ids) <= eligible):
                    return None
                first, chosen = ((state, wanted.ids) if record is None
                                 else (replace(state, ids=record.original.ids), record.last.ids))
                writer = soft._HeldSets(native, held_write, row, expected, caller, path,
                                        first, chosen, application)
            # The controlled existing writer now owns these exact handles.
            held_write = application = None
            adapter_type = ExistingHeldWriter if record is None else ExistingHeldRestorer
            adapter = (adapter_type(writer, identity, mode, read) if record is None
                       else adapter_type(writer, record, read))
            checked = adapter.observe()
            if (not _known(checked, observed.topology) or _signature(checked) != _signature(observed)
                    or native.identity(held_read, row) != expected or not self._locally_admitted(mode)):
                return None
            read_to_close, held_read = held_read, None
            _close(native, read_to_close)
            self._ports[identity] = (adapter, tuple(_logical(observed, mode)), tuple(_logical(requested, mode)),
                                     "apply" if record is None else "restore")
            writer = None  # transferred to transaction coordinator
            return adapter
        finally:
            try:
                if writer is not None and not writer.close():
                    raise OSError("held writer cleanup unconfirmed")
                if application is not None and not application.close():
                    raise OSError("image cleanup unconfirmed")
            finally:
                try:
                    _close(native, held_write)
                finally:
                    _close(native, held_read)

    def confirm(self, mode, phase, rows):
        """Confirm each exact target via the existing mode-specific native prompt.

        All confirmations complete before any write. One refusal cancels the
        entire pending write set. The bounded group uses at most four prompts.
        """
        if (not self._locally_admitted(mode) or phase not in ("apply", "restore")
                or not 1 <= len(rows) <= MAX_NATIVE_TARGETS):
            return None
        seen = set()
        for row in rows:
            identity = next((item for item in self._ports if item.pid == row["pid"]
                             and str(item.creation) == row["creation_time"]), None)
            binding = self._ports.get(identity)
            if binding is None:
                return None
            adapter, original, requested, intent = binding
            if (adapter.mode != mode or identity in seen or intent != phase
                    or row["name"] != identity.application.path
                    or tuple(row["original"]) != original or tuple(row["requested"]) != requested
                    or not self._locally_admitted(mode) or adapter.still_same() is not True
                    or not self._locally_admitted(mode)):
                return None
            seen.add(identity)
            native = adapter.port.native
            label = f"{identity.application.path}\nPID {identity.pid} · 创建标识 {identity.creation}"
            if mode == "affinity":
                before = sum(1 << n for n in row["original"])
                after = sum(1 << n for n in row["requested"])
                decision = native.ask_affinity(label, phase, before, after)
            else:
                decision = native.confirm_sets(label, phase, row["original"], row["requested"])
            if decision is not True:
                return decision if decision is False else None
        return True if self._locally_admitted(mode) else None
