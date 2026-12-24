"""Local, native-confirmed controls for an already-admitted desktop runtime.

The desktop composition root must establish owned startup provenance and a
shared exclusive writer before binding this adapter. The runtime's own guard
must revalidate those conditions within each operation, including timer ticks.
This module never establishes provenance, prepares a journal or substitutes
for that guard; there is deliberately no production runtime factory here.
"""
from contextlib import nullcontext
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from core.rules.rule_mode_change import LocalChoice
from desktop.rules.rule_mode_controller import EnableChoice, StopChoice


_ACTIONS = frozenset(("select", "enable", "stop_keep", "stop_restore"))
_STOPPED = frozenset(("legacy", "stopped", "stopped_recovery_required"))


@dataclass(frozen=True)
class _Review:
    token: str = field(repr=False)
    action: str
    reviewed: object = field(repr=False)
    expires: float
    visibility_epoch: int
    title: str
    text: str


class LocalRuleSession:
    """Serialize renderer requests, local confirmations and a single worker."""

    def __init__(self, runtime, *, admitted, visible, native_confirm, clock=monotonic, thread_factory=Thread,
                 visibility_epoch=None):
        self._controller = runtime.controller
        self._trusted_confirmation = getattr(runtime, "confirmation_scope", lambda *_: nullcontext())
        self._admitted, self._visible, self._native_confirm = admitted, visible, native_confirm
        self._clock, self._thread_factory = clock, thread_factory
        self._visible_epoch = visibility_epoch or (lambda: 0)
        self._lock, self._end, self._closed = Lock(), Event(), Event()
        self._review = self._worker = self._suspended = self._last = None

    @property
    def requires_stop(self):
        # Called while the app's writer lock may be held. Never acquire this
        # adapter's lock here: tick/confirm use adapter -> controller -> app.
        return self._controller.phase not in _STOPPED

    def _view(self, status, reason, **fields):
        return {"status": status, "reason": reason, "phase": self._controller.phase, **fields}

    @staticmethod
    def _yes(check):
        try:
            return check() is True
        except Exception:
            return False

    def _available(self, action):
        if self._closed.is_set() or not self._yes(self._visible):
            return "visible_local_window_required"
        admitted = self._observe_admission()
        if action != "stop_keep" and not admitted:
            return self._suspended or "runtime_admission_unverified"
        return None

    def _observe_admission(self):
        """Any observed loss after taking ownership permanently ends writes."""
        if self._suspended is not None:
            return False
        admitted = self._yes(self._admitted)
        if not admitted and self.requires_stop:
            self._suspend("runtime_admission_lost")
        return admitted

    def _suspend(self, reason):
        self._suspended = self._suspended or reason
        if self._review is not None and self._review.action != "stop_keep":
            self._review = None
        self._end.set()

    @staticmethod
    def _label(value):
        return " ".join(value.split())[:100]

    def status(self):
        if not self._lock.acquire(blocking=False):
            return self._view("busy", "local_rule_session_busy", activation_available=False)
        try:
            phase = self._controller.phase
            available = not self._closed.is_set() and self._observe_admission()
            status, reason = self._last or ("ready", "explicit_local_choice_required")
            if not available and phase not in ("stopped", "stopped_recovery_required"):
                status, reason = ("paused", self._suspended) if self._suspended else (
                    "blocked", "runtime_admission_unverified")
            return self._view(status, reason, activation_available=available and phase == "selected_disabled",
                              keep_current_available=self.requires_stop and not self._closed.is_set())
        finally:
            self._lock.release()

    def review(self, action):
        if type(action) is not str or action not in _ACTIONS:
            raise ValueError("请选择有效的本机会话操作。")
        if not self._lock.acquire(blocking=False):
            return self._view("busy", "local_rule_session_busy")
        try:
            self._review = None
            reason = self._available(action)
            if reason is not None:
                return self._view("blocked", reason)
            controller = self._controller
            public_summary = None
            if action == "select":
                result = controller.review_selection()
                shown = result.review
                title = "选择待用多规则"
                text = "停止旧单规则监测，选用已另存的待用规则，但保持停用。不切换电源计划。继续吗？"
            elif action == "enable":
                result = controller.review_enable()
                shown = result.review
                title = "启用本次多规则会话"
                text = ("仅本次运行启用已核对的多规则。下一次检查可能按规则切换电源计划；"
                        "已保存的程序触发和供电条件须同时满足。重启后不会自动启用。继续吗？")
                if shown is not None:
                    exact = sorted({m.binding[0] for r in shown.observation.drafts.rules for m in r.matches
                                    if m.path is not None and m.binding is not None})
                    if exact:
                        public_summary = text + f" 本次包含 {len(exact)} 个本机完整路径，具体路径只在原生确认窗口呈现。"
                        text += "\n\n本机完整路径（文件替换或无法核对时停止调度）：\n" + "\n".join(exact)
            elif action == "stop_keep":
                result = controller.review_stop()
                shown = result.stop_review
                title = "停止并保留当前计划"
                text = "停止多规则监测，保留当前电源计划。不会切换计划、清除恢复记录或重启旧单规则。继续吗？"
            else:
                result = controller.review_stop_restore()
                shown = result.restore_stop_review
                title = "恢复本轮计划并停止"
                text = "将重新核对本轮恢复目标。"
                if shown is not None:
                    labels = dict(shown.observation.observation.inventory)
                    text = (f"当前计划：{self._label(labels[shown.active])}。"
                            f"本轮恢复目标：{self._label(labels[shown.target])}。"
                            "将重新核对后恢复并停止；若已接管或无法核对，不会强制覆盖。继续吗？")
            if result.status != "review_ready" or shown is None:
                if controller.phase in ("paused", "frozen"):
                    self._last = result.status, result.reason
                    self._end.set()
                return self._view(result.status, result.reason)
            epoch = self._visible_epoch()
            if type(epoch) is not int:
                return self._view("blocked", "visible_local_window_required")
            token = uuid4().hex
            self._review = _Review(token, action, shown, self._clock() + 120, epoch, title, text)
            return self._view("review_ready", result.reason, review_id=token, action=action,
                              summary=public_summary or text)
        finally:
            self._lock.release()

    def cancel(self, token):
        if not self._lock.acquire(blocking=False):
            return self._view("busy", "local_rule_session_busy")
        try:
            if type(token) is not str or self._review is None or token != self._review.token:
                return self._view("blocked", "review_stale")
            self._review = None
            return self._view("cancelled", "no_power_change")
        finally:
            self._lock.release()

    def confirm(self, token):
        if not self._lock.acquire(blocking=False):
            return self._view("busy", "local_rule_session_busy")
        try:
            shown = self._review
            if type(token) is not str or shown is None or token != shown.token:
                return self._view("blocked", "review_stale")
            self._review = None  # One attempt, including rejection or cancellation.
            if self._clock() >= shown.expires:
                return self._view("blocked", "review_expired")
            reason = self._available(shown.action)
            if reason is not None or self._visible_epoch() != shown.visibility_epoch:
                return self._view("blocked", reason or "review_stale")
            if not self._yes(lambda: self._native_confirm(shown.title, shown.text)):
                return self._view("cancelled", "no_power_change")
            if self._clock() >= shown.expires:
                return self._view("blocked", "review_expired")
            reason = self._available(shown.action)
            if reason is not None or self._visible_epoch() != shown.visibility_epoch:
                return self._view("blocked", reason or "review_stale")

            controller = self._controller
            with self._trusted_confirmation(shown.visibility_epoch, shown.expires):
                if shown.action == "select":
                    result = controller.select_staged(shown.reviewed, local_choice=LocalChoice.SWITCH_IDLE)
                elif shown.action == "enable":
                    result = controller.enable_session(shown.reviewed, local_choice=EnableChoice.ENABLE_THIS_SESSION)
                    if result.status == "enabled_session":
                        interval = shown.reviewed.observation.drafts.interval_seconds
                        try:
                            self._worker = self._thread_factory(target=self._run, args=(interval,),
                                                                name="PPMLocalRuleSession", daemon=True)
                            self._worker.start()
                        except Exception:
                            self._suspend("runtime_worker_unavailable")
                            return self._view("paused", self._suspended)
                else:
                    choice = StopChoice.KEEP_CURRENT if shown.action == "stop_keep" else StopChoice.RESTORE_ROUND
                    result = controller.stop_session(shown.reviewed, local_choice=choice)
            if controller.phase in ("paused", "frozen", "stopped", "stopped_recovery_required"):
                self._end.set()
            if controller.phase in ("stopped", "stopped_recovery_required"):
                self._suspended = None
            self._last = result.status, result.reason
            return self._view(*self._last)
        finally:
            self._lock.release()

    def _tick(self):
        if self._end.is_set() or not self._lock.acquire(blocking=False):
            return
        try:
            if self._end.is_set() or self._controller.phase != "enabled_session":
                return
            if not self._observe_admission():
                return
            result = self._controller.tick()
            self._last = result.status, result.reason
            if self._controller.phase in ("paused", "frozen"):
                self._end.set()
        except Exception:
            # No extra tick after an unexpected exception or a lost result.
            self._suspend("runtime_tick_unconfirmed")
        finally:
            self._lock.release()

    def _run(self, interval):
        # Normal enable does not write as part of the confirmation response.
        while not self._end.wait(interval):
            self._tick()

    def shutdown(self, timeout=2.0):
        """Drain only; cannot restore or reconcile on behalf of a closing app."""
        self._closed.set()
        self._end.set()
        if not self._lock.acquire(timeout=timeout):
            return False
        try:
            self._review = None
            worker = self._worker
        finally:
            self._lock.release()
        if worker is not None and worker.is_alive():
            worker.join(timeout)
        return worker is None or not worker.is_alive()
