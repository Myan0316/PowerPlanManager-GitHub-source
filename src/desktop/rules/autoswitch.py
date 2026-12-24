"""Process-triggered power plan auto-switch ("game mode auto gear").

:class:`AutoSwitcher` is a small state machine driven by :meth:`tick`.  All
side effects (process enumeration, reading/setting the active plan, user
notifications, clock, operation lock) are injectable so the behaviour can be
tested without touching the real system.

Safety rules (REQUIREMENTS v0.5.0 F06 / section 2):

* processes are only enumerated by name (Toolhelp snapshot); no handles are
  opened on the target processes;
* the default plan switch uses an unprivileged ``powercfg /setactive``; it
  never elevates and therefore never shows a UAC prompt;
* any failure to switch pauses the switcher (single notification, no retry
  loop) until :meth:`resume` is called or the configuration is re-applied
  with a fresh enable.
"""

import contextlib
import logging
import threading
import time

from core.common import app_settings
from core.power import power_plans
from core.platform import system, system_power
from core.rules.rule_conditions import observe_supply, power_condition
from core.common.validation import resolve_guid

LOG = logging.getLogger(__name__)

DENIED_MESSAGE = (
    "当前系统策略或权限不允许以普通权限切换电源计划，自动切换已暂停。"
    "为避免打断全屏操作，程序不会在后台请求管理员授权；"
    "可在“自动切换”设置中手动恢复。"
)


class AutoSwitchDenied(RuntimeError):
    """The unprivileged switch was refused without an unknown write result."""

    unconfirmed = False


class AutoSwitchUnconfirmed(AutoSwitchDenied):
    """A write may have happened; every writer must wait for reconciliation."""

    unconfirmed = True


class _ActiveUnavailable(Exception):
    """The read before a possible switch failed. No write was attempted."""


class _ConditionChanged(Exception):
    """No write; the application or supply observation became stale."""


def activate_unprivileged(plan_id, expected_active=None, *, before_submit=None):
    """Set the active plan with plain user rights and confirm by read-back.

    Never elevates.  Raises :class:`AutoSwitchDenied` when Windows refuses
    the change (access/policy) or the read-back does not match; other
    failures propagate unchanged.
    """
    guid = resolve_guid(plan_id)
    plans = power_plans.list_plans()
    if not any(plan["id"] == guid for plan in plans):
        raise AutoSwitchDenied("目标计划已不存在，自动切换已暂停。请刷新后重新选择。")
    if expected_active is not None and not any(
            plan["active"] and plan["id"] == expected_active for plan in plans):
        raise AutoSwitchDenied("当前启用的计划已改变，自动切换已暂停。请刷新核对。")
    if before_submit is not None:
        try:
            current = power_plans.get_active_plan_id()
        except (OSError, RuntimeError, ValueError) as error:
            raise _ConditionChanged from error
        if current != expected_active:
            raise AutoSwitchDenied("当前启用的计划已改变，自动切换已暂停。请刷新核对。")
        # The potentially slow active-plan query must finish before the
        # final process/source check. The supply read is the last external
        # observation before submission; Windows still has no atomic CAS.
        before_submit()
    try:
        system.powercfg("/setactive", guid)
    except system.PowerCfgError as error:
        if error.unconfirmed:
            raise AutoSwitchUnconfirmed(
                "自动切换的执行结果未确认。请在主窗口刷新并核对当前计划；"
                "确认前已暂停新的电源写入。"
            ) from error
        if error.access_denied or error.policy_denied:
            raise AutoSwitchDenied(DENIED_MESSAGE) from error
        raise
    try:
        actual = power_plans.get_active_plan_id()
    except Exception as error:
        raise AutoSwitchUnconfirmed(
            "自动切换后无法读回当前计划，结果未确认。"
            "请在主窗口刷新核对；确认前已暂停新的电源写入。"
        ) from error
    if actual != guid:
        raise AutoSwitchUnconfirmed(
            "自动切换后读回的活动计划与目标不一致，结果未确认。"
            "请在主窗口刷新核对；确认前已暂停新的电源写入。"
        )


@contextlib.contextmanager
def _always_free():
    yield True


