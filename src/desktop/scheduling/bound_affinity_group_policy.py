"""Finite locally confirmed multi-application affinity session.
One existing worker and one native reservation; separate held recovery per app.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite

from core.scheduling.process_priority import ProcessIdentity
from core.scheduling.scheduling_presets import PresetUnavailable, SchedulingPresetStore, topology_key
from desktop.scheduling import local_manual_affinity as affinity, local_manual_priority as manual
from desktop.scheduling.affinity_session_owner import AffinitySessionOwner, MAX_MEMBERS
from desktop.scheduling.app_priority_inspector import LIMIT, _QUERY_AND_WAIT
from desktop.scheduling.bound_affinity_policy import BoundAffinityPolicy, _SECONDS, _UNCERTAIN
from desktop.scheduling.local_scheduling_presets import SchedulingPresets
from desktop.scheduling.scheduling_application_identity import observe_selected_application

_ENABLE_GROUP_POLICY = False  # Additional independent ordinary native acceptance.


@dataclass(frozen=True, repr=False)
class _Spec:
    key: str
    name: str
    app: str
    image: str
    topology: str
    mask: int


@dataclass(frozen=True, repr=False)
class _Source:
    directory: object
    revision: str
    specs: tuple

    @contextmanager
    def __call__(self):
        store = SchedulingPresetStore(self.directory)
        with store._lock():
            def current():
                try:
                    _, rows = store.reviewed(self.revision)
                    selected = {r["id"]: r for r in rows}
                    return all(_spec(selected[spec.key]) == spec for spec in self.specs)
                except (KeyError, ValueError, TypeError):
                    return False
            yield current


def _spec(row):
    return _Spec(row["id"], row["name"], row["app"], row["executable"], row["topology"],
                 affinity._mask(row["processors"]))


@dataclass(frozen=True, repr=False)
class _Grant:
    source: _Source
    started: float
    deadline: float
    visible: object = field(compare=False)
    generation: object = field(compare=False)
    lease: object = field(compare=False)


@dataclass(eq=False, repr=False)
class _State:
    spec: _Spec
    phase: str = "waiting"
    round: object = None
    ignored: tuple | None = None
    target: tuple | None = None


class BoundAffinityGroupPolicy(BoundAffinityPolicy):
    """Separate opt-in from the unchanged single-application policy."""
    def __init__(self, api, **options):
        super().__init__(api, **options)
        self._reservation = None
        self._states = []
        self._frozen = False

    @property
    def blocks_handoff(self):
        return self.active or self._reservation is not None

    def _available(self):
        return _ENABLE_GROUP_POLICY and super()._available()

    def status(self):
        grant = self._grant
        live = grant is not None and self._live(grant)
        return {"status": self._phase if grant is None or live else "scope_lost",
                "available": self._available(), "active": grant is not None, "frozen": self._frozen,
                "members": [{"id": m.spec.key, "name": m.spec.name, "app": m.spec.app, "status": m.phase,
                             "restore": live and m.round is not None and m.phase == "applied"}
                            for m in self._states]}

    def _end(self, phase):
        reservation = self._reservation
        if phase in _UNCERTAIN:
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        if reservation is not None and not reservation.close():
            phase = ("write_cleanup_unconfirmed" if phase in ("write_unconfirmed", "write_cleanup_unconfirmed")
                     else "cleanup_unconfirmed")
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        else:
            self._reservation = None
        for member in self._states:
            if member.round is not None:
                member.round = None
                if member.phase == "applied":
                    member.phase = "kept_unconfirmed" if phase in _UNCERTAIN else "kept"
        self._grant = None
        self._frozen, self._phase = True, phase

    def close(self):
        with self._lock:
            self._end("cleanup_unconfirmed" if self._phase in _UNCERTAIN else "stopped_keep")
            return self._reservation is None and self._phase not in _UNCERTAIN

    def _review(self, view, picks, revision):
        session = SchedulingPresets(self.api)
        epoch, visible = self.api._priority_view_gate()
        if (type(view) is not str or type(picks) is not list or not 2 <= len(picks) <= MAX_MEMBERS
                or any(type(p) is not dict or set(p) != {"id", "index"} or type(p["id"]) is not str
                       or type(p["index"]) is not int for p in picks)
                or len({p["id"] for p in picks}) != len(picks)
                or len({p["index"] for p in picks}) != len(picks)):
            raise PresetUnavailable("unavailable")
        entries, directory = [], None
        for pick in picks:
            record, proof, folder = session._reviewed(view, pick["index"], pick["id"], revision)
            if record["kind"] != "affinity" or "executable" not in record or "native_path" not in proof:
                raise PresetUnavailable("unavailable")
            identity = self.api._priority_inspector._group_target_identity(
                view, pick["index"], scope=epoch, allowed=visible)
            if type(identity) is not tuple or len(identity) != 2:
                raise PresetUnavailable("unavailable")
            ProcessIdentity(*identity)
            if directory is not None and directory != folder:
                raise PresetUnavailable("changed")
            directory = folder
            entries.append((_spec(record), proof, identity))
        # Refuse ambiguous currently selected applications, including a
        # truncated strict scan. This is a new observation, never a PID input.
        windows = list(self._enumerate(limit=LIMIT + 1, strict=True))
        if len(windows) > LIMIT:
            raise PresetUnavailable("incompatible")
        for spec, _, identity in entries:
            matches = [row for row in windows if row[3] == spec.app]
            if len(matches) != 1 or matches[0][2] != identity[0]:
                raise PresetUnavailable("incompatible")
        # One exact current view and one revision, no duplicate basename,
        # image or native process, and the same complete topology.
        if (len({e[0].app for e in entries}) != len(entries)
                or len({e[0].image for e in entries}) != len(entries)
                or len({e[2][0] for e in entries}) != len(entries)
                or len({e[0].topology for e in entries}) != 1 or not visible()):
            raise PresetUnavailable("incompatible")
        return _Source(directory, revision, tuple(e[0] for e in entries)), entries

    def enable(self, view, picks, revision):
        if not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if self.blocks_handoff or not self._available():
                return {"status": "unavailable"}
            _, visible = self.api._priority_view_gate()
            generation = self._generation
            source, entries = self._review(view, picks, revision)
            if affinity._Native().caller() is None:
                return {"status": "unavailable"}
            opened = self._clock()
            if not isfinite(opened):
                return {"status": "unavailable"}
            lines = [f'{s.name}：{proof["native_path"]}\n组 0：{affinity._numbers(s.mask)}'
                     for s, proof, _ in entries]
            if self.api._native_rule_session_confirmation("启用多程序 CPU 自动调度",
                    "\n\n".join(lines) + "\n\n固定本组程序，最多 30 分钟，可见专业模式内自动调度。"
                    "仅缩小各自当前进程掩码，处理器可重叠，不独占；不自动启动、提权、跨重启或恢复。"
                    "任一规则或进程证据变化会停止本组后续写入；已调整的程序可分别确认恢复。"
                    "退出、隐藏、锁屏或超时保留当前掩码。启用本组？") is not True:
                return {"status": "cancelled"}
            if not opened <= self._clock() < opened + 90 or generation is not self._generation:
                return {"status": "changed_or_unavailable"}
            if self._review(view, picks, revision) != (source, entries):
                return {"status": "changed_or_unavailable"}
            with self._owner() as owned:
                if (owned is not True or not visible() or generation is not self._generation
                        or affinity._Native().caller() is None):
                    return {"status": "unavailable"}
                with source() as current:
                    if (current() is not True or not self._available()
                            or affinity._Native().caller() is None):
                        return {"status": "changed_or_unavailable"}
                    # Source and caller proofs may take longer than the
                    # native review's lifetime. Never publish using a time
                    # sampled before those potentially blocking observations.
                    now = self._clock()
                    if not opened <= now < opened + 90 or not visible() or generation is not self._generation:
                        return {"status": "changed_or_unavailable"}
                    self._reservation = AffinitySessionOwner.reserve()
                    if self._reservation is None:
                        return {"status": "unavailable"}
                    available = self._available() and affinity._Native().caller() is not None
                    now = self._clock()
                    if not available or not opened <= now < opened + 90 or not visible() or generation is not self._generation:
                        self._end("changed_or_unavailable")
                        return self.status()
                    self._grant = _Grant(source, now, now + _SECONDS, visible, generation, self.api._session_writer_lease)
                    self._states = [_State(spec) for spec in source.specs]
                    self._frozen, self._phase = False, "running"
                if not self._live(self._grant):
                    self._end("scope_lost")
                    return self.status()
                self.api._switcher.start()
            return self.status()
        except Exception:
            if self.blocks_handoff:
                self._end("unavailable")
            return {"status": "unavailable"}
        finally:
            self._lock.release()

    def _freeze(self, phase):
        self._frozen, self._phase = True, phase

    def _retire(self, member, phase):
        # Unknown native effects fence the global writer *before* any
        # member cleanup could permit the owner to finish draining.
        if phase in _UNCERTAIN:
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        if member.round is not None:
            round_, member.round = member.round, None
            if not self._reservation.retire(round_):
                phase = "cleanup_unconfirmed"
        member.target = None
        member.phase = phase
        if phase in _UNCERTAIN:
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
            self._freeze(phase)

    def _watch(self):
        # First observe *all* active members before considering a new apply.
        for member in self._states:
            if member.round is None:
                continue
            state = member.round.watch_applied()
            if state == "applied":
                continue
            if state == "exited":
                self._retire(member, "exited")
                member.ignored = None
            else:
                self._retire(member, state)
                self._freeze(member.phase)
            if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
                return False
        return not self._frozen

    def _candidates(self, spec, rows=None):
        if rows is None:
            rows = list(self._enumerate(limit=LIMIT + 1, strict=True))
        if len(rows) > LIMIT:
            return "ambiguous", None
        found = [row for row in rows if row[3] == spec.app]
        return ("waiting", None) if not found else (("candidate", found[0]) if len(found) == 1 else ("ambiguous", None))

    def _preflight(self):
        """Check complete unique-window evidence across the fixed group."""
        try:
            rows = list(self._enumerate(limit=LIMIT + 1, strict=True))
            candidates = {m.spec.key: self._candidates(m.spec, rows) for m in self._states}
        except Exception:
            self._freeze("changed_or_unavailable")
            return None
        ambiguous = [m for m in self._states if candidates[m.spec.key][0] == "ambiguous"]
        if ambiguous:
            for member in ambiguous:
                if member.round is None:
                    member.phase = "ambiguous"
            self._freeze("ambiguous")
            return None
        for member in self._states:
            state, row = candidates[member.spec.key]
            if member.round is not None and (state != "candidate" or row[:4] != member.target):
                # Keep the held recovery lease but do not begin another write
                # after observed loss or change of an active member's window.
                self._freeze("changed_or_unavailable")
                return None
        return candidates

    @contextmanager
    def _apply_source(self, grant, spec, row):
        with grant.source() as current:
            def approved():
                # All held members must still be clean, then revalidate the
                # shared revision and final unique target after slow proofs.
                if not self._watch() or not self._live(grant):
                    return False
                if current() is not True:
                    self._freeze("source_changed")
                    return False
                candidates = self._preflight()
                if candidates is None:
                    return False
                state, fresh = candidates[spec.key]
                return state == "candidate" and fresh[:4] == row[:4]
            yield approved

    def _try_member(self, grant, member, row):
        spec = member.spec
        native = affinity._Native()
        handle = native.open(_QUERY_AND_WAIT, False, row[2])
        if not manual._owned(handle):
            member.phase = "unavailable"
            self._freeze("changed_or_unavailable")
            return
        round_ = None
        try:
            identity = native.identity(handle, row)
            caller = native.caller()
            if not identity or caller is None or not native.eligible(handle, caller, row[2]):
                member.phase = "unavailable"
                self._freeze("changed_or_unavailable")
                return
            if identity == member.ignored:
                return
            proof = observe_selected_application(handle, row, identity)
            if proof is None:
                member.phase = "unavailable"
                self._freeze("cleanup_unconfirmed" if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                             else "changed_or_unavailable")
                return
            if proof[0] != spec.image:
                member.ignored, member.phase = identity, "different_application"
                self._freeze("different_application")
                return
            snapshot = native.snapshot(handle)
            if snapshot is None or topology_key(snapshot[2])[0] != spec.topology:
                self._freeze("changed_or_unavailable")
                return
            if snapshot[0] == spec.mask:
                member.ignored, member.phase = identity, "already_matching"
                return
            remaining = grant.deadline - self._clock()
            if (not 0 < spec.mask < snapshot[0] or spec.mask & ~snapshot[0]
                    or remaining <= 0 or not self._live(grant)):
                self._freeze("changed_or_unavailable")
                return
            round_ = self._reservation.prepare(handle, row, ProcessIdentity(*identity), snapshot[0], spec.mask,
                    lambda: self._live(grant), expected_topology=spec.topology, expected_image=spec.image,
                    apply_guard=lambda: self._apply_source(grant, spec, row),
                    restore_guard=lambda: self._restore_owner(grant),
                    apply_decision=lambda: self._live(grant) and not self._frozen, lifetime=remaining)
        finally:
            try:
                closed = native.close(handle) == 1
            except Exception:
                closed = False
            if not closed:
                manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                self._freeze("cleanup_unconfirmed")
                if round_ is not None:
                    self._reservation.retire(round_)
                    round_ = None
        if round_ is None:
            self._freeze("changed_or_unavailable" if not self._frozen else self._phase)
            return
        # Do not publish this member as applied during its own final watch.
        result = round_.apply()
        member.round = round_
        if result == "applied":
            member.target, member.phase = row[:4], result
        else:
            self._retire(member, result)
            if not self._frozen or member.phase in _UNCERTAIN:
                self._freeze(member.phase)

    def _finish_frozen(self):
        if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            self._end(self._phase if self._phase in _UNCERTAIN else "cleanup_unconfirmed")
        elif self._frozen and all(member.round is None for member in self._states):
            self._end("stopped" if self._phase == "stopping" else self._phase)

    def tick(self):
        if not self.active or not self._lock.acquire(blocking=False):
            return
        try:
            grant = self._grant
            if grant is None:
                return
            if not self._live(grant):
                self._end("scope_lost")
                return
            with self._owner() as owned:
                if owned is not True:
                    return
                if not self._live(grant) or affinity._Native().caller() is None:
                    self._end("scope_lost")
                    return
                self._watch()
                try:
                    with grant.source() as current:
                        if current() is not True:
                            self._freeze("source_changed")
                except Exception:
                    self._freeze("source_changed")
                if not self._frozen:
                    # At most one actual apply in one tick. Next tick reads
                    # every held state before any next member may dispatch.
                    pending = [member for member in self._states if member.round is None]
                    candidates = self._preflight() if pending else None
                    if candidates is not None:
                        for member in pending:
                            state, row = candidates[member.spec.key]
                            if row is None:
                                member.phase = state
                                if state == "waiting":
                                    member.ignored = None
                                continue
                            self._try_member(grant, member, row)
                            if member.round is not None or self._frozen:
                                break
                self._finish_frozen()
        except Exception:
            self._end("cleanup_unconfirmed")
        finally:
            try:
                if self.active and not self._live(self._grant):
                    self._end("scope_lost")
            finally:
                self._lock.release()

    def restore_member(self, key):
        if type(key) is not str or not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if not self.active or not self._live(self._grant):
                return {"status": "unavailable"}
            member = next((m for m in self._states if m.spec.key == key), None)
            if member is None or member.round is None:
                return {"status": "unavailable"}
            self._freeze("stopping")
            result = member.round.restore()  # Separate native confirmation.
            if result != "cancelled":
                self._retire(member, result)
            self._finish_frozen()
            return self.status()
        except Exception:
            self._end("write_unconfirmed")
            return self.status()
        finally:
            try:
                if self.active and not self._live(self._grant):
                    self._end("scope_lost")
            finally:
                self._lock.release()

    def stop_keep(self):
        if not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if not self.active:
                return self.status()
            if self.api._native_rule_session_confirmation("停止本次多程序调度",
                    "停止整个会话，保留所有进程当前掩码，不再自动调度。继续吗？") is not True:
                return {"status": "cancelled"}
            self._end("stopped_keep")
            return self.status()
        finally:
            try:
                if self.active and not self._live(self._grant):
                    self._end("scope_lost")
            finally:
                self._lock.release()
