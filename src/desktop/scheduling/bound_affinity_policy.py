"""One locally enabled, time-bounded exact executable affinity policy.

No startup replay, extra worker, elevation, or process write by basename.
The central desktop worker calls tick; both the desktop lease and the existing
native process round serialize mutation. Windows observations are not CAS.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite
from threading import Lock
from time import monotonic

from core.scheduling import processes
from core.scheduling.process_priority import ProcessIdentity
from core.scheduling.scheduling_presets import topology_key
from desktop.scheduling import local_manual_affinity as affinity, local_manual_priority as manual
from desktop.scheduling.app_priority_inspector import LIMIT, _QUERY_AND_WAIT
from desktop.scheduling.local_scheduling_presets import BoundPresetSource, SchedulingPresets
from desktop.scheduling.scheduling_application_identity import observe_selected_application

_ENABLE_POLICY = False  # Independent ordinary Windows acceptance required.
_SECONDS = 30 * 60
_UNCERTAIN = {"write_unconfirmed", "write_cleanup_unconfirmed", "cleanup_unconfirmed", "restart_required"}


@dataclass(frozen=True, repr=False)
class _Grant:
    source: BoundPresetSource
    app: str
    image: str
    topology: str
    mask: int
    started: float
    deadline: float
    visible: object = field(compare=False)
    generation: object = field(compare=False)
    lease: object = field(compare=False)


class BoundAffinityPolicy:
    def __init__(self, api, *, clock=monotonic, enumerate_windows=processes._desktop_windows):
        self.api, self._clock, self._enumerate = api, clock, enumerate_windows
        self._lock = Lock()
        self._grant = self._round = self._ignored = None
        self._phase = "disabled"
        self._generation = object()

    @property
    def active(self):
        # Used by desktop and switcher lifecycle while holding their locks.
        return self._grant is not None

    def _available(self):
        lease = self.api._session_writer_lease
        tray = getattr(self.api, "_tray", None)
        return (_ENABLE_POLICY and affinity._ENABLE_MANUAL_AFFINITY
                and not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                and lease is not None and lease.machine_wide is True
                and self.api._switcher.auxiliary_available()
                and not self.api._local_rule_requires_stop()
                and self.api._priority_visible()
                and self._event_scope(tray))

    @staticmethod
    def _event_scope(tray):
        try:
            return tray is not None and tray.scheduling_scope_observed() is True
        except Exception:
            return False

    def _live(self, grant):
        if not (self._grant is grant and grant.generation is self._generation
                and grant.lease is self.api._session_writer_lease and grant.visible() is True and self._available()):
            return False
        now = self._clock()
        # Recheck the latched generation after _available(), which can
        # touch the shared switcher lock. Native events need not wait on it.
        return (isfinite(now) and grant.started <= now < grant.deadline
                and self._grant is grant and grant.lease is self.api._session_writer_lease
                and grant.visible() is True and grant.generation is self._generation)

    @contextmanager
    def _owner(self):
        lease = self.api._session_writer_lease
        if lease is None or lease.machine_wide is not True:
            yield False
            return
        with lease.operation() as owned:
            if owned is not True:
                yield False
                return
            with self.api._owned_rule_guard(scheduling=True) as allowed:
                if allowed is not True:
                    yield False
                    return
                with self.api._desktop_visibility_lock:
                    yield self._available()

    def status(self):
        grant = self._grant
        live = grant is not None and self._live(grant)
        return {"status": self._phase if grant is None or live else "scope_lost", "available": self._available(),
                "active": grant is not None, "restore": live and self._round is not None
                    and self._phase in ("applied", "source_changed")}

    def _end(self, phase):
        round_, self._round = self._round, None
        if round_ is not None and not round_.close():
            phase = ("write_cleanup_unconfirmed" if phase in ("write_unconfirmed", "write_cleanup_unconfirmed")
                     else "cleanup_unconfirmed")
        self._grant = self._ignored = None
        if phase in _UNCERTAIN:
            # No more native process writes of any kind after unknown effect.
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        self._phase = phase

    def close(self):
        # Shutdown drain only. No confirmation or automatic restore.
        with self._lock:
            self._end("cleanup_unconfirmed" if self._phase in _UNCERTAIN else "stopped_keep")
            return self._phase not in _UNCERTAIN

    def revoke(self):
        # A visibility epoch invalidates any in-flight attempt before dispatch.
        self._generation = object()
        if self._lock.acquire(blocking=False):
            try:
                if self.active:
                    self._end("scope_lost")
            finally:
                self._lock.release()

    def enable(self, view, index, key, revision):
        if not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if self.active or not self._available():
                return {"status": "unavailable"}
            _, visible = self.api._priority_view_gate()
            generation = self._generation
            session = SchedulingPresets(self.api)
            record, evidence, directory = session._reviewed(view, index, key, revision)
            if (record["kind"] != "affinity" or "executable" not in record
                    or not visible() or affinity._Native().caller() is None):
                return {"status": "unavailable"}
            source = BoundPresetSource(directory, key, revision)
            cpus = "、".join(map(str, record["processors"]))
            opened = self._clock()
            if not isfinite(opened):
                return {"status": "unavailable"}
            deadline = opened + 90
            if self.api._native_rule_session_confirmation("启用本次 CPU 自动调度规则",
                    f'程序：{evidence["native_path"]}\n组 0：{cpus}\n'
                    "接下来最多 30 分钟，在可见专业模式中自动限制每次唯一匹配的普通本机进程。"
                    "只缩小进程当前允许的掩码，不独占核心，不会启动程序、提权、在重启后续跑或自动恢复。"
                    "程序仍存活时，如需恢复请先使用停止并恢复；离开专业模式、隐藏、"
                    "锁屏、超时或证据改变会停止，可能保留当前掩码。"
                    "运行中的程序文件会被保持打开，退出程序后可更新。继续吗？") is not True:
                return {"status": "cancelled"}
            # Recheck selected view/instance/source after the native modal.
            fresh, observed, _ = session._reviewed(view, index, key, revision)
            if fresh != record or observed != evidence or not visible() or not opened <= self._clock() < deadline or generation is not self._generation:
                return {"status": "changed_or_unavailable"}
            with self._owner() as allowed:
                if allowed is not True or not visible() or not opened <= self._clock() < deadline or generation is not self._generation or affinity._Native().caller() is None:
                    return {"status": "unavailable"}
                with source() as current:
                    if current() is not True:
                        return {"status": "changed_or_unavailable"}
                    now = self._clock()
                    if (not opened <= now < deadline or generation is not self._generation
                            or not visible() or not self._available()):
                        return {"status": "unavailable"}
                    self._grant = _Grant(source, record["app"], record["executable"], record["topology"],
                                         affinity._mask(record["processors"]), now, now + _SECONDS, visible, generation,
                                         self.api._session_writer_lease)
                    self._phase = "waiting"
                if not self._live(self._grant):
                    self._end("scope_lost")
                    return self.status()
                # The existing worker starts even when the legacy power
                # switcher is not enabled. It cannot start a second worker.
                self.api._switcher.start()
            return self.status()
        except Exception:
            if self.active:
                self._end("unavailable")
            return {"status": "unavailable"}
        finally:
            self._lock.release()

    def _candidate(self, grant):
        rows = list(self._enumerate(limit=LIMIT + 1, strict=True))
        if len(rows) > LIMIT:
            return "ambiguous", None
        found = [row for row in rows if row[3] == grant.app]
        if not found:
            return "waiting", None
        if len(found) != 1:
            return "ambiguous", None
        return "candidate", found[0]

    @contextmanager
    def _apply_source(self, grant, row):
        with grant.source() as current:
            def unique_and_current():
                # Called by the existing writer *after* its full held
                # process/image/topology observation. Re-read the source,
                # then discover the unique window again, not before slow
                # proof reads. Windows still has no atomic discovery+write.
                if current() is not True:
                    return False
                state, fresh = self._candidate(grant)
                return state == "candidate" and fresh[:4] == row[:4]
            yield unique_and_current

    @contextmanager
    def _restore_owner(self, grant):
        # Native restore confirmation precedes this guard. No legacy operation
        # or visibility lock is held while the user considers that prompt.
        with self._owner() as owned:
            yield lambda: owned is True and self._live(grant)

    def _try_candidate(self, grant, row):
        native = affinity._Native()
        handle = native.open(_QUERY_AND_WAIT, False, row[2])
        if not manual._owned(handle):
            self._phase = "waiting"
            return
        round_ = None
        try:
            observed = native.identity(handle, row)
            caller = native.caller()
            if not observed or caller is None or not native.eligible(handle, caller, row[2]):
                self._phase = "waiting"
                return
            if observed == self._ignored:
                return
            proof = observe_selected_application(handle, row, observed)
            if proof is None or proof[0] != grant.image:
                if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
                    self._end("cleanup_unconfirmed")
                else:
                    self._ignored, self._phase = observed, "different_application"
                return
            snapshot = native.snapshot(handle)
            if snapshot is None or topology_key(snapshot[2])[0] != grant.topology:
                self._end("changed_or_unavailable")
                return
            # Native round verifies pinned executable identity before it opens
            # a write handle. No automatic setter from this owner.
            if snapshot[0] == grant.mask:
                self._ignored, self._phase = observed, "already_matching"
                return
            if not 0 < grant.mask < snapshot[0] or grant.mask & ~snapshot[0]:
                self._end("changed_or_unavailable")
                return
            remaining = grant.deadline - self._clock()
            if remaining <= 0 or not self._live(grant):
                self._end("scope_lost")
                return
            round_ = affinity._prepare_native_round(handle, row, ProcessIdentity(*observed),
                    snapshot[0], grant.mask, lambda: self._live(grant),
                    expected_topology=grant.topology, expected_image=grant.image,
                    apply_guard=lambda: self._apply_source(grant, row),
                    restore_guard=lambda: self._restore_owner(grant),
                    apply_decision=lambda: self._live(grant), lifetime=remaining, final_identity=True)
        finally:
            try:
                closed = native.close(handle) == 1
            except Exception:
                closed = False
            if not closed:
                if round_ is not None:
                    round_.close()
                self._end("cleanup_unconfirmed")
                round_ = None
        if round_ is None:
            if self.active:
                # May be in use by a manual action, or an identity mismatch.
                # Do not retry an unclassified admission on the same instance.
                self._end("changed_or_unavailable")
            return
        self._round = round_
        result = round_.apply()
        if result == "applied":
            self._phase = result
        else:
            self._end(result)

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
                    return  # Another desktop operation may temporarily own the lease.
                if not self._live(grant) or affinity._Native().caller() is None:
                    self._end("scope_lost")
                    return
                if self._round is not None:
                    state = self._round.watch_applied()
                    if state == "exited":
                        self._round = self._ignored = None
                        if self._phase == "source_changed":
                            self._end("changed_or_unavailable")
                            return
                        self._phase = "waiting"
                    elif state != "applied":
                        self._end(state)
                        return
                # Revocation of a saved rule prevents all later applications.
                # A still-held applied round retains explicit recovery only.
                try:
                    with grant.source() as current:
                        source_matches = current() is True
                except Exception:
                    source_matches = False
                if not source_matches:
                    if self._round is None:
                        self._end("changed_or_unavailable")
                    else:
                        self._phase = "source_changed"
                    return
                if self._phase == "source_changed":
                    if self._round is None:
                        self._end("changed_or_unavailable")
                    return
                if self._round is not None:
                    return
                state, row = self._candidate(grant)
                if row is None:
                    self._phase = state
                    if state == "waiting":
                        self._ignored = None
                    return
                self._try_candidate(grant, row)
        except Exception:
            self._end("write_unconfirmed" if self._round is not None else "unavailable")
        finally:
            self._lock.release()

    def stop(self, restore):
        if type(restore) is not bool or not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if self._grant is None:
                return self.status()
            if restore:
                if self._round is None or not self._live(self._grant):
                    return {"status": "unavailable"}
                result = self._round.restore()
                if result == "cancelled":
                    return {"status": result}
                self._end(result)
            else:
                if self.api._native_rule_session_confirmation("停止 CPU 自动调度",
                        "停止本次规则，保留已应用的进程掩码，不再自动调度。继续吗？") is not True:
                    return {"status": "cancelled"}
                self._end("stopped_keep")
            return self.status()
        except Exception:
            self._end("write_unconfirmed" if restore else "cleanup_unconfirmed")
            return self.status()
        finally:
            try:
                if self.active and not self._live(self._grant):
                    self._end("scope_lost")
            finally:
                self._lock.release()