class AutoSwitcher:
    def __init__(self, *, list_processes=None, get_active=None, set_active=None,
                 notify=None, clock=None, guard=None, read_supply=None, auxiliary=None):
        if list_processes is None:
            from core.scheduling import processes
            list_processes = processes.process_names
        self._list_processes = list_processes
        self._get_active = get_active or power_plans.get_active_plan_id
        self._set_active = set_active
        self._notify = notify
        self._auxiliary = auxiliary
        self._read_supply = read_supply or system_power.read
        self._clock = clock or time.monotonic
        self._guard = guard or _always_free
        self._config = dict(app_settings.DEFAULT_AUTOSWITCH)
        self._lock = threading.RLock()       # protects state fields
        self._tick_lock = threading.Lock()   # serialises evaluations
        self._write_lock = threading.Lock()  # orders stop against the final write
        self._stop = threading.Event()
        self._thread = None
        self._paused = False
        self._reason = ""
        self._issue = ""
        self._round = 0
        self._manual_generation = 0
        self._configuration_generation = 0
        self._handed_off = False
        self._supply_result = None
        self._reset_round()

    # ------------------------------------------------------------------ state
    def _reset_round(self):
        self._engaged = False
        self._process = None
        self._previous = None
        self._set_plan = None
        self._overridden = False
        self._cooldown_until = None
        self._cooldown_cause = None
        self._matched = ()
        self._skipped = False
        self._switched = False

    def _emit(self, event):
        if self._notify is None:
            return
        try:
            self._notify(dict(event))
        except Exception:  # a broken UI callback must not stop the switcher
            LOG.exception("auto-switch notify callback failed")

    def _pause(self, error):
        unconfirmed = bool(getattr(error, "unconfirmed", False))
        if isinstance(error, AutoSwitchDenied):
            message = str(error)
        else:
            message = f"自动切换电源计划失败，已暂停自动挡（不会自动重试）：{error}"
        with self._lock:
            already = self._paused
            self._paused = True
            self._reason = message
            self._issue = ""
        if not already or unconfirmed:
            event = {"type": "paused", "message": message,
                     "unconfirmed": unconfirmed}
            if unconfirmed:
                event["recovery"] = {"kind": "active"}
            self._emit(event)

    def _write_active(self, plan_id, expected_active, before_submit=None):
        """Do not issue a pending switch after stop has been accepted.

        The desktop operation guard serialises this with foreground writes
        and final window-close acceptance. This additional lock gives stop()
        the same ordering when the engine is used without a desktop window.
        """
        with self._write_lock:
            if self._stop.is_set():
                return False
            if self._set_active is None:
                if before_submit is None:
                    activate_unprivileged(plan_id, expected_active)
                else:
                    activate_unprivileged(plan_id, expected_active, before_submit=before_submit)
            else:
                if before_submit is not None:
                    before_submit()
                self._set_active(plan_id)
            return True

    # -------------------------------------------------------------- public API
    def configure(self, auto_settings, *, restore_on_disable=False):
        """Apply validated settings.

        Disabling while engaged ends the round WITHOUT switching back by
        default (the user may be mid-game; no surprise plan changes).  Pass
        ``restore_on_disable=True`` to restore immediately according to the
        restore policy (only if the user has not overridden this round).
        Re-enabling (False -> True) clears a previous pause.
        """
        config = app_settings.validate_autoswitch(auto_settings)
        with self._lock:
            was_enabled = self._config["Enabled"]
            if config != self._config:
                self._configuration_generation += 1
                self._supply_result = None
            self._config = config
            self._issue = ""
            engaged = self._engaged
            if config["Enabled"] and not was_enabled:
                self._paused = False
                self._reason = ""
            elif not config["Enabled"]:
                self._paused = False
                self._reason = ""
        if not config["Enabled"] and engaged:
            self.release(restore=restore_on_disable, reason="disabled")

    def release(self, *, restore=False, reason="released"):
        """End the current round now; optionally restore per policy."""
        with self._tick_lock:
            with self._lock:
                if not self._engaged:
                    return
                overridden = self._overridden
                restore_plan = self._restore_target()
                set_plan = self._set_plan
                self._reset_round()
            switched = False
            if restore and not overridden and restore_plan:
                try:
                    current = self._get_active()
                    if current == set_plan and restore_plan != current:
                        switched = self._write_active(restore_plan, current)
                except Exception as error:
                    self._pause(error)
                    return
            if switched:
                self._emit({"type": "restored", "plan": restore_plan, "previous": current, "switched": True,
                            "message": "自动切换已关闭，已恢复原电源计划。"})
            else:
                self._emit({"type": "released", "reason": reason,
                            "message": "自动切换本轮已结束，未更改当前电源计划。"})

    def resume(self):
        with self._lock:
            self._paused = False
            self._reason = ""
            self._issue = ""
            self._manual_generation += 1

    def pause(self, message="已手动暂停。恢复监测后，下一次检查会按规则处理。"):
        with self._lock:
            self._paused = True
            self._manual_generation += 1
            self._reason = message
        self._emit({"type": "paused", "message": self._reason})

    def reconciled(self):
        with self._lock:
            if self._paused:
                self._reason = "已重新读取系统状态，请核对后选择继续监测。"

    def finish_now(self, restore, *, skip=False):
        """Called under the desktop operation guard, never from a tick.

        Keep the current round latched after an early restore, even when the
        target was already active. A fresh process snapshot and the full
        cooldown are required before another round can start.
        """
        with self._tick_lock:
            with self._lock:
                if not self._engaged:
                    raise ValueError("本轮已结束。请刷新当前状态。")
                self._manual_generation += 1
                target = self._restore_target()
                controlled = self._set_plan
                overridden = self._overridden
            switched = False
            if restore and not overridden:
                try:
                    current = self._get_active()
                    if current != controlled:
                        overridden = True
                    elif current != target:
                        switched = self._write_active(target, current)
                        if not switched:
                            raise AutoSwitchDenied("自动切换已停止，未执行恢复。")
                except Exception as error:
                    self._pause(error)
                    raise
            with self._lock:
                if skip:
                    self._overridden = True
                    self._skipped = restore and not overridden
                else:
                    self._reset_round()
            if restore and not overridden:
                event = {"type": "restored", "plan": target, "previous": current, "switched": switched,
                         "message": "已按规则恢复。" + ("本轮不再自动切换。" if skip else "")}
            else:
                event = {"type": "released", "reason": "override" if overridden else "keep",
                         "message": "已保留当前计划，本轮不再自动切换。"}
            self._emit(event)
            return event

    def invalidate_scan(self):
        """Reject an in-flight process snapshot, without overriding the active round."""
        with self._lock:
            self._manual_generation += 1

    def note_manual_switch(self, plan_id):
        """Called by the GUI/tray after the user switches plans manually."""
        try:
            plan = resolve_guid(plan_id)
        except ValueError:
            plan = None
        with self._lock:
            self._manual_generation += 1
            if not self._engaged or self._overridden or plan == self._set_plan:
                return
            self._overridden = True
            process = self._process
            expected = self._set_plan
        self._emit({"type": "override", "plan": plan, "expected": expected,
                    "origin": "application_action", "process": process,
                    "message": "检测到手动切换计划，本轮自动切换将尊重你的选择，结束后不再回切。"})

    def status(self):
        with self._lock:
            remaining = 0.0
            if self._cooldown_until is not None:
                remaining = max(0.0, self._cooldown_until - self._clock())
            return {
                "enabled": bool(self._config["Enabled"]),
                "paused": self._paused,
                "reason": self._reason,
                "issue": self._issue,
                "round": self._round,
                "engaged": self._engaged,
                "switched": self._switched,
                "count": len(self._matched),
                "matchedProcesses": [] if self._issue or self._paused else list(self._matched),
                "target": self._config["TargetPlan"],
                "restore": self._restore_target(),
                "cooling": self._cooldown_until is not None,
                "cooldownCause": self._cooldown_cause,
                "supplyState": self._supply_result,
                "skipped": self._skipped,
                "process": self._process,
                "previous": self._previous,
                "overridden": self._overridden,
                "cooldownRemaining": round(remaining, 1),
            }

    # ---------------------------------------------------------------- engine
    def _restore_target(self):
        if self._config["Restore"] == "plan":
            return self._config["RestorePlan"]
        return self._previous

    def _report_read(self, issue):
        # Only report transitions. Never copy exception text, paths or window
        # titles into the activity history, or count a failed scan as an exit.
        with self._lock:
            if self._issue == issue:
                return
            self._issue = issue
        self._emit({"type": "unavailable" if issue else "available",
                    "message": issue or "已恢复读取，继续按当前规则检查。"})

    def _read_active(self):
        try:
            current = self._get_active()
            if not current:
                raise ValueError("Missing active plan")
            return current
        except Exception as error:
            raise _ActiveUnavailable from error

    def _matching(self, config):
        names = self._list_processes()
        if (not isinstance(names, (set, frozenset, list, tuple))
                or any(type(name) is not str or not name for name in names)):
            raise ValueError("Process-name observation is unverified.")
        return sorted(set(config["Processes"]) & {name.lower() for name in names})

    def _supply_state(self, config):
        if "Supply" not in config:
            return "not_required"
        try:
            snapshot = observe_supply(self._read_supply())
        except (OSError, ValueError, RuntimeError, TypeError):
            snapshot = observe_supply(None)
        return power_condition(config["Supply"], snapshot)

    def _recheck_condition(self, config, *, engaged):
        # Only conditional rules do extra reads, immediately before each
        # automatic write. Manual restore remains an explicit local choice.
        def verify():
            try:
                running = self._matching(config)
                power = self._supply_state(config) if running else "not_required"
            except Exception as error:
                raise _ConditionChanged from error
            if ((running and power == "unverified")
                    or bool(running and power == "met") is not engaged):
                raise _ConditionChanged
        return verify if "Supply" in config else None

    def _interrupt_cooldown(self):
        with self._lock:
            self._cooldown_until = None
            self._cooldown_cause = None

    def tick(self):
        """Run one evaluation; never raises."""
        try:
            with self._tick_lock:
                with self._guard() as acquired:
                    if not acquired:
                        return
                    with self._lock:
                        config = self._config  # configure() replaces this object.
                        manual = self._manual_generation
                        if not config["Enabled"] or self._paused or self._stop.is_set():
                            return

                # Process enumeration is read-only. Do not reject foreground
                # commands while waiting for the OS to return the snapshot.
                try:
                    matched = self._matching(config)
                    supply = self._supply_state(config) if matched else "not_required"
                except Exception:
                    matched = None
                with self._guard() as acquired:
                    if not acquired:
                        return
                    with self._lock:
                        if (config is not self._config or manual != self._manual_generation
                                or self._paused or self._stop.is_set()):
                            return
                        self._supply_result = supply if matched is not None else None
                    if matched is None:
                        if "Supply" in config:
                            self._interrupt_cooldown()
                        self._report_read("无法读取进程列表，等待下次检查。")
                        return
                    try:
                        issue = self._evaluate(config, matched, supply)
                    except _ActiveUnavailable:
                        # A confirmed reentry cancels an old cooldown even
                        # when Windows cannot tell us which plan is active.
                        with self._lock:
                            if self._engaged and matched:
                                self._cooldown_until = None
                                self._cooldown_cause = None
                                self._matched = tuple(matched)
                                self._process = matched[0]
                        if "Supply" in config:
                            self._interrupt_cooldown()
                        self._report_read("无法读取当前计划，等待下次核对。")
                    except _ConditionChanged:
                        self._interrupt_cooldown()
                        self._report_read("供电或应用状态已变化，等待下次核对。")
                    else:
                        self._report_read(issue or "")
        except Exception:
            LOG.exception("auto-switch tick failed")

    def _evaluate(self, config, matched, supply):
        now = self._clock()

        with self._lock:
            engaged = self._engaged
        if not engaged:
            if matched and supply == "unverified":
                return "无法核对当前供电，等待下次检查。"
            if matched and supply == "not_met":
                return
            if matched:
                self._engage(matched, config)
            return

        # Another plan may become active without trustworthy evidence of who changed it.
        with self._lock:
            check = not self._overridden
            set_plan = self._set_plan
        if check:
            current = self._read_active()
            if current != set_plan:
                with self._lock:
                    self._overridden = True
                    process = self._process
                self._emit({"type": "override", "plan": current, "expected": set_plan,
                            "origin": "unconfirmed_external", "process": process,
                            "message": "检测到当前计划与规则目标不同，来源未确认。本轮保留当前计划，不再自动回切。"})

        # Power changes must not give a manually overridden round fresh
        # authority while one of the original processes still runs.
        conditional_miss = bool(matched and not self._overridden and supply == "not_met")
        if matched and not self._overridden and supply == "unverified":
            self._interrupt_cooldown()
            return "无法核对当前供电，等待下次检查。"
        if matched and not conditional_miss:
            with self._lock:
                changed = self._cooldown_until is not None or self._matched != tuple(matched)
                self._cooldown_until = None
                self._cooldown_cause = None
                self._process = matched[0]
                self._matched = tuple(matched)
            if changed:
                self._emit({"type": "matched", "process": matched[0],
                            "message": f"本轮匹配 {len(matched)} 个应用，继续等待全部退出。"})
            return
        with self._lock:
            self._matched = ()
            self._cooldown_cause = "supply" if conditional_miss else "applications"
            if self._cooldown_until is None:
                self._cooldown_until = now + config["CooldownSeconds"]
                process = self._process
                start_cooldown = True
            else:
                start_cooldown = False
            due = now >= self._cooldown_until
        if start_cooldown:
            self._emit({"type": "cooldown", "process": process,
                        "seconds": config["CooldownSeconds"],
                        "message": ("匹配应用已退出，冷却后结束本轮，保留当前计划。"
                                    if self._overridden else "供电条件不再满足，冷却确认后将回切电源计划。"
                                    if conditional_miss else "触发进程已退出，冷却确认后将回切电源计划。")})
        if due:
            self._finish(config)

    def _engage(self, matched, config):
        target = config["TargetPlan"]
        verify = self._recheck_condition(config, engaged=True)
        process = matched[0]
        previous = self._read_active()
        switched = False
        if previous != target:
            try:
                if not self._write_active(target, previous, verify):
                    return
            except _ConditionChanged:
                raise
            except Exception as error:
                self._pause(error)
                return
            switched = True
        elif verify is not None:
            verify()
        with self._lock:
            self._engaged = True
            self._round += 1
            self._switched = switched
            self._matched = tuple(matched)
            self._process = process
            self._previous = previous
            self._set_plan = target
            self._overridden = False
            self._cooldown_until = None
            self._cooldown_cause = None
        self._emit({"type": "engaged", "process": process, "plan": target,
                    "previous": previous, "switched": switched,
                    "message": f"检测到 {process}，" + (
                        "已自动切换到目标电源计划。" if switched else "已在目标计划，无需切换。")})

    def _finish(self, config):
        with self._lock:
            overridden = self._overridden
            restore_plan = self._restore_target()
            set_plan = self._set_plan
            process = self._process
            cause = self._cooldown_cause
        if overridden:
            with self._lock:
                self._reset_round()
            self._emit({"type": "released", "reason": "override", "process": process,
                        "message": "触发进程已退出；本轮已让位或提前结束，未再次自动回切。"})
            return
        switched = False
        if restore_plan:
            current = self._read_active()
            if current != set_plan:
                # Changed behind our back between ticks: respect it.
                with self._lock:
                    self._reset_round()
                self._emit({"type": "released", "reason": "override", "process": process,
                            "plan": current, "expected": set_plan, "origin": "unconfirmed_external",
                            "message": "触发进程已退出；当前计划与规则目标不同，来源未确认，未自动回切。"})
                return
            if restore_plan != current:
                try:
                    if not self._write_active(restore_plan, current, self._recheck_condition(config, engaged=False)):
                        return
                except _ConditionChanged:
                    raise
                except Exception as error:
                    self._pause(error)
                    return
                switched = True
        with self._lock:
            self._reset_round()
        self._emit({"type": "restored", "plan": restore_plan, "process": process,
                    "previous": set_plan if restore_plan else None, "switched": switched,
                    "message": ("供电条件不再满足，已恢复电源计划。" if cause == "supply"
                                else "触发进程已全部退出，已恢复电源计划。")})

    def handoff_evidence(self):
        """Internal snapshot captured under the shared desktop operation guard."""
        with self._lock:
            return (self._configuration_generation, self._round, self._engaged,
                    self._set_plan, self._restore_target(), self._overridden)

    def fence_idle_handoff(self, timeout=0.25):
        """Permanently disarm this idle legacy writer; never restore or restart.

        Caller must hold the shared operation guard. Timeout/uncertain exit
        leaves the fence closed, but does not establish successful quiescence.
        """
        with self._write_lock, self._lock:
            if self._engaged:
                raise RuntimeError("An engaged legacy round requires an explicit decision.")
            self._handed_off = True
            self._stop.set()
        self.stop(timeout=timeout)
        if not self.handoff_quiescent():
            raise RuntimeError("Legacy worker exit could not be confirmed.")

    def handoff_quiescent(self):
        with self._lock:
            return (self._handed_off and self._stop.is_set() and not self._engaged
                    and self._thread is None)

    # ---------------------------------------------------------------- thread
    def auxiliary_available(self):
        with self._lock:
            return (not self._handed_off and not
                    (self._stop.is_set() and self._thread is not None and self._thread.is_alive()))

    def start(self):
        with self._lock:
            if self._handed_off or (self._thread is not None and self._thread.is_alive()):
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="AutoSwitcher", daemon=True)
            self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            if self._auxiliary is not None and self._auxiliary.active:
                self._auxiliary.tick()
            self.tick()
            with self._lock:
                if (self._auxiliary is not None and not self._auxiliary.active
                        and not self._config["Enabled"] and not self._stop.is_set()):
                    # Publish that this worker will do no more work before
                    # a concurrently enabled feature calls start().
                    self._thread = None
                    return
                interval = self._config["IntervalSeconds"]
            if self._stop.wait(interval):
                break

    def stop(self, timeout=20.0):
        """Signal stop and return True only when no worker remains."""
        with self._write_lock:
            self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lock:
            # A timed-out worker still owns its round. Retain its reference so
            # start() cannot clear the stop event and launch a second worker.
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
            return self._thread is None


__all__ = ["AutoSwitcher", "AutoSwitchDenied", "AutoSwitchUnconfirmed",
           "activate_unprivileged", "DENIED_MESSAGE"]
