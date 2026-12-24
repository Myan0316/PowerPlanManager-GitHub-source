"""Explicit two-step local use of an existing plan and CPU preset.
No background execution, elevation, atomic-combination claim or rollback.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite
from threading import Lock
from time import monotonic
from uuid import uuid4

from core.power import power_plans
from core.monitoring import monitor_active_plan
from core.scheduling.performance_combinations import PerformanceCombinationStore, new_record
from core.scheduling.scheduling_presets import PresetUnavailable, public
from desktop.rules.autoswitch import activate_unprivileged, AutoSwitchDenied
from desktop.scheduling import local_manual_priority as manual
from desktop.scheduling.local_scheduling_presets import SchedulingPresets, ReviewedPresetSource

_REVIEW_SECONDS = 60
_UNKNOWN = {"write_unconfirmed", "write_cleanup_unconfirmed", "cleanup_unconfirmed", "restart_required"}


@dataclass(frozen=True, repr=False)
class _Snapshot:
    combo: dict
    cpu: dict
    evidence: dict
    cpu_revision: str
    active: tuple
    target: tuple


@dataclass(frozen=True, repr=False)
class _Review:
    token: str
    snapshot: _Snapshot
    revision: str
    view: str
    index: int
    scope: object
    visible: object = field(compare=False)
    generation: object = field(compare=False)
    opened: float = 0.0


class PerformanceCombinations:
    def __init__(self, api, *, store=None, presets=None, clock=monotonic):
        self.api = api
        self.store = store or PerformanceCombinationStore()
        self.presets = presets or SchedulingPresets(api)
        self._clock = clock
        self._lock = Lock()
        self._generation = object()
        self._review = None
        self._receipt = None

    def revoke(self):
        self._generation = object()

    def _gate(self):
        scope, visible = self.api._priority_view_gate()
        return scope, visible

    def _live(self, review):
        if not review.visible() or review.generation is not self._generation:
            return False
        now = self._clock()
        return isfinite(now) and review.opened <= now < review.opened + _REVIEW_SECONDS and review.generation is self._generation

    @staticmethod
    def _plans():
        rows = power_plans.list_plans()
        indexed = {row["id"]: (row["id"], row["name"]) for row in rows}
        active = [indexed[row["id"]] for row in rows if row["active"] is True]
        if len(indexed) != len(rows) or len(active) != 1:
            raise PresetUnavailable("unavailable")
        return indexed, active[0]

    def _references(self, plan, key, cpu_revision):
        if self.presets.store().directory != self.store.directory:
            raise PresetUnavailable("unavailable")
        _, cpus = self.presets.store().reviewed(cpu_revision)
        plans, _ = self._plans()
        if plan not in plans or not any(row["id"] == key for row in cpus):
            raise PresetUnavailable("changed")

    def list(self):
        _, visible = self._gate()
        if not visible() or not self.presets.ordinary():
            raise PresetUnavailable("unavailable")
        listed = self.store.list()
        cpu = self.presets.store().list()
        plans, active = self._plans()
        if not visible():
            raise PresetUnavailable("unavailable")
        return {**listed, "cpu_revision": cpu["revision"], "presets": cpu["items"],
                "plans": [{"id": key, "name": value[1], "active": value == active} for key, value in plans.items()]}

    def save(self, revision, name, plan, preset, cpu_revision):
        _, visible = self._gate()
        generation = self._generation
        with self.api._exclusive():
            before, rows = self.store.reviewed(revision)
            self._references(plan, preset, cpu_revision)
            if not visible() or not self.presets.ordinary():
                raise PresetUnavailable("unavailable")
            record = new_record(name, plan, preset)

            @contextmanager
            def publication():
                # Same cooperative data lock already held by store.save.
                self._references(plan, preset, cpu_revision)
                if not visible() or not self.presets.ordinary() or generation is not self._generation:
                    raise PresetUnavailable("changed")
                yield

            return self.store.save(before, [*rows, record], publish_guard=publication)

    def remove(self, revision, key):
        _, visible = self._gate()
        generation = self._generation
        with self.api._exclusive():
            before, rows = self.store.reviewed(revision)
            record = self.presets._selected(rows, key)
            if not visible() or not self.presets.ordinary() or self.api._native_rule_session_confirmation("删除组合预设",
                    f'删除“{record["name"]}”？保留引用的电源计划和 CPU 调度预设，不调整系统。') is not True:
                return {"status": "cancelled"}

            @contextmanager
            def publication():
                if not visible() or not self.presets.ordinary() or generation is not self._generation:
                    raise PresetUnavailable("changed")
                yield

            return self.store.save(before, [row for row in rows if row["id"] != key], publish_guard=publication)

    def _snapshot(self, view, index, key, revision, cpu_revision=None):
        _, rows = self.store.reviewed(revision)
        combo = self.presets._selected(rows, key)
        cpu_revision = self.presets.store().list()["revision"] if cpu_revision is None else cpu_revision
        record, evidence, directory = self.presets._reviewed(view, index, combo["preset_id"], cpu_revision)
        if directory != self.store.directory:
            raise PresetUnavailable("unavailable")
        plans, active = self._plans()
        target = plans.get(combo["plan_id"])
        if target is None:
            raise PresetUnavailable("changed")
        return _Snapshot(combo, record, evidence, cpu_revision, active, target)

    def _ready(self, snap, view, index, scope, visible):
        return (visible() is True and self.presets.ordinary() is True and not self.api._unknown_state and self.api._ready
                and getattr(self.api, "_pending_recovery", None) is None
                and not self.api._config_issue and not self.api._local_rule_requires_stop()
                and not self.api._scheduling_policy_active() and not manual._NATIVE_ROUND.locked()
                and self.api._priority_inspector._combination_ready(view, index, snap.cpu["kind"],
                                                                  scope=scope, allowed=visible)
                and monitor_active_plan.read() == snap.active[0])

    def _final_plan(self, review, expected):
        # Short native PowerGetActiveScheme read after slow final evidence;
        # no compare-and-set claim across the independent CPU/power domains.
        return (monitor_active_plan.read() == expected and not self.api._unknown_state
                and getattr(self.api, "_pending_recovery", None) is None
                and not self.api._local_rule_requires_stop() and not self.api._scheduling_policy_active()
                and self._live(review))

    def preview(self, view, index, key, revision):
        if not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            self._review = None
            scope, visible = self._gate()
            generation = self._generation
            if not visible() or not self.presets.ordinary():
                return {"status": "unavailable"}
            snap = self._snapshot(view, index, key, revision)
            if not visible() or generation is not self._generation:
                return {"status": "changed"}
            available = self._ready(snap, view, index, scope, visible)
            opened = self._clock()
            if not isfinite(opened):
                return {"status": "unavailable"}
            review = _Review(uuid4().hex, snap, revision, view, index, scope, visible, generation, opened)
            if available:
                self._review = review
            return {"status": "reviewed" if available else "blocked", "review_id": review.token if available else None,
                    "power_from": snap.active[1], "power_to": snap.target[1], "preset": public(snap.cpu),
                    "name": snap.combo["name"], "available": available}
        finally:
            self._lock.release()

    def _check(self, review, *, after_power=False, ready=True):
        snap = review.snapshot
        fresh = self._snapshot(review.view, review.index, snap.combo["id"], review.revision, snap.cpu_revision)
        expected = snap.target if after_power else snap.active
        if (fresh.combo != snap.combo or fresh.cpu != snap.cpu or fresh.evidence != snap.evidence
                or fresh.target != snap.target or fresh.active != expected
                or ready and not self._ready(fresh, review.view, review.index, review.scope, review.visible)
                or not self._live(review)):
            raise PresetUnavailable("changed")
        return fresh

    def latest(self):
        return dict(self._receipt) if self._receipt is not None else {"status": "none"}

    def _report(self, **changes):
        self._receipt = {**(self._receipt or {}), **changes}
        return dict(self._receipt)

    def _power(self, review):
        snap = review.snapshot
        claimed = False
        with self.api._exclusive():
            self.api._ensure_config()
            self.api._require_known_state()
            self._check(review)
            rule = self.api._switcher.status()
            managed = rule["engaged"] and not rule["overridden"]
            if managed and rule["target"] != snap.active[0]:
                return "not_executed"
            note = ("\n本轮电源自动切换将让位。" if managed and snap.active != snap.target
                    else "\n当前已启用目标计划，不重复切换或接管规则。" if snap.active == snap.target else "")
            if self.api._native_rule_session_confirmation("组合预设 · 第一步：电源计划",
                    f'当前计划：{snap.active[1]} ({snap.active[0]})\n目标计划：{snap.target[1]} ({snap.target[0]})'
                    f'\n随后单独确认 CPU 预设“{snap.cpu["name"]}”（{snap.cpu["app"]}）。'
                    "如果 CPU 步骤取消或失败，已确认的电源切换仍保留，不自动回滚。" + note) is not True:
                return "cancelled"
            with self.store._lock():
                self._check(review)
                if snap.active == snap.target:
                    return "already_active" if self._final_plan(review, snap.active[0]) else "not_executed"

                def before_submit():
                    nonlocal claimed
                    # Existing plain-rights power writer calls this after
                    # its own current-plan query and before its setter.
                    self._check(review)
                    if not self._final_plan(review, snap.active[0]):
                        raise PresetUnavailable("changed")
                    claimed = True

                try:
                    activate_unprivileged(snap.target[0], snap.active[0], before_submit=before_submit)
                    plans, active = self._plans()
                    if active != snap.target or plans.get(snap.target[0]) != snap.target:
                        raise RuntimeError("plan readback unconfirmed")
                except Exception as error:
                    if not claimed:
                        return "not_executed"
                    if isinstance(error, AutoSwitchDenied) and not error.unconfirmed:
                        try:
                            if power_plans.get_active_plan_id() == snap.active[0]:
                                return "failed"
                        except Exception:
                            pass
                    self._report(power="unconfirmed", status="unconfirmed")
                    self.api._mark_unknown({"kind": "active"})
                    return "unconfirmed"
                self._report(power="verified", status="partial")
                try:
                    self.api._activated(snap.target[0], snap.active[0])
                except Exception:
                    self.api._mark_unknown({"kind": "active"})
                    return "verified_recovery_unconfirmed"
                return "verified"

    @contextmanager
    def _combined_source(self, review, underlying):
        # Both records use the existing shared cooperative data lock.
        # CPU writer owns only its own native slot; plan verification is read-only.
        with underlying() as current:
            def checked():
                try:
                    _, rows = self.store.reviewed(review.revision)
                    if self.presets._selected(rows, review.snapshot.combo["id"]) != review.snapshot.combo:
                        return False
                    return (current() is True and power_plans.get_active_plan_id() == review.snapshot.target[0]
                            and self._live(review) and not self.api._scheduling_policy_active())
                except (PresetUnavailable, OSError, ValueError):
                    return False
            yield checked

    def _cpu(self, review):
        snap = self._check(review, after_power=True)
        kind, selected = snap.cpu["kind"], snap.cpu["processors"]
        proof = {"id": snap.cpu["id"], "revision": snap.cpu_revision}
        options = {"scope": review.scope, "allowed": review.visible, "restore": False,
                   "apply_final_check": lambda: self._final_plan(review, snap.target[0])}
        inspector = self.api._priority_inspector
        if kind == "affinity":
            original = snap.evidence["allowed"]
            topology, image, source = self.presets.affinity_source(review.view, review.index, original, selected, proof)
            if source is None:
                source = ReviewedPresetSource(self.store.directory, snap.cpu["id"], snap.cpu_revision, kind, None)
            options.update(original=original, selected=selected, expected_topology=topology, expected_image=image)
            call = inspector.change_affinity
        elif kind == "cpu_sets":
            original = snap.evidence["cpu_set_selected"]
            signature = snap.evidence["cpu_set_snapshot"]
            topology, image, source = self.presets.cpu_sets_source(review.view, review.index, signature, selected, proof)
            options.update(signature=signature, selected=selected, expected_topology=topology, expected_image=image)
            call = inspector.change_cpu_sets
        elif kind == "priority":
            original = []
            image, source = self.presets.priority_source(review.view, review.index, proof)
            options.update(expected_image=image)
            call = inspector.change_manual
        else:
            raise PresetUnavailable("unavailable")
        options["apply_guard"] = lambda: self._combined_source(review, source)
        if not self._live(review):
            return {"cpu": "not_executed"}
        try:
            reply = call(review.view, review.index, **options)
            status = reply.get("status")
        except Exception:
            status = "write_unconfirmed"
        if status not in {"applied", "cancelled", "unavailable", "changed_or_unavailable",
                           "confirmation_unavailable", "expired", "read_only", "applied_session_closed", *_UNKNOWN}:
            status = "write_unconfirmed"
        if status in _UNKNOWN:
            manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        if status == "cancelled":
            # An explicitly canceled combined attempt is consumed, not a
            # resumable modal; release its non-applied existing round only.
            try:
                cleanup = inspector.abandon_manual(review.view, review.index, scope=review.scope)
                if cleanup.get("status") != "closed":
                    status = "cleanup_unconfirmed"
            except Exception:
                status = "cleanup_unconfirmed"
            if status == "cleanup_unconfirmed":
                manual._NATIVE_CLEANUP_UNCONFIRMED.set()
        outcome = {"cpu": status, "kind": kind}
        if status == "applied":
            outcome.update(view=review.view, index=review.index, original=original, selected=selected)
        return outcome

    def apply(self, token):
        if not self._lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            review = self._review
            if type(token) is not str or review is None or token != review.token:
                return {"status": "changed"}
            self._review = None  # Consume, including cancellation or uncertainty.
            snap = review.snapshot
            self._receipt = {"status": "running", "power": "pending", "cpu": "not_executed",
                             "power_from": snap.active[1], "power_to": snap.target[1]}
            try:
                if not self._live(review):
                    return self._report(status="not_executed", power="not_executed")
                power = self._power(review)
            except Exception:
                if self._receipt["power"] == "verified":
                    return self._report(status="partial", power="verified_recovery_unconfirmed")
                if self._receipt["power"] == "unconfirmed":
                    return self.latest()
                return self._report(status="not_executed", power="not_executed")
            self._report(power=power)
            if power not in ("verified", "already_active"):
                return self._report(status="partial" if power == "verified_recovery_unconfirmed" else
                                    "unconfirmed" if power == "unconfirmed" else "not_executed")
            self._report(status="running", cpu="pending")
            try:
                result = self._cpu(review)
            except PresetUnavailable:
                return self._report(status="partial", cpu="changed_or_unavailable")
            except Exception:
                return self._report(status="partial", cpu="not_executed")
            self._report(status="partial", **result)
            # Report the two independent outcomes, not an atomic transaction.
            try:
                if power_plans.get_active_plan_id() != snap.target[0]:
                    self._report(power="changed_after_confirmation")
            except Exception:
                self._report(power="unconfirmed_after_confirmation")
            if self._receipt["cpu"] == "applied" and self._receipt["power"] in ("verified", "already_active"):
                return self._report(status="completed")
            return self.latest()
        finally:
            self._lock.release()


def call(api, action, *args):
    try:
        return getattr(api._combination_session(), action)(*args)
    except Exception:
        # No raw file paths or exception strings in bridge replies.
        return {"status": "unconfirmed" if action in ("save", "remove", "apply") else "unavailable"}
