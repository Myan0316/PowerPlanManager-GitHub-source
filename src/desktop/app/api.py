import os
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import threading
import time
import uuid

import webview

from core.rules import app_list
from core.common import app_settings, appearance
from core.power import batch_protocol
from core.platform import elevation
from core.monitoring import hardware
from core.power import home_presets, power_plans
from core.scheduling import processes
from core.power import presets
from core.platform import system_power
from core.rules.switch_explanation import TimelineReportPreview, explain, possible_plan_conflict
from core.monitoring import monitor_active_plan
from core.monitoring.monitor_metrics import MAX_SAMPLE_AGE_MS, project_sample
from core.common.version import VERSION
from desktop.power.authorization import ParameterGrant
from desktop.rules.autoswitch import AutoSwitcher
from desktop.power.draft_copy_preflight import CopyPreflight, CopyVisibilityChanged
from desktop.monitoring.monitor_comparison_session import MonitorComparisonSession, NativeSampleContext
from desktop.power.operations import SYSTEM32, execute
from desktop.app import login
from desktop.power import recovery
from desktop.rules import rule_startup_guard

HELPER_DRAIN_MESSAGE = "Windows 授权进程尚未确认退出；已暂停电源写入，请稍后核对。"
LOCAL_RULE_STOP_MESSAGE = "多规则会话已接管。请先在自动切换中选择保留当前或恢复并停止。"


MUTATING_ACTIONS = {
    "copy", "rename", "delete", "save", "saveBatch", "reveal", "restoreVisibility", "createPreset",
}


class OperationBusy(RuntimeError):
    """No operation was started. A later deliberate submission is safe."""


class HelperCloseBlocked(RuntimeError):
    """A desktop close cannot transfer an unconfirmed writer lease."""


class PlanApi:
    def __init__(self, *, catalog_store=None):
        self._lock = threading.Lock()
        self._appearance_lock = threading.Lock()
        self._unknown_state = False
        self._pending_recovery = None
        self._rule_startup_blocker = None
        self._check_rule_startup()
        self._previous = None
        self._batches = {}
        self._reconciled_batch = None
        self._copies = {}
        self._history = deque(maxlen=20)
        self._timeline_report = TimelineReportPreview()
        self._draft_summary = []
        self._draft_revision = -1
        self._copy_preflight = CopyPreflight(visible_scope=self._rule_backup_visibility_epoch)
        self._rule_stage_lock = threading.Lock()
        self._rule_stage_generation = 0
        self._rule_stage_review = None
        self._rule_archive_generation = 0
        self._rule_archive_review = None
        self._session_writer_lease = None
        # Only the real desktop lifecycle can attach a release-admitted
        # owner setup; a renderer or background caller cannot bind a session.
        self._local_rule_session = None
        self._owned_rule_setup = None
        self._owned_rule_setup_lock = threading.Lock()
        self._allow_background = False
        self._desktop_visibility_lock = threading.Lock()
        self._desktop_visibility_epoch = 0
        self._desktop_visible = True
        from desktop.power.personal_preset_rebase import RebaseSession
        self._personal_preset_rebase = RebaseSession()
        from desktop.rules.rule_draft_backup import DraftBackupSession
        self._rule_backup = DraftBackupSession(source=self._rule_backup_source,
                                               visibility_epoch=self._rule_backup_visibility_epoch,
                                               without_visibility_change=self._rule_backup_visibility_guard,
                                               without_source_writes=self._rule_backup_source_guard)
        from core.monitoring.hardware_inventory import HardwareInventory
        self._hardware_inventory = HardwareInventory()
        from desktop.monitoring.hardware_image import HardwareImagePreview
        self._hardware_image = HardwareImagePreview()
        self._hardware_image_epoch = object()
        from core.scheduling.cpu_catalog_store import CpuCatalogStore
        # Native constructor injection is for a qualified catalog store.
        # The production default has no trusted source/key and cannot write.
        self._cpu_catalog_store = CpuCatalogStore() if catalog_store is None else catalog_store
        self._monitor = None
        self._monitor_stop = threading.Event()
        self._monitor_worker = None
        self._monitor_last = None
        self._monitor_reading = None
        self._monitor_reading_scope = None
        self._cpu_history = deque(maxlen=60)
        self._monitor_min_session = 1
        self._monitor_lock = threading.Lock()
        self._monitor_issued_session = 0
        self._inventory_issued_session = 0
        self._inventory_min_session = 1
        self._inventory_active_session = None
        self._monitor_session = 0
        self._monitor_generation = -1
        self._monitor_paused = False
        self._monitor_comparison = MonitorComparisonSession()
        self._monitor_view_key = None
        self._monitor_comparison_revision = -1
        self._monitor_epoch = None
        self._config_issue = ""
        try:
            self._settings = app_settings.read_settings(strict=True)
        except ValueError as error:
            self._settings = app_settings.defaults()
            self._config_issue = str(error)
        self._workspace = "normal"
        from desktop.scheduling.app_priority_inspector import PriorityInspector
        self._priority_inspector = PriorityInspector()
        self._priority_epoch = object()
        from desktop.scheduling.process_group_preview_bridge import ProcessGroupPreviewBridge
        self._process_preview_bridge = ProcessGroupPreviewBridge(
            visible=self._process_preview_visible,
            sampler=lambda: getattr(self, "_process_metrics_sampler", None),
            store=self._process_group_store,
            read_architecture=self._read_cpu_architecture_pair)
        from desktop.scheduling.process_application_icons import ProcessApplicationIcons
        self._process_icon_service = ProcessApplicationIcons()
        self._process_icon_epoch = object()
        self._grant = None
        from desktop.scheduling.scheduling_policy_coordinator import SchedulingPolicyCoordinator
        self._bound_affinity_policy = SchedulingPolicyCoordinator(self)
        self._switcher = AutoSwitcher(guard=self._background_guard, notify=self._notify,
                                      auxiliary=self._bound_affinity_policy)
        self._switcher.configure(self._settings["AutoSwitch"])
        self._tray = None
        self._closing = False
        self._ready = False
        self._startup = {}
        self._last_batch = None

    def _check_rule_startup(self):
        # Latch startup evidence separately: ordinary plan refresh only
        # reconciles writes made through the existing PlanApi in this process.
        if self._rule_startup_blocker is None:
            current = rule_startup_guard.read_startup_status()
            if current != rule_startup_guard.CLEAR:
                self._rule_startup_blocker = current
        return self._rule_startup_blocker is None

    @contextmanager
    def _background_guard(self):
        acquired = self._lock.acquire(blocking=False)
        try:
            yield (acquired and not self._unknown_state and not self._closing
                   and not self._local_rule_requires_stop()
                   and self._check_rule_startup() and elevation.helper_drain_confirmed())
        finally:
            if acquired:
                self._lock.release()

    def _notify(self, event):
        # AutoSwitcher calls this while holding the shared operation guard.
        # Record uncertainty before notifying the UI; do not acquire that same
        # non-reentrant lock again from the callback.
        if event.get("unconfirmed"):
            self._mark_unknown(event.get("recovery"))
        if event.get("switched") or event.get("type") == "override":
            self._previous = None
        # A native error may include paths. Keep the detailed explanation in
        # the live alert only, never copy arbitrary exception text to history.
        summary = event.get("message", "")
        if event["type"] == "paused":
            summary = "切换结果未确认，已暂停。" if event.get("unconfirmed") else "自动切换已暂停。"
        now = datetime.now(timezone.utc)
        self._history.append({"time": now.astimezone().strftime("%H:%M:%S"),
                              "observed_at_ms": int(now.timestamp() * 1000),
                              "type": event["type"], "message": summary,
                              "plan": event.get("plan"), "previous": event.get("previous"),
                              "expected": event.get("expected"), "origin": event.get("origin"),
                              "switched": event.get("switched"), "unconfirmed": event.get("unconfirmed")})
        if self._tray and not self._closing:
            self._tray.post(event)

    def _configure(self):
        if self._local_rule_requires_stop():
            return
        config = self._settings["AutoSwitch"]
        self._switcher.configure(config)
        if (config["Enabled"] and self._ready and self._allow_background and not self._closing
                and not self._unknown_state and self._check_rule_startup()
                and elevation.helper_drain_confirmed()):
            self._switcher.resume()
            self._switcher.start()
        elif not config["Enabled"] and not self._scheduling_policy_active():
            self._switcher.stop()

    def _shutdown(self):
        # Normal window exits reserve closing in _begin_close(). This fallback
        # also serialises shutdown with an already-running operation.
        with self._lock:
            self._closing = True
        self._monitor_stop.set()
        if self._monitor_worker is not None:
            self._monitor_worker.join()
        multi_drained = self._local_rule_session is None or self._local_rule_session.shutdown() is True
        drained = self._switcher.stop()
        policy = getattr(self, "_bound_affinity_policy", None)
        scheduling_drained = drained is True and (policy is None or policy.close() is True)
        self._priority_inspector.close()
        if (bridge := getattr(self, "_process_preview_bridge", None)) is not None:
            bridge.close()
        if (migration := getattr(self, "_personal_preset_rebase", None)):
            migration.clear()
        self._end_grant()
        with self._monitor_lock:
            self._monitor_paused = True
            self._close_monitor()
            self._monitor_reading = None
            self._cpu_history.clear()
        # Any helper whose exit wasn't proved during a write keeps its exact
        # handle. Closing the widget must not grant an affirmative drain.
        return multi_drained and scheduling_drained and elevation.helper_drain_confirmed()

    def _drop_monitor_comparison(self):
        self._monitor_comparison.leave(self._monitor_epoch)
        self._monitor_epoch = None

    def _close_monitor(self):
        self._monitor_view_key = None
        self._drop_monitor_comparison()
        if self._monitor is not None:
            self._monitor.close()
            self._monitor = None

    def _display_changed(self, visible):
        if not visible:
            self._process_icon_epoch = object()
            self._hardware_image_epoch = object()
            if (image := getattr(self, "_hardware_image", None)) is not None:
                image.clear()
            if (bridge := getattr(self, "_process_preview_bridge", None)) is not None:
                bridge.close()
            if (combination := getattr(self, "_performance_combination", None)):
                combination.revoke()
            # Latch on arrival even if an automatic native check is holding
            # the visibility lock. Its final dispatch rechecks the latch.
            policy = getattr(self, "_bound_affinity_policy", None)
            if policy is not None:
                policy.revoke()
        with self._desktop_visibility_lock:
            if not visible:
                self._priority_epoch = object()
                self._desktop_visibility_epoch += 1
                self._invalidate_monitor_sessions_locked()
                if (migration := getattr(self, "_personal_preset_rebase", None)):
                    migration.clear()
            self._desktop_visible = visible
        if not visible:
            self._priority_inspector.close()
            if self._grant:
                self._grant.revoke()
            # Reject requests issued before the native hide even if the JS
            # visibility event cannot be delivered until after the next show.
            def pause():
                with self._monitor_lock:
                    if self._monitor_session < self._monitor_min_session:
                        self._monitor_paused = True
                        self._pause_monitor_view()
            if self._monitor is not None:
                threading.Thread(target=pause, name="PauseMonitor", daemon=True).start()

    def preferences(self):
        return {"settings": self._settings, "version": VERSION, "issue": self._config_issue,
                "login": self.read_login_registration_locally(), "tray": bool(self._tray and self._tray.available),
                "startup": self._startup.copy(), "lastBatch": self._last_batch,
                "ruleSupplyCondition": True}

    def _ensure_config(self):
        if self._config_issue:
            raise ValueError(self._config_issue + " 请在常规设置中确认重置。")

    def reset_preferences(self):
        with self._exclusive():
            if not self._config_issue:
                raise ValueError("原设置没有损坏，无需重置。")
            self._settings = app_settings.save_settings(app_settings.defaults())
            self._config_issue = ""
            return self.preferences()

    def read_login_registration_locally(self):
        """Read our current-user registry entry, not Windows' effective switch."""
        epoch = self._visible_desktop_epoch()
        if epoch is None:
            return {"state": "unknown", "message": "当前窗口不可用，未读取登录登记。"}
        observed = login.status()
        if self._visible_desktop_epoch() != epoch:
            return {"state": "unknown", "message": "窗口状态已变化，本次登记核对无效。"}
        return observed

    def open_windows_startup_apps_locally(self):
        """Explicit local Settings action with no URI, path or verb input."""
        epoch = self._visible_desktop_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        return login.open_windows_startup_apps(allowed=lambda: self._visible_desktop_epoch() == epoch)

    def change_login(self, action, token):
        with self._exclusive():
            self._ensure_config()
            return login.change(action, token)

    def save_preference(self, field, value):
        with self._exclusive():
            self._ensure_config()
            if field == "ProAuthorization":
                if value != "onSave" and not self._entry_supported():
                    raise ValueError("当前版本仅支持保存时按需授权。")
            elif field not in ("StartInTray", "CloseAction", "ExternalReadOnly"):
                raise ValueError("未知的常规设置。")
            if field == "StartInTray" and value and login.status()["state"] != "on":
                raise ValueError("请先核对并开启 Windows 登录启动。")
            if (field == "StartInTray" and value) or (field == "CloseAction" and value == "tray"):
                if not self._tray or not self._tray.available:
                    raise ValueError("托盘不可用，窗口将保持可见。")
            self._settings = app_settings.save_settings({**self._settings, field: value})
            if field == "ProAuthorization":
                self._end_grant()
            return self._settings

    def read_agent_preview(self, name):
        """Show the same permission-checked result as the source adapters."""
        from query_cli import execute
        return execute([name])[1]

    def select_agent_setup_workspace_locally(self):
        from desktop.assistant.agent_setup_workspace import WorkspaceError, check_workspace, choose_directory

        # The renderer supplies no path; only the native single-folder picker
        # can select the workspace. Don't finish a request from an old view.
        epoch = self._visible_desktop_epoch()
        def result(status):
            return {"status": status, "connection": "not_checked"}
        if epoch is None or not webview.windows:
            return result("unavailable")
        try:
            with self._exclusive():
                if self._visible_desktop_epoch() != epoch:
                    return result("unavailable")
                root = choose_directory(webview.windows[0])
                if self._visible_desktop_epoch() != epoch:
                    return result("unavailable")
                if root is None:
                    return result("cancelled")
                found = check_workspace(root)
                if self._visible_desktop_epoch() != epoch:
                    return result("unavailable")
                return {**result("paths_found"), "command": found["command"], "script": found["script"]}
        except OperationBusy:
            return result("busy")
        except WorkspaceError as error:
            return result(str(error) if self._visible_desktop_epoch() == epoch else "unavailable")
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            return result("unavailable")

    def check_agent_setup_config_locally(self, kind, command, script, text):
        """Check user-supplied text locally; no settings, client or file access."""
        from agent_config_check import MAX_CONFIG_BYTES, inspect_config

        if self._closing or not self._desktop_visible:
            return {"status": "check_unavailable", "connection": "not_checked"}
        if type(text) is not str or not text:
            return {"status": "invalid_request", "connection": "not_checked"}
        if len(text) > MAX_CONFIG_BYTES:
            return {"status": "config_too_large", "connection": "not_checked"}
        try:
            raw = text.encode("utf-8")
        except UnicodeError:
            return {"status": "invalid_config", "connection": "not_checked"}
        return inspect_config(raw, kind=kind, command=command, script=script)

    def check_agent_setup_codex_file_locally(self, command, script):
        """Compare only our entry after an explicit native file selection."""
        from agent_config_check import _valid_intent
        from core.power.personal_preset_store import PersonalPresetError
        from desktop.assistant.agent_config_file import check_selected_config, choose_config

        def result(status):
            return {"status": status, "connection": "not_checked"}
        if not _valid_intent("codex", command, script):
            return result("invalid_request")
        epoch = self._visible_desktop_epoch()
        if epoch is None or not webview.windows:
            return result("check_unavailable")
        try:
            if elevation.is_process_elevated() is not False:
                return result("check_unavailable")
            with self._exclusive():
                if self._visible_desktop_epoch() != epoch:
                    return result("check_unavailable")
                path = choose_config(webview.windows[0])
                if self._visible_desktop_epoch() != epoch:
                    return result("check_unavailable")
                if path is None:
                    return result("cancelled")
                status = check_selected_config(path, command=command, script=script)
                if (self._visible_desktop_epoch() != epoch or
                        status not in {"entry_matches", "missing_entry", "marked_disabled",
                                       "conflicting_entry", "needs_review", "invalid_config"}):
                    return result("check_unavailable")
                return result(status)
        except OperationBusy:
            return result("check_unavailable")
        except PersonalPresetError as error:
            if self._visible_desktop_epoch() != epoch:
                return result("check_unavailable")
            safe = {"invalid_selection": "unsupported_file", "file_too_large": "config_too_large",
                    "cleanup_unknown": "cleanup_unknown"}
            return result(safe.get(str(error), "check_unavailable"))
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            return result("check_unavailable")

    def get_cpu_topology(self):
        """Read one local topology snapshot without granting external access."""
        from core.assistant.read_queries import ReadOnlyQueries

        return ReadOnlyQueries().get_cpu_topology()

    def get_cpu_architecture(self):
        """Read CPU architecture facts using the same catalog as native-local preview."""
        from core.scheduling.cpu_architecture import get_cpu_architecture

        return get_cpu_architecture(catalog_store=self._cpu_catalog_store)

    def _read_cpu_architecture_pair(self):
        from core.scheduling.cpu_architecture import _get_cpu_architecture_with_topology

        return _get_cpu_architecture_with_topology(catalog_store=self._cpu_catalog_store)

    def get_cpu_catalog_status(self):
        """Report the active catalog and unavailable operations, without a check or write."""
        from core.scheduling.cpu_model_catalog import CATALOG_VERSION

        catalog, _ = self._cpu_catalog_store.load()
        unconfigured = "update_source_not_configured"
        # No online endpoint or renderer import/rollback authorization has
        # been enabled. A trusted offline fixture can have historical data,
        # but does not confer permission to activate it via this bridge.
        offline_reason = (unconfigured if catalog.update_status == unconfigured
                          else "desktop_catalog_activation_not_enabled")
        return {
            "schema_version": 1,
            "builtin_version": CATALOG_VERSION,
            "active_version": catalog.version,
            "active_source": "builtin" if catalog.version == CATALOG_VERSION else "signed_offline",
            "status": catalog.update_status,
            "update_source_status": unconfigured,
            "last_check_at_ms": None,  # No completed update check.
            "rollback_available": catalog.rollback_available,
            "operations": {
                "check_update": {"enabled": False, "reason": unconfigured},
                "import_offline": {"enabled": False, "reason": offline_reason},
                "rollback": {"enabled": False, "reason": (
                    offline_reason if catalog.rollback_available or offline_reason == unconfigured
                    else "no_verified_previous_version")},
            },
        }

    def list_process_metrics(self):
        """Sample live process list with CPU%, memory MB, and thread counts."""
        from core.scheduling.process_metrics import ProcessMetricsSampler

        sampler = getattr(self, "_process_metrics_sampler", None)
        if sampler is None:
            from desktop.scheduling.process_instance_observation import ProcessInstanceObserver
            with self._lock:
                sampler = getattr(self, "_process_metrics_sampler", None)
                if sampler is None:
                    sampler = ProcessMetricsSampler(identity_factory=ProcessInstanceObserver)
                    self._process_metrics_sampler = sampler
        result = sampler.sample()
        try:
            session = self._process_group_store().refresh_members(sampler._current_observed_instances())
            result.update(group_members=session["members"], group_session_revision=session["session_revision"])
        except (OSError, RuntimeError, ValueError):
            result.update(group_members={}, group_session_revision=None)
        return result

    def get_per_core_utilization(self):
        """Sample per-logical-processor CPU utilization percentages."""
        from core.scheduling.process_metrics import ProcessMetricsSampler

        sampler = getattr(self, "_per_core_sampler", None)
        if sampler is None:
            sampler = ProcessMetricsSampler()
            self._per_core_sampler = sampler
        return {"per_core": sampler._sample_per_core()}

    def _process_group_store(self):
        from core.scheduling.process_group_config import ProcessGroupStore

        store = getattr(self, "_process_group_config_store", None)
        if store is None:
            with self._lock:
                store = getattr(self, "_process_group_config_store", None)
                if store is None:
                    store = ProcessGroupStore()
                    self._process_group_config_store = store
        return store

    def load_process_groups(self):
        store = self._process_group_store()
        sampler = getattr(self, "_process_metrics_sampler", None)
        if sampler is not None:
            store.refresh_members(sampler._current_observed_instances())
        return store.load()

    def save_process_groups(self, config):
        """Reject older blind overwrite requests; group drafts require a revision."""
        raise RuntimeError("分组配置需要重新读取后按修订号保存。")

    def edit_process_groups(self, expected_revision, action, payload):
        sampler = getattr(self, "_process_metrics_sampler", None)
        current = sampler._current_observed_instances if sampler is not None else lambda: frozenset()
        return self._process_group_store().edit(expected_revision, action, payload, current=current)

    def import_process_groups(self, expected_revision, config):
        return self._process_group_store().import_config(expected_revision, config)

    def export_process_groups(self):
        return self._process_group_store().export_config()

    def move_process_group_instances(self, expected_revision, expected_session_revision, group_id, targets):
        sampler = getattr(self, "_process_metrics_sampler", None)
        if sampler is None:
            return {"status": "invalid", "reason": "instance_changed"}
        return self._process_group_store().move(expected_revision, expected_session_revision, group_id, targets,
                                                 sampler._observed_instance, sampler._current_observed_instances)

    def _process_preview_visible(self):
        tray = getattr(self, "_tray", None)
        native_scope = getattr(tray, "scheduling_scope_observed", None)
        return bool(self._priority_visible() and native_scope and native_scope() is True)

    def open_process_preview_view(self):
        """Create a short native-visible workbench read scope; never grant a write."""
        return self._process_preview_bridge.open()

    def close_process_preview_view(self, view):
        if type(view) is str:
            return self._process_preview_bridge.close(view)

    def preview_process_group_assignment(self, view, request):
        """Read explicit live-instance settings against one verified topology."""
        result = self._process_preview_bridge.preview(view, request)
        if result.get("status") == "ready":
            from desktop.scheduling.process_instance_write_bridge import mode_available, MAX_NATIVE_TARGETS

            token = result.get("preview_token")
            if (mode_available(self, result.get("mode")) and 1 <= result.get("target_count", 0) <= MAX_NATIVE_TARGETS
                    and self._process_preview_bridge._receipt(view, token) is not None):
                result["write_available"] = True
        return result

    def _process_instance_writer(self):
        from desktop.scheduling.process_instance_write_bridge import ProcessInstanceWriteBridge

        writer = getattr(self, "_process_instance_write_bridge", None)
        if writer is None:
            with self._lock:
                writer = getattr(self, "_process_instance_write_bridge", None)
                if writer is None:
                    writer = ProcessInstanceWriteBridge(self)
                    self._process_instance_write_bridge = writer
        return writer

    def apply_process_group_preview_locally(self, view, preview_token):
        """Staged exact-instance write route; release-disabled before any work."""
        from desktop.scheduling.process_instance_write_bridge import any_mode_released, _blocked

        if not any_mode_released():
            return _blocked("read_only")
        return self._process_instance_writer().apply(view, preview_token)

    def read_process_group_restore_candidate_locally(self, view, target):
        """Read-only first-original/last-verified/current comparison."""
        from desktop.scheduling.process_instance_write_bridge import any_mode_released

        if not any_mode_released():
            return {"status": "blocked", "reason": "read_only", "write_available": False}
        return self._process_instance_writer().read_restore_candidate(view, target)

    def recheck_process_group_instance_locally(self, view, target):
        """Read an unresolved exact-process result; never admit another write."""
        writer = getattr(self, "_process_instance_write_bridge", None)
        if writer is None:
            return {"status": "blocked", "reason": "unconfirmed_record_unavailable",
                    "write_available": False, "restore_available": False}
        return writer.recheck_unknown(view, target)

    def restore_process_group_instance_locally(self, view, target):
        """Staged local exact-instance restore; no persistent recovery authority."""
        from desktop.scheduling.process_instance_write_bridge import any_mode_released, _blocked

        if not any_mode_released():
            return _blocked("read_only")
        return self._process_instance_writer().restore(view, target)

    def get_process_application_icons(self, targets):
        """Read icon pixels of verified local process images; accept no file paths."""
        epoch = self._process_icon_epoch
        return self._process_icon_service.get(targets, sampler=getattr(self, "_process_metrics_sampler", None),
            allowed=lambda: self._process_icon_epoch is epoch and self._process_preview_visible())

    def get_process_group_write_capabilities(self):
        """Group drafts are read-only until exact-instance confirmation is available."""
        from desktop.scheduling.process_instance_write_bridge import mode_available

        return {"affinity": "available" if mode_available(self, "affinity") else "read_only",
                "cpuset": "available" if mode_available(self, "cpu_sets") else "read_only",
                "reason": "instance_confirmation_required"}

    def apply_process_group_rules(self, targets):
        """Reject legacy name-based requests, including from older WebViews."""
        # A native manual-mode gate does not grant authority to match by name.
        # Older renderers treat every normal return as “applied.”
        raise RuntimeError("当前仅支持保存分组方案，不能按文件名修改进程。")

    def tray_card_snapshot(self):
        """Read the desktop monitor projection without a second native sampler."""
        with self._monitor_lock:
            reading = self._current_monitor_reading()
        current = project_sample(reading, time.time_ns() // 1_000_000)
        hw = reading if current["status"] == "available" else {}
        now = time.monotonic()
        cached_at = getattr(self, "_tray_plans_at", 0.0)
        plans_list = getattr(self, "_tray_plans_cache", None)
        if plans_list is None or (now - cached_at) >= 5.0:
            try:
                available = power_plans.list_plans()
                plans_list = [{"id": p["id"], "name": p["name"], "active": bool(p["active"])} for p in available]
                self._tray_plans_cache = plans_list
                self._tray_plans_at = now
            except Exception:
                plans_list = []
        active_plan = next((p["name"] for p in plans_list if p["active"]), None)
        status = self._switcher.status() if hasattr(self, "_switcher") else {}
        return {
            "activePlan": active_plan or "未确认",
            "plans": plans_list,
            "power": hw.get("power") or "供电未知",
            "cpu": hw.get("cpu"),
            "mean": hw.get("mean"),
            "peak": hw.get("peak"),
            "sensorSnapshot": current,
            "thermalNote": hw.get("thermalNote"),
            "gpu": hw.get("gpu") or [],
            "autoSwitchEnabled": bool(status.get("enabled") and not status.get("paused")),
            "autoSwitchConfigured": bool(status.get("enabled")),
        }

    def tray_card_set_pinned(self, pinned):
        tray = getattr(self, "_tray", None)
        if tray is not None and type(pinned) is bool:
            tray._dispatch(lambda: tray._set_card_pinned(pinned))

    def tray_card_set_hover(self, inside):
        tray = getattr(self, "_tray", None)
        if tray is not None and type(inside) is bool:
            tray._dispatch(lambda: tray._set_card_hover(inside))

    def tray_card_action(self, action, payload=None):
        import time
        tray = getattr(self, "_tray", None)
        if tray is None:
            return {"ok": False}
        if action == "card-state":
            tray._dispatch(tray._publish_card_state)
            return {"ok": True}
        if action == "close-card":
            tray._dispatch(tray._hide_card)
            return {"ok": True}
        tray._last_card_interact = time.monotonic()
        if action == "show":
            tray._dispatch(tray._show)
            return {"ok": True}
        if action == "settings":
            tray._dispatch(lambda: tray._open("settings"))
            return {"ok": True}
        if action == "exit":
            tray._dispatch(tray._exit)
            return {"ok": True}
        if action == "activate" and isinstance(payload, dict):
            from core.common.validation import resolve_guid
            try:
                plan_id = resolve_guid(payload.get("plan"))
                expected = resolve_guid(payload.get("expected"))
            except ValueError:
                return {"ok": False}
            try:
                # The tray only requests the standard guarded activation.
                # No fallback write after stale state, refusal, or lost receipt.
                plans = self.activate(plan_id, expected_active=expected)
                self._tray_plans_cache = [
                    {"id": p["id"], "name": p["name"], "active": bool(p["active"])}
                    for p in plans
                ]
                self._tray_plans_at = time.monotonic()
                tray._dispatch(lambda: tray._send({"type": "available", "plan": plan_id}))
                return {"ok": True, "plans": self._tray_plans_cache}
            except Exception as error:
                self._tray_plans_cache = None
                return {"ok": False, "unconfirmed": self._unknown_state, "error": str(error)}
        if action == "toggle-auto":
            status = self._switcher.status() if hasattr(self, "_switcher") else {}
            if status.get("enabled"):
                try:
                    if status.get("paused"):
                        self._switcher.resume()
                    else:
                        self._switcher.pause()
                    next_status = self._switcher.status()
                    tray._dispatch(lambda: tray._send({"type": "available"}))
                    return {
                        "ok": True,
                        "autoSwitchEnabled": bool(next_status.get("enabled") and not next_status.get("paused")),
                    }
                except Exception as error:
                    return {"ok": False, "error": str(error)}
            tray._dispatch(lambda: tray._open("settings"))
            return {"ok": True, "openedSettings": True}
        return {"ok": False}

    def get_sleep_wake_timeline_locally(self):
        """Read only while the professional desktop view remains present."""
        from core.monitoring import sleep_wake_timeline

        epoch = self._visible_desktop_epoch()
        if epoch is None or self._workspace != "pro":
            return sleep_wake_timeline.unavailable("view_unavailable")
        snapshot = sleep_wake_timeline.get_sleep_wake_timeline()
        if self._visible_desktop_epoch() != epoch or self._workspace != "pro":
            return sleep_wake_timeline.unavailable("view_unavailable")
        return snapshot

    def preview_cpu_coordinates(self, shown, selected):
        """Compare active logical processor coordinates in the local desktop only."""
        from core.scheduling.cpu_selection_preview import preview_cpu_coordinates

        return preview_cpu_coordinates(shown, selected, read=self.get_cpu_topology)

    def _priority_visible(self):
        return not self._closing and self._desktop_visible and self._workspace == "pro"

    def _priority_view_gate(self):
        epoch = self._priority_epoch
        return epoch, lambda: self._priority_visible() and self._priority_epoch is epoch

    def _adopt_workspace(self, workspace):
        if workspace != "pro" and workspace != self._workspace:
            if (combination := getattr(self, "_performance_combination", None)):
                combination.revoke()
            if (policy := getattr(self, "_bound_affinity_policy", None)):
                policy.revoke()
        with self._desktop_visibility_lock:
            if workspace == self._workspace:
                return
            self._priority_epoch = object()
            self._workspace = workspace
        if workspace != "pro":
            self._process_icon_epoch = object()
            self._hardware_image_epoch = object()
            if (image := getattr(self, "_hardware_image", None)) is not None:
                image.clear()
            if (bridge := getattr(self, "_process_preview_bridge", None)) is not None:
                bridge.close()
            self._priority_inspector.close()

    def _revoke_scheduling_policy(self):
        self._process_icon_epoch = object()
        self._hardware_image_epoch = object()
        if (image := getattr(self, "_hardware_image", None)) is not None:
            image.clear()
        if (bridge := getattr(self, "_process_preview_bridge", None)) is not None:
            bridge.close()
        if (combination := getattr(self, "_performance_combination", None)):
            combination.revoke()
        # Native session events may be queued to the UI after a fast
        # lock/unlock or disconnect/reconnect. Invalidate at the event itself.
        # Never wait behind the worker's visibility/readback lock. revoke()
        # advances the scope generation first, and retires only if not busy.
        if (policy := getattr(self, "_bound_affinity_policy", None)):
            policy.revoke()

    def prepare_priority_scan(self):
        return self._priority_inspector.prepare(allowed=self._priority_visible)

    def list_priority_apps(self, ticket):
        epoch, allowed = self._priority_view_gate()
        return self._priority_inspector.refresh(ticket, scope=epoch, allowed=allowed)

    def cancel_priority_scan(self, ticket):
        self._priority_inspector.cancel(ticket)

    def read_app_priority(self, view, index):
        epoch, allowed = self._priority_view_gate()
        result = self._priority_inspector.observe(view, index, scope=epoch, allowed=allowed)
        return result if allowed() else {"status": "unavailable"}

    def close_priority_view(self, view):
        if type(view) is str:
            return self._priority_inspector.close(view)

    def read_app_default_cpu_sets(self, view, index):
        """Read defaults from the selected local window's existing process handle."""
        epoch, allowed = self._priority_view_gate()
        result = self._priority_inspector.observe_cpu_sets(view, index, scope=epoch, allowed=allowed)
        return result if allowed() else {"status": "unavailable"}

    def read_app_hard_affinity(self, view, index):
        """Read the selected window's current process mask; no write authority."""
        epoch, allowed = self._priority_view_gate()
        result = self._priority_inspector.observe_hard_affinity(view, index, scope=epoch, allowed=allowed)
        return result if allowed() else {"status": "unavailable"}

    def restrict_app_hard_affinity_locally(self, view, index, original, selected, preset=None):
        """One narrowly scoped, native-confirmed process-mask restriction."""
        epoch, allowed = self._priority_view_gate()
        reviewed = {}
        if preset is not None:
            from desktop.scheduling.local_manual_affinity import _ENABLE_MANUAL_AFFINITY
            from desktop.scheduling.local_scheduling_presets import SchedulingPresets

            if not _ENABLE_MANUAL_AFFINITY:
                return {"status": "read_only"}
            try:
                topology, application, source = SchedulingPresets(self).affinity_source(view, index, original, selected, preset)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
                return {"status": "changed_or_unavailable"}
            reviewed = {"expected_topology": topology}
            if application is not None:
                reviewed["expected_image"] = application
                reviewed["apply_guard"] = source
        return self._priority_inspector.change_affinity(
            view, index, restore=False, original=original, selected=selected, scope=epoch, allowed=allowed, **reviewed)

    def restore_app_hard_affinity_locally(self, view, index):
        epoch, allowed = self._priority_view_gate()
        return self._priority_inspector.change_affinity(view, index, restore=True, scope=epoch, allowed=allowed)

    def lower_app_priority_locally(self, view, index, preset=None):
        epoch, allowed = self._priority_view_gate()
        reviewed = {}
        if preset is not None:
            from desktop.scheduling.local_manual_priority import _ENABLE_MANUAL_PRIORITY
            from desktop.scheduling.local_scheduling_presets import SchedulingPresets

            if not _ENABLE_MANUAL_PRIORITY:
                return {"status": "read_only"}
            try:
                application, source = SchedulingPresets(self).priority_source(view, index, preset)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
                return {"status": "changed_or_unavailable"}
            reviewed = {"expected_image": application, "apply_guard": source}
        return self._priority_inspector.change_manual(view, index, restore=False, scope=epoch, allowed=allowed, **reviewed)

    def restore_app_priority_locally(self, view, index):
        epoch, allowed = self._priority_view_gate()
        return self._priority_inspector.change_manual(view, index, restore=True, scope=epoch, allowed=allowed)

    def prepare_app_cpu_sets_locally(self, view, index):
        epoch, allowed = self._priority_view_gate()
        return self._priority_inspector.prepare_cpu_sets(view, index, scope=epoch, allowed=allowed)

    def set_app_cpu_sets_locally(self, view, index, signature, selected, preset=None):
        epoch, allowed = self._priority_view_gate()
        reviewed = {}
        if preset is not None:
            from desktop.scheduling.local_manual_cpu_sets import _ENABLE_MANUAL_CPU_SETS
            from desktop.scheduling.local_scheduling_presets import SchedulingPresets

            if not _ENABLE_MANUAL_CPU_SETS:
                return {"status": "read_only"}
            try:
                topology, application, source = SchedulingPresets(self).cpu_sets_source(view, index, signature, selected, preset)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
                return {"status": "changed_or_unavailable"}
            reviewed = {"expected_topology": topology, "expected_image": application, "apply_guard": source}
        return self._priority_inspector.change_cpu_sets(view, index, restore=False, signature=signature,
                                                        selected=selected, scope=epoch, allowed=allowed, **reviewed)

    def restore_app_cpu_sets_locally(self, view, index):
        epoch, allowed = self._priority_view_gate()
        return self._priority_inspector.change_cpu_sets(view, index, restore=True, scope=epoch, allowed=allowed)

    def leave_app_priority_adjustment(self, view, index):
        """Release either local process adjustment, without restoring or writing."""
        epoch, _ = self._priority_view_gate()
        return self._priority_inspector.abandon_manual(view, index, scope=epoch)

    def cpu_scheduling_preset_target_locally(self, view, index, kind=None):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "target", view, index, kind)

    def list_cpu_scheduling_presets_locally(self):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "list")

    def review_cpu_scheduling_preset_locally(self, view, index, key, revision):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "review", view, index, key, revision)

    def save_cpu_scheduling_preset_locally(self, view, index, revision, request):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "save", view, index, revision, request)

    def export_cpu_scheduling_preset_file_locally(self, key, revision):
        from desktop.scheduling.scheduling_preset_files import run
        return run(self, True, key, revision)

    def import_cpu_scheduling_preset_file_locally(self, revision):
        from desktop.scheduling.scheduling_preset_files import run
        return run(self, False, revision)

    def _scheduling_policy_active(self):
        policy = getattr(self, "_bound_affinity_policy", None)
        return policy is not None and policy.active

    def _scheduling_policy_blocks_handoff(self):
        policy = getattr(self, "_bound_affinity_policy", None)
        return policy is not None and policy.blocks_handoff

    def cpu_scheduling_group_status_locally(self):
        return self._bound_affinity_policy.group_status()

    def enable_cpu_scheduling_group_locally(self, view, picks, revision):
        return self._bound_affinity_policy.enable_group(view, picks, revision)

    def stop_cpu_scheduling_group_keep_locally(self):
        return self._bound_affinity_policy.stop_group_keep()

    def restore_cpu_scheduling_group_member_locally(self, key):
        return self._bound_affinity_policy.restore_group_member(key)

    def cpu_scheduling_policy_status_locally(self):
        return self._bound_affinity_policy.status()

    def enable_cpu_scheduling_policy_locally(self, view, index, key, revision):
        return self._bound_affinity_policy.enable(view, index, key, revision)

    def stop_cpu_scheduling_policy_locally(self, restore):
        return self._bound_affinity_policy.stop(restore)

    def bind_cpu_scheduling_preset_application_locally(self, view, index, key, revision, enabled):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "bind", view, index, key, revision, enabled)

    def remove_cpu_scheduling_preset_locally(self, key, revision):
        from desktop.scheduling.local_scheduling_presets import call
        return call(self, "remove", key, revision)

    def _combination_session(self):
        from desktop.scheduling.performance_combination import PerformanceCombinations
        with self._desktop_visibility_lock:
            session = getattr(self, "_performance_combination", None)
            if session is None:
                session = self._performance_combination = PerformanceCombinations(self)
            return session

    def list_performance_combinations_locally(self):
        from desktop.scheduling.performance_combination import call
        return call(self, "list")

    def save_performance_combination_locally(self, revision, name, plan, preset, cpu_revision):
        from desktop.scheduling.performance_combination import call
        return call(self, "save", revision, name, plan, preset, cpu_revision)

    def remove_performance_combination_locally(self, revision, key):
        from desktop.scheduling.performance_combination import call
        return call(self, "remove", revision, key)

    def preview_performance_combination_locally(self, view, index, key, revision):
        from desktop.scheduling.performance_combination import call
        return call(self, "preview", view, index, key, revision)

    def apply_performance_combination_locally(self, token):
        from desktop.scheduling.performance_combination import call
        return call(self, "apply", token)

    def latest_performance_combination_locally(self):
        from desktop.scheduling.performance_combination import call
        return call(self, "latest")

    def review_plan_locally(self, plan_id):
        from core.assistant.read_queries import ReadOnlyQueries

        return ReadOnlyQueries().review_plan(plan_id)

    def list_setting_explanations_locally(self):
        from core.assistant.setting_explanation import list_setting_explanations

        return list_setting_explanations()

    def list_draft_parameters_locally(self, plan_id):
        from core.assistant.read_queries import ReadOnlyQueries
        from core.common.validation import resolve_guid

        return ReadOnlyQueries().list_power_settings(resolve_guid(plan_id))

    def list_online_preset_samples_locally(self):
        from core.power.online_preset_samples import list_samples

        return list_samples()

    def preview_online_preset_sample_locally(self, sample_id, side):
        from desktop.power.online_preset_sample_preview import preview

        epoch = self._visible_desktop_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        report = preview(sample_id, side)
        return report if self._visible_desktop_epoch() == epoch else {"status": "unavailable"}

    def _visible_desktop_epoch(self):
        with self._desktop_visibility_lock:
            return None if self._closing or not self._desktop_visible else self._desktop_visibility_epoch

    def _ordinary_personal_preset_epoch(self):
        epoch = self._visible_desktop_epoch()
        if epoch is None:
            return None
        try:
            if elevation.is_process_elevated() is not False:
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        return epoch if self._visible_desktop_epoch() == epoch else None

    @contextmanager
    def _personal_preset_publication(self, epoch):
        from core.power.personal_preset_store import PersonalPresetError

        # Linearize only the publish operation with native hide. Never hold
        # this lock during a confirmation dialog, evidence read or staging.
        with self._desktop_visibility_lock:
            if self._closing or not self._desktop_visible or self._desktop_visibility_epoch != epoch:
                raise PersonalPresetError("unavailable")
            yield

    def list_personal_presets_locally(self):
        from core.power.personal_preset_store import PersonalPresetStore
        from desktop.power.personal_preset_delete_win import trusted_directory

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        pending = (epoch, None, {}, {})
        try:
            with self._personal_preset_publication(epoch):
                self._personal_preset_file_snapshot = pending

            store = PersonalPresetStore()
            directory = trusted_directory(store.directory)
            versions = {}
            result = store.list() if directory is None else store.list(versions=versions)
            tickets, exports = {}, {}
            for row in result["items"] if versions else ():
                if row["id"] in versions:
                    ticket = uuid.uuid4().hex
                    tickets[ticket] = row["id"], versions[row["id"]]
                    row["delete_ticket"] = ticket
                    export = uuid.uuid4().hex
                    exports[export] = row["id"], versions[row["id"]]
                    row["export_ticket"] = export
            with self._desktop_visibility_lock:
                if (self._closing or not self._desktop_visible or self._desktop_visibility_epoch != epoch or
                        self._personal_preset_file_snapshot is not pending):
                    return {"status": "unavailable"}
                self._personal_preset_file_snapshot = (epoch, directory, tickets, exports)
            return result
        except (OSError, RuntimeError, ValueError):
            return {"status": "unavailable"}

    def delete_personal_preset_locally(self, ticket):
        from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore
        from desktop.power.personal_preset_delete_win import open_locked, trusted_directory

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None or type(ticket) is not str or len(ticket) != 32:
            return {"status": "unavailable"}
        try:
            with self._exclusive():
                with self._personal_preset_publication(epoch):
                    snapshot = getattr(self, "_personal_preset_file_snapshot", None)
                    if snapshot is None or snapshot[0] != epoch or ticket not in snapshot[2]:
                        return {"status": "changed"}
                    key, version = snapshot[2].pop(ticket)
                directory = snapshot[1]
                if trusted_directory(PersonalPresetStore().directory) != directory or not webview.windows:
                    return {"status": "unavailable"}
                store = PersonalPresetStore(directory)

                @contextmanager
                def current():
                    with self._personal_preset_publication(epoch):
                        if self._personal_preset_file_snapshot is not snapshot:
                            raise PersonalPresetError("changed")
                        yield

                row = store.selected(key, version)
                draft = row["draft"]
                side = "接通电源" if draft["supply"] == "ac" else "使用电池"
                with current():
                    pass
                confirmed = webview.windows[0].create_confirmation_dialog("删除个人预设", (
                    f'删除「{row["name"]}」？\n原基底 GUID：{draft["plan_id"]}'
                    f'\n{side} · {len(draft["changes"])} 项'
                    "\n\n删除后无法从个人预设列表恢复。只删除本机草案，不更改 Windows 电源计划。"
                ))
                with current():
                    pass
                if confirmed is not True:
                    return {"status": "cancelled"}
                if (self._ordinary_personal_preset_epoch() != epoch or
                        trusted_directory(PersonalPresetStore().directory) != directory):
                    return {"status": "unavailable"}
                return store.delete(key, version, open_locked=open_locked, publication=current)
        except PersonalPresetError as error:
            return {"status": str(error)}
        except OperationBusy:
            return {"status": "busy"}
        except (OSError, RuntimeError, ValueError, RecursionError, AttributeError, TypeError):
            return {"status": "unavailable"}

    def export_personal_preset_file_locally(self, ticket):
        from core.power.personal_draft_file import encode_file
        from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore
        from desktop.power import personal_preset_file_win as files
        from desktop.power.personal_preset_delete_win import trusted_directory

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None or type(ticket) is not str or len(ticket) != 32:
            return {"status": "unavailable"}
        try:
            with self._exclusive():
                with self._personal_preset_publication(epoch):
                    current_list = getattr(self, "_personal_preset_file_snapshot", None)
                    if current_list is None or current_list[0] != epoch or ticket not in current_list[3]:
                        return {"status": "changed"}
                    key, version = current_list[3].pop(ticket)
                directory = current_list[1]
                if trusted_directory(PersonalPresetStore().directory) != directory or not webview.windows:
                    return {"status": "unavailable"}
                store = PersonalPresetStore(directory)
                encoded = encode_file(store.selected(key, version))

                @contextmanager
                def current():
                    with self._personal_preset_publication(epoch):
                        if self._personal_preset_file_snapshot is not current_list:
                            raise PersonalPresetError("changed")
                        yield

                with current():
                    pass
                path = files.choose(webview.windows[0], exporting=True)
                with current():
                    pass
                if path is None:
                    return {"status": "cancelled"}
                if (self._ordinary_personal_preset_epoch() != epoch or
                        trusted_directory(PersonalPresetStore().directory) != directory):
                    return {"status": "unavailable"}
                # Don't even stage known-stale data; recheck again after staging.
                store.selected(key, version)

                @contextmanager
                def publication():
                    # Verify after the destination has been staged. Keep the
                    # selected file pinned against write/delete until the
                    # destination rename completes; never claim two-file atomicity.
                    with store.hold_selected(key, version, open_source=files.open_saved_source):
                        with current():
                            yield

                return files.write(path, encoded, publication)
        except PersonalPresetError as error:
            return {"status": str(error)}
        except OperationBusy:
            return {"status": "busy"}
        except (OSError, RuntimeError, ValueError, RecursionError, AttributeError, TypeError):
            return {"status": "unavailable"}

    def import_personal_preset_file_locally(self):
        from core.power.personal_draft_file import parse_file
        from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore
        from core.power.preset_draft import preview_draft
        from desktop.power import personal_preset_file_win as files, personal_preset_rebase as migration
        from desktop.power.personal_preset_delete_win import trusted_directory
        import json

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        try:
            with self._exclusive():
                self._personal_preset_rebase.clear()
                directory = trusted_directory(PersonalPresetStore().directory)
                if directory is None or not webview.windows or self._visible_desktop_epoch() != epoch:
                    return {"status": "unavailable"}
                path = files.choose(webview.windows[0], exporting=False)
                if self._ordinary_personal_preset_epoch() != epoch:
                    return {"status": "unavailable"}
                if path is None:
                    return {"status": "cancelled"}
                if trusted_directory(PersonalPresetStore().directory) != directory:
                    return {"status": "unavailable"}
                plans = None
                with files.open_checked_source(path) as source:
                    if self._visible_desktop_epoch() != epoch:
                        return {"status": "unavailable"}
                    try:
                        item = parse_file(source.data)
                    except ValueError:
                        return {"status": "invalid_file"}
                    observed = {}

                    def read_base(plan):
                        observed.update(self.list_draft_parameters_locally(plan))
                        return observed

                    checked = preview_draft(json.dumps(item["draft"]), read_base)
                    if self._visible_desktop_epoch() != epoch:
                        return {"status": "unavailable"}
                    if observed.get("reason") == "plan_not_found":
                        try:
                            plans = migration.inventory()
                        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                            return {"status": "base_missing"}
                        if item["draft"]["plan_id"] in plans:
                            return {"status": "inventory_changed"}
                    elif checked["status"] != "preview_only":
                        if checked["issues"] == ["没有实际变化，不会创建副本。"]:
                            return {"status": "unchanged"}
                        return {"status": "parameters_unavailable"}
                # Tail reads and checked release are part of the source
                # evidence. Neither original-base success nor a migration
                # offer may escape a window round invalidated during cleanup.
                with self._personal_preset_publication(epoch):
                    if plans is None:
                        return {"status": "draft_only", "name": item["name"], "draft": item["draft"]}
                    return self._personal_preset_rebase.offer(epoch, path, source, item["draft"], plans)
        except (PersonalPresetError, migration.RebaseError) as error:
            return {"status": str(error)}
        except OperationBusy:
            return {"status": "busy"}
        except (OSError, RuntimeError, ValueError, RecursionError, AttributeError, TypeError, KeyError):
            return {"status": "unavailable"}

    def preview_personal_preset_rebase_locally(self, ticket, target):
        from core.common.validation import resolve_guid

        try:
            plan = resolve_guid(target)
        except ValueError:
            return {"status": "invalid_target"}
        if target != plan:  # exact current choice, not an alias or path
            return {"status": "invalid_target"}
        return self._review_personal_preset_rebase(ticket, plan, loading=False)

    def load_personal_preset_rebase_locally(self, ticket):
        return self._review_personal_preset_rebase(ticket, None, loading=True)

    def cancel_personal_preset_rebase_locally(self, ticket):
        if type(ticket) is str and len(ticket) == 32:
            self._personal_preset_rebase.clear(ticket)

    def _review_personal_preset_rebase(self, ticket, target, *, loading):
        from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore
        from desktop.power import personal_preset_file_win as files, personal_preset_rebase as migration
        from desktop.power.personal_preset_delete_win import trusted_directory

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None or type(ticket) is not str or len(ticket) != 32:
            return {"status": "unavailable"}
        current = None
        delivered = False
        try:
            with self._exclusive():
                current = self._personal_preset_rebase.claim(epoch, ticket, "load" if loading else "select")
                if loading:
                    target = current.preview.report["target_id"]
                if target not in current.plans:
                    return {"status": "invalid_target"}
                if trusted_directory(PersonalPresetStore().directory) is None or self._visible_desktop_epoch() != epoch:
                    return {"status": "unavailable"}
                def live():
                    self._personal_preset_rebase.check(current)
                    if self._visible_desktop_epoch() != epoch:
                        raise migration.RebaseError("review_stale")

                def read_inventory():
                    live()
                    return migration.inventory()

                def read_settings(plan, hidden):
                    live()
                    return migration.settings.snapshot(plan, hidden)

                live()
                with files.open_checked_source(current.path) as source:
                    if source != current.source:
                        return {"status": "source_changed"}
                    checked = migration.review(current.draft, current.plans, target,
                                               read_inventory=read_inventory, read_settings=read_settings)
                if self._ordinary_personal_preset_epoch() != epoch:
                    return {"status": "unavailable"}
                # Only publish and advance/consume the existing ticket after
                # the file's tail recheck and cleanup. These can run past the
                # original deadline or race cancellation; no new lease here.
                with self._personal_preset_publication(epoch):
                    result = (self._personal_preset_rebase.loaded(current, checked) if loading
                              else self._personal_preset_rebase.reviewed(current, checked))
                    delivered = True
                    return result
        except migration.RebaseError as error:
            return {"status": str(error)}
        except PersonalPresetError as error:
            status = str(error)
            return {"status": "source_changed" if status in ("changed", "invalid_file", "invalid_selection")
                    else "cleanup_unknown" if status == "cleanup_unknown" else "unavailable"}
        except OperationBusy:
            return {"status": "busy"}
        except (OSError, RuntimeError, ValueError, RecursionError, AttributeError, TypeError, KeyError):
            return {"status": "unavailable"}
        finally:
            if current is not None and not delivered:
                self._personal_preset_rebase.clear(ticket)

    def load_personal_preset_locally(self, preset_id):
        from core.power.personal_preset_store import PersonalPresetStore

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        try:
            item = PersonalPresetStore().load(preset_id)
            if self._visible_desktop_epoch() != epoch:
                return {"status": "unavailable"}
            return {"status": "draft_only", "draft": item["draft"]}
        except (OSError, RuntimeError, ValueError, RecursionError):
            return {"status": "unavailable"}

    def save_personal_preset_locally(self, payload, name):
        from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore, preset_name, review_personal_preset

        epoch = self._ordinary_personal_preset_epoch()
        if epoch is None:
            return {"status": "unavailable"}
        current_display = lambda: self._visible_desktop_epoch() == epoch
        try:
            with self._exclusive():
                if not current_display() or not webview.windows:
                    return {"status": "unavailable"}
                name = preset_name(name)
                review = review_personal_preset(payload, self.list_draft_parameters_locally)
                if not current_display():
                    return {"status": "unavailable"}
                draft, checked = review
                side = "接通电源" if draft["supply"] == "ac" else "使用电池"
                changes = "\n".join(f'{row["name"]}：{row["before"]} → {row["after"]}{row["unit"] or ""}'
                                    for row in checked["changes"])
                message = (f'名称：{name}\n基底 GUID：{draft["plan_id"]}\n仅{side}：\n{changes}'
                           "\n\n只保存本机草案，不创建、启用或更改电源计划。")
                confirmed = webview.windows[0].create_confirmation_dialog("保存个人预设", message)
                if not current_display():
                    return {"status": "unavailable"}
                if confirmed is not True:
                    return {"status": "cancelled"}
                current = review_personal_preset(payload, self.list_draft_parameters_locally)
                if not current_display():
                    return {"status": "unavailable"}
                if review != current:
                    return {"status": "preview_required"}
                return PersonalPresetStore().save(
                    name, draft, publication=lambda: self._personal_preset_publication(epoch))
        except PersonalPresetError as error:
            return {"status": str(error)}
        except OperationBusy:
            return {"status": "busy"}
        except (OSError, RuntimeError, ValueError, RecursionError):
            return {"status": "unavailable"}

    def review_draft_copy_locally(self, payload, copy_name):
        # Returns an on-screen review, not a write authorization. The external
        # CLI and MCP adapters do not expose either of these desktop methods.
        return self._copy_preflight.preview(payload, copy_name)

    def local_draft_copy_result(self, review_id):
        return self._copy_preflight.result(review_id)

    def latest_local_draft_copy_outcome(self):
        """Check this desktop session's last request without OS reads or retry."""
        return self._copy_preflight.latest_outcome()

    def _require_draft_copy_visibility(self, epoch):
        if epoch is None or self._rule_backup_visibility_epoch() != epoch:
            raise ValueError("本机窗口状态已变化，请重新预览。")

    def create_local_draft_copy(self, review_id):
        from core.power.draft_copy_apply import create_inactive

        epoch = self._rule_backup_visibility_epoch()

        def check_visibility():
            self._require_draft_copy_visibility(epoch)

        def recheck():
            self._require_known_state()
            current = self._copy_preflight.recheck(review_id)
            check_visibility()
            return current

        def finish(review):
            try:
                with self._exclusive():
                    try:
                        self._ensure_config()
                        check_visibility()
                        initial = recheck()
                        if initial is not review:
                            return {"status": "not_executed", "message": "草案已变化，请重新预览。"}
                        side = "接通电源" if review.supply == "ac" else "使用电池"
                        changes = "\n".join(f"{row.name}：{row.before} → {row.after}{row.unit or ''}"
                                            for row in review.changes)
                        text = (f"基底：{review.base_name}\n副本名称：{review.target_name}\n仅改{side}：\n{changes}"
                                "\n\n先备份基底，仅创建新计划，不启用、不修改原计划。是否继续？")
                        if webview.windows[0].create_confirmation_dialog("仅创建副本，不启用", text) is not True:
                            return {"status": "not_executed", "message": "已取消，没有创建计划。"}
                        self._require_known_state()
                        check_visibility()
                    except (ValueError, RuntimeError) as error:
                        return {"status": "not_executed", "message": str(error)}
                    copy_id = str(uuid.uuid4())
                    outcome = create_inactive(review, copy_id, recheck=recheck, check_visibility=check_visibility)
                    if outcome["status"] == "unknown":
                        self._mark_unknown({"kind": "draft_copy", "plan": copy_id, "review_id": review_id})
                    return outcome
            except OperationBusy as error:
                return {"status": "not_executed", "message": str(error)}

        # A lost renderer response may request this receipt, never replay it.
        try:
            return self._copy_preflight.execute_once(review_id, finish)
        except CopyVisibilityChanged as error:
            return {"status": "not_executed", "message": str(error)}

    def activate_local_draft_copy(self, review_id):
        """A separate native confirmation for an independently verified copy."""
        from core.power.draft_copy_review import MAX_REVIEW_AGE_MS, verify_copy_contents
        from desktop.power.draft_copy_evidence import capture, monotonic_ms

        epoch = self._rule_backup_visibility_epoch()

        def check_visibility():
            self._require_draft_copy_visibility(epoch)

        with self._exclusive():
            self._ensure_config()
            self._require_known_state()
            check_visibility()
            review, copy_id = self._copy_preflight.verified_copy(review_id)

            def read():
                check_visibility()
                observed = capture(copy_id)
                target = next(plan for plan in observed.plans if plan["id"] == copy_id)
                current = next(plan for plan in observed.plans if plan["active"])
                if current["id"] == copy_id:
                    raise ValueError("副本已经是当前计划，没有重复切换。")
                if target["name"] != review.target_name:
                    raise ValueError("副本名称已变化，请在计划列表中重新核对。")
                verify_copy_contents(review, copy_id, observed.snapshot, changes_applied=True)
                rule = self._switcher.status()
                managed = rule["engaged"] and not rule["overridden"]
                if managed and rule["target"] != current["id"]:
                    raise ValueError("当前计划与正在生效的规则不一致，请先刷新自动切换状态。")
                check_visibility()
                return current, (rule["round"], rule["target"]) if managed else None

            current, managed = read()
            opened_at = monotonic_ms()
            title = "接管本轮自动切换并启用副本" if managed else "启用已核对的副本"
            description = (f"当前启用：{current['name']}\n将启用：{review.target_name}"
                           "\n不会修改或删除任何计划。启用后可单独确认恢复上一个计划。"
                           + ("\n本轮规则将让位，结束时不会自动回切。" if managed else ""))
            if webview.windows[0].create_confirmation_dialog(title, description) is not True:
                return {"status": "cancelled"}
            self._require_known_state()
            if read() != (current, managed) or not 0 <= monotonic_ms() - opened_at <= MAX_REVIEW_AGE_MS:
                raise ValueError("当前计划、自动切换规则或确认时间已变化，未执行启用。请重新核对。")
            self._copy_preflight.claim_activation(review_id, copy_id)
            try:
                def before_submit():
                    if not 0 <= monotonic_ms() - opened_at <= MAX_REVIEW_AGE_MS:
                        raise ValueError("本机确认已过期，请重新核对。")
                    check_visibility()

                power_plans.activate(copy_id, expected_active=current["id"], local_only=True,
                                     before_local_submit=before_submit)
            except Exception as error:
                self._note_error(error, {"kind": "active"})
                self._copy_preflight.record_activation(review_id, "unconfirmed" if self._unknown_state else "failed")
                raise
            self._activated(copy_id, current["id"])
            self._copy_preflight.record_activation(review_id, "verified")
            return {"status": "verified", "plan_id": copy_id, "previous_id": current["id"]}

    def preview_pasted_draft(self, payload):
        from core.power.preset_draft import preview_draft
        from core.assistant.read_queries import ReadOnlyQueries

        return preview_draft(payload, ReadOnlyQueries().list_power_settings)

    def application_file(self, action, names):
        from desktop.rules import app_files
        with self._exclusive():
            return app_files.pick(action, names)

    def preview_processes(self, names, incoming):
        return app_list.preview(names, incoming)

    @staticmethod
    def _rule_preview_snapshot(observe=None):
        """Capture process/condition evidence between complete plan inventories."""
        def fingerprint(rows):
            if not isinstance(rows, (list, tuple)):
                return None
            found = {}
            for row in rows:
                if (not isinstance(row, dict) or type(row.get("id")) is not str
                        or type(row.get("name")) is not str or type(row.get("active")) is not bool
                        or row["id"] in found):
                    return None
                found[row["id"]] = row["name"], row["active"]
            return found

        try:
            before = fingerprint(power_plans.list_plans())
            if before is None:
                return [], None, True
            try:
                if observe is not None:
                    observed = observe()
                else:
                    names = processes.process_names()
                    observed = ([{"name": name} for name in names]
                                if isinstance(names, (list, tuple, set, frozenset))
                                and all(type(name) is str for name in names) else None)
            except (OSError, RuntimeError, ValueError):
                observed = None
            after = power_plans.list_plans()
            final = fingerprint(after)
        except (OSError, RuntimeError, ValueError):
            return [], None, True
        if final is None:
            return [], None, True
        return after, observed, before == final

    def preview_auto_rule(self, draft):
        """Read one Windows snapshot; do not save, set active, or change round state."""
        from dataclasses import replace
        from core.rules.rule_conditions import RuleCondition, observe_supply
        from core.rules.rule_preview import Round, preview_rules, single_rule

        rule = single_rule(draft)
        supply = app_settings.validate_autoswitch(draft).get("Supply")
        if self._unknown_state:
            return {"status": "blocked", "reason": "write_unconfirmed"}
        runtime = self._switcher.status()
        supply_before = observe_supply(system_power.read()) if supply else None
        after, observed, stable = self._rule_preview_snapshot()
        supply_after = observe_supply(system_power.read()) if supply else None

        def round_identity(value):
            return tuple(value[key] for key in ("engaged", "round", "restore", "overridden", "paused"))

        if (self._unknown_state or round_identity(runtime) != round_identity(self._switcher.status())
                or not stable or supply_before != supply_after):
            return {"status": "blocked", "reason": "snapshot_changed"}
        context = None
        if runtime["engaged"]:
            saved = self._settings["AutoSwitch"]
            active = [row["id"] for row in after if row["active"]]
            # The background scan may not have observed an external switch
            # yet. Independently seeing it must still hold the current plan.
            overridden = runtime["overridden"] or len(active) == 1 and active[0] != runtime["target"]
            if not overridden and app_settings.validate_autoswitch(draft) != saved:
                return {"status": "blocked", "reason": "active_round_conflicts_with_draft"}
            context = Round("current_rule", runtime["restore"], saved["CooldownSeconds"], overridden)
        conditions = {rule.id: RuleCondition("running", supply)} if supply else None
        result = preview_rules([replace(rule, enabled=True)], after, observed, running_round=context,
                               conditions=conditions, condition_snapshot=supply_after)
        return {**result, "simulated_enable": not rule.enabled, "paused": runtime["paused"]}

    def list_auto_rule_drafts(self):
        from core.rules.rule_book import DraftRuleStore, draft_book_view
        from core.common.paths import data_directory

        known_before = self._unknown_state is False
        raw, book = DraftRuleStore(data_directory() / "auto-rule-drafts.json").read()
        view = draft_book_view(raw, book)
        if known_before and self._unknown_state is False:
            # Older bridges may expose the sequence method but accept only
            # two arguments. Only this positive capability permits the UI to
            # submit hypotheses and expect the conditional calculation.
            view["condition_preview_available"] = True
        return view

    @staticmethod
    def _rule_backup_source():
        from core.common.paths import data_directory
        return data_directory() / "auto-rule-drafts.json"

    def _rule_backup_visibility_epoch(self):
        with self._desktop_visibility_lock:
            if self._desktop_visible and not self._closing and webview.windows:
                return self._desktop_visibility_epoch
            return None

    @contextmanager
    def _rule_backup_visibility_guard(self, epoch):
        with self._desktop_visibility_lock:
            yield bool(self._desktop_visible and not self._closing and webview.windows
                       and self._desktop_visibility_epoch == epoch)

    @contextmanager
    def _rule_backup_source_guard(self):
        acquired = self._lock.acquire(blocking=False)
        try:
            yield acquired and not self._closing
        finally:
            if acquired:
                self._lock.release()

    def preview_rule_draft_backup(self, scope):
        return self._rule_backup.review(scope)

    def export_rule_draft_backup(self, review_id):
        return self._rule_backup.export(
            review_id, native_confirm=self._native_rule_session_confirmation,
            native_pick=lambda: webview.windows[0].create_file_dialog(
                webview.FileDialog.SAVE, file_types=("独立规则草稿备份 (*.json)",),
                save_filename="PowerPlanManager.rule-drafts.json"))

    def preview_rule_draft_backup_import(self):
        """Check a local backup without loading it into the editor or saving."""
        return self._rule_backup.preview_import(
            native_pick=lambda: webview.windows[0].create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False, file_types=("独立规则草稿备份 (*.json)",)),
            read_inventory=power_plans.list_plans, inventory_allowed=lambda: self._unknown_state is False)

    def load_rule_draft_from_backup(self, review_id, order):
        """Read one confirmed compatible candidate for in-memory editing only."""
        return self._rule_backup.load_import(review_id, order, read_inventory=power_plans.list_plans,
                                            inventory_allowed=lambda: self._unknown_state is False)

    def load_mapped_rule_draft_from_backup(self, review_id, order, choices):
        """Load an explicitly mapped stopped copy; never edit any power plan."""
        if type(choices) is not dict:
            from desktop.rules.rule_draft_backup_import import blocked
            return blocked("mapping_unverified")
        return self._rule_backup.load_import(review_id, order, choices=choices, read_inventory=power_plans.list_plans,
                                            inventory_allowed=lambda: self._unknown_state is False)

    def save_loaded_rule_draft_from_backup(self, save_id, name, draft):
        """Explicitly append the isolated editor draft without changing existing rows."""
        return self._rule_backup.save_import(save_id, name, draft, read_inventory=power_plans.list_plans,
                                            inventory_allowed=lambda: self._unknown_state is False)

    def save_rule_draft_backup_batch(self, review_id, orders):
        """Confirm and atomically append the selected exact stopped backup rows."""
        return self._rule_backup.save_import_batch(
            review_id, orders, native_confirm=self._native_rule_session_confirmation,
            read_inventory=power_plans.list_plans, inventory_allowed=lambda: self._unknown_state is False)

    def save_conditional_rule_draft_backup(self, review_id, order, choices=None):
        """Native confirmation for one exact stopped rule with conditions."""
        return self._rule_backup.save_import_batch(
            review_id, [order], conditional=True, choices=choices, native_confirm=self._native_rule_session_confirmation,
            read_inventory=power_plans.list_plans, inventory_allowed=lambda: self._unknown_state is False)

    def save_path_rule_draft_backup(self, review_id, order, choices=None):
        """Native confirmation for one stopped literal path rule, with no machine binding."""
        return self._rule_backup.save_import_batch(
            review_id, [order], full_path=True, choices=choices, native_confirm=self._native_rule_session_confirmation,
            read_inventory=power_plans.list_plans, inventory_allowed=lambda: self._unknown_state is False)

    def move_auto_rule_draft(self, rule_id, direction, expected_revision):
        """Persist one adjacent priority change only for the displayed snapshot."""
        from core.rules.rule_book import DraftRuleStore, draft_book_view, move_draft
        from core.common.paths import data_directory

        if (type(expected_revision) is not str or len(expected_revision) != 64
                or any(char not in "0123456789abcdef" for char in expected_revision)):
            raise ValueError("缺少有效的草稿版本，请重新查看已存草稿。")
        with self._exclusive():
            store = DraftRuleStore(data_directory() / "auto-rule-drafts.json")
            raw, book = store.read()
            if draft_book_view(raw, book)["revision"] != expected_revision:
                raise ValueError("草稿列表已变化，请重新查看后再调整顺序。")
            updated = move_draft(book, rule_id, direction)
            raw, stored = store.save(updated, expected=raw)
            return draft_book_view(raw, stored)

    def delete_auto_rule_draft_locally(self, rule_id, expected_revision):
        """Remove one explicitly confirmed stopped draft, not a live or staged rule."""
        from hashlib import sha256

        from core.rules.rule_book import DraftRuleStore, RuleBook
        from core.common.validation import resolve_guid

        with self._exclusive():
            epoch = self._rule_backup_visibility_epoch()
            if epoch is None or self._unknown_state is not False:
                return {"status": "blocked"}
            if (type(expected_revision) is not str or len(expected_revision) != 64
                    or any(char not in "0123456789abcdef" for char in expected_revision)):
                return {"status": "changed"}
            try:
                rule_id = resolve_guid(rule_id)
                store = DraftRuleStore(self._rule_backup_source())
                raw, book = store.read()
            except (OSError, ValueError):
                return {"status": "changed"}
            row = next((rule for rule in book.rules if rule.id == rule_id), None)
            if (raw is None or sha256(raw).hexdigest() != expected_revision
                    or row is None or any(rule.enabled for rule in book.rules)):
                return {"status": "changed"}
            if self._rule_backup_visibility_epoch() != epoch:
                return {"status": "blocked"}
            try:
                confirm = self._native_rule_session_confirmation(
                    "删除停用的独立规则草稿",
                    f"删除「{row.name}」这份本机草稿？不会更改运行中的规则、待用配置或电源计划。")
            except (OSError, RuntimeError, ValueError):
                return {"status": "blocked"}
            if not confirm:
                return {"status": "cancelled"}

            @contextmanager
            def visible_publication():
                with self._rule_backup_visibility_guard(epoch) as visible:
                    if not visible or self._unknown_state is not False:
                        raise ValueError("本机窗口或操作状态已变化。")
                    yield

            if self._rule_backup_visibility_epoch() != epoch or self._unknown_state is not False:
                return {"status": "blocked"}
            remaining = RuleBook(book.interval_seconds, tuple(rule for rule in book.rules if rule.id != rule_id))
            # Store rechecks the exact original bytes inside the writer lock
            # and again immediately before publishing. Keep remaining ranks.
            try:
                raw, _ = store.save(remaining, expected=raw, publish_guard=visible_publication)
            except ValueError:
                return {"status": "changed"}
            except OSError:
                return {"status": "unconfirmed"}
            return {"status": "deleted", "deleted_id": rule_id, "revision": sha256(raw).hexdigest()}

    def preview_saved_auto_rule_drafts(self, hypothetical):
        """Model a separate new round with all saved drafts hypothetically enabled."""
        from dataclasses import replace
        from core.common.paths import data_directory
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_conditions import saved_conditions
        from core.rules.rule_preview import preview_rules
        from desktop.rules.rule_observations import preview_observer

        if hypothetical is not True:
            raise ValueError("请选择假设启用预演；不会启用已存草稿。")
        scenario = {"hypothetical": True, "read_only": True}
        if self._unknown_state:
            return {**scenario, "status": "blocked", "reason": "write_unconfirmed"}
        _, book = DraftRuleStore(data_directory() / "auto-rule-drafts.json").read()
        if not book.rules:
            return {**scenario, "status": "idle", "reason": "no_saved_drafts"}
        rules = [replace(rule, enabled=True) for rule in book.rules]
        conditions = saved_conditions(rules)
        condition_snapshot = None
        if conditions or any(m.path is not None for rule in rules for m in rule.matches):
            plans, inputs, stable = self._rule_preview_snapshot(lambda: preview_observer.read(rules))
            observed, condition_snapshot = ((inputs.rows, inputs.conditions) if inputs is not None else (None, None))
        else:
            plans, observed, stable = self._rule_preview_snapshot()
        if self._unknown_state or not stable:
            return {**scenario, "status": "blocked", "reason": "snapshot_changed"}
        # Do not merge saved drafts into an already-running legacy round.
        result = preview_rules(rules, plans, observed, conditions=conditions, condition_snapshot=condition_snapshot)
        return {**result, **scenario, "plan_names": {row["id"]: row["name"] for row in plans}}

    def preview_saved_auto_rule_sequence(self, steps, expected_revision, conditions=None):
        """Hypothetical multi-step preview; don't query processes or arm rules."""
        from core.common.paths import data_directory
        from core.rules.rule_activation_review import _inventory
        from core.rules.rule_book import DraftRuleStore, draft_book_view
        from core.rules.rule_scenario import preview_sequence

        if (type(expected_revision) is not str or len(expected_revision) != 64
                or any(char not in "0123456789abcdef" for char in expected_revision)):
            raise ValueError("缺少有效的草稿版本，请重新查看已存草稿。")

        def blocked(reason):
            return {"status": "blocked", "reason": reason, "hypothetical": True,
                    "read_only": True, "steps": []}

        if self._unknown_state:
            return blocked("write_unconfirmed")
        try:
            store = DraftRuleStore(data_directory() / "auto-rule-drafts.json")
            raw, book = store.read()
        except (OSError, RuntimeError, ValueError):
            return blocked("drafts_unverified")
        if not book.rules:
            return blocked("no_saved_drafts")
        if draft_book_view(raw, book)["revision"] != expected_revision:
            return blocked("drafts_changed")
        try:
            before = _inventory(power_plans.list_plans())
            plans = power_plans.list_plans()
            after = _inventory(plans)
        except (OSError, RuntimeError, ValueError):
            return blocked("inventory_unverified")
        if before[1] is None or after[1] is None:
            return blocked("inventory_unverified")
        if before != after:
            return blocked("snapshot_changed")
        try:
            current, _ = store.read()
        except (OSError, RuntimeError, ValueError):
            return blocked("drafts_unverified")
        if self._unknown_state:
            return blocked("write_unconfirmed")
        if raw != current:
            return blocked("drafts_changed")
        labels, active = after
        snapshot = tuple({"id": guid, "name": label, "active": guid == active}
                         for guid, label in labels.items())
        return preview_sequence(book, snapshot, steps, conditions)

    def review_saved_auto_rule_configuration(self, requested):
        """Review one saved priority snapshot locally; never enable or write."""
        from core.common.paths import data_directory
        from core.rules.rule_activation_review import review_activation
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        if requested is not True:
            raise ValueError("请先明确选择审查已存配置。")
        with self._rule_stage_lock:
            self._rule_stage_generation += 1
            generation = self._rule_stage_generation
            self._rule_stage_review = None
        scope = {"read_only": True, "activation_available": False}
        try:
            root = data_directory()
            store = DraftRuleStore(root / "auto-rule-drafts.json")
            revision, book = store.read()
        except (OSError, RuntimeError, ValueError):
            return {**scope, "status": "blocked", "reason": "drafts_unverified"}
        before = self._switcher.status()
        try:
            plans = power_plans.list_plans() if book.rules else []
        except (OSError, RuntimeError, ValueError):
            plans = []
        after = self._switcher.status()
        try:
            current, _ = store.read()
        except (OSError, ValueError):
            return {**scope, "status": "blocked", "reason": "drafts_unverified"}
        if revision != current:
            return {**scope, "status": "blocked", "reason": "drafts_changed"}
        result = review_activation(book, plans)
        changed_round = (before["engaged"], before["round"], before["overridden"]) != (
            after["engaged"], after["round"], after["overridden"]
        )
        review = {**result, **scope, "write_unconfirmed": self._unknown_state,
                  "legacy_round_active": bool(before["engaged"] or after["engaged"]),
                  "legacy_round_changed": changed_round}
        try:
            staged, _ = RuleCandidateStore(root / "staged-auto-rules.json").read()
        except (OSError, ValueError):
            return {**review, "stage_state": "unverified"}
        if staged is not None:
            return {**review, "stage_state": "already_staged"}
        if (result["status"] != "review_ready" or self._unknown_state or self._config_issue
                or changed_round or not self._desktop_visible):
            return {**review, "stage_state": "blocked"}
        with self._rule_stage_lock:
            if generation != self._rule_stage_generation:
                return {**review, "stage_state": "blocked"}
            token = uuid.uuid4().hex
            self._rule_stage_review = token, revision, deepcopy(result), time.monotonic() + 120
        return {**review, "stage_state": "available", "stage_review_id": token}

    def stage_saved_auto_rule_configuration(self, token):
        """Explicitly save one reviewed disabled copy, never changing the live engine."""
        from core.common.paths import data_directory
        from core.rules.rule_activation_review import review_activation
        from core.rules.rule_book import DraftRuleStore, _writer_lock
        from core.rules.rule_candidate_store import RuleCandidateStore

        with self._exclusive():
            self._ensure_config()
            self._require_known_state()
            if not self._desktop_visible:
                raise ValueError("请从可见的本机窗口另存已审查配置。")
            with self._rule_stage_lock:
                receipt = self._rule_stage_review
                if type(token) is not str or receipt is None or token != receipt[0]:
                    raise ValueError("缺少有效的配置审查，请重新审查。")
                self._rule_stage_review = None
            _, expected, reviewed, expires = receipt
            if time.monotonic() > expires:
                raise ValueError("配置审查已过期，请重新审查。")
            root = data_directory()
            drafts = DraftRuleStore(root / "auto-rule-drafts.json")
            candidate = RuleCandidateStore(root / "staged-auto-rules.json")
            with _writer_lock(drafts.path.with_name(f".{drafts.path.name}.lock")):
                current, book = drafts.read()
                if current != expected:
                    raise ValueError("草稿已变化，请重新审查后再另存。")
                try:
                    plans = power_plans.list_plans()
                except (OSError, RuntimeError, ValueError):
                    raise ValueError("无法重新核对计划，未另存。") from None
                if review_activation(book, plans) != reviewed:
                    raise ValueError("计划或配置核对结果已变化，请重新审查。")
                self._require_known_state()
                if time.monotonic() > expires:
                    raise ValueError("配置审查已过期，请重新审查。")
                _, saved = candidate.create(book)
            return {"status": "staged", "armed": False, "activation_available": False,
                    "rule_count": len(saved.rules)}

    def inspect_staged_auto_rule_configuration(self, requested):
        """Read the stored disabled snapshot, independently of live drafts."""
        from core.common.paths import data_directory
        from core.rules.rule_activation_review import review_activation
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        if requested is not True:
            raise ValueError("请明确选择查看待用配置。")
        with self._rule_stage_lock:
            self._rule_archive_generation += 1
            generation = self._rule_archive_generation
            self._rule_archive_review = None
        scope = {"read_only": True, "armed": False, "activation_available": False}
        try:
            root = data_directory()
            candidate = RuleCandidateStore(root / "staged-auto-rules.json")
            revision, staged = candidate.read()
        except (OSError, RuntimeError, ValueError):
            return {**scope, "snapshot_state": "unverified"}
        if staged is None:
            return {**scope, "snapshot_state": "not_staged"}

        try:
            plans = power_plans.list_plans()
        except (OSError, RuntimeError, ValueError):
            plans = []
        try:
            _, drafts = DraftRuleStore(root / "auto-rule-drafts.json").read()
            relation = "same" if drafts == staged else "different"
        except (OSError, ValueError):
            relation = "unverified"
        try:
            current, _ = candidate.read()
        except (OSError, ValueError):
            return {**scope, "snapshot_state": "unverified"}
        if revision != current:
            return {**scope, "snapshot_state": "changed"}
        result = {**review_activation(staged, plans), **scope, "snapshot_state": "saved",
                  "draft_relation": relation}
        with self._rule_stage_lock:
            if generation != self._rule_archive_generation or self._unknown_state or not self._desktop_visible:
                return result
            receipt = uuid.uuid4().hex
            self._rule_archive_review = receipt, revision, len(staged.rules), time.monotonic() + 120
        return {**result, "archive_review_id": receipt}

    def archive_staged_auto_rule_configuration(self, token):
        """Move the exact inactive snapshot aside only after native consent."""
        from core.common.paths import data_directory
        from core.rules.rule_candidate_store import RuleCandidateStore

        with self._exclusive():
            self._require_known_state()
            if not self._desktop_visible or not webview.windows:
                raise ValueError("请在可见的本机窗口确认归档。")
            candidate = RuleCandidateStore(data_directory() / "staged-auto-rules.json")
            with self._rule_stage_lock:
                receipt = self._rule_archive_review
                if type(token) is not str or receipt is None or token != receipt[0]:
                    raise ValueError("缺少有效的待用快照，请重新查看。")
            _, expected, count, expires = receipt
            if time.monotonic() > expires or candidate.read()[0] != expected:
                raise ValueError("待用配置已变化或查看已过期，请重新查看。")
            if webview.windows[0].create_confirmation_dialog(
                    "将待用配置移入归档",
                    f"将 {count} 条未启用规则移入独立的本机备份。归档不是删除，不会启用新规则、"
                    "改动旧规则或切换电源计划。归档后可重新审查并另存新的待用配置。继续吗？") is not True:
                return {"status": "cancelled", "activation_available": False}
            with self._rule_stage_lock:
                if self._rule_archive_review is not receipt or time.monotonic() > expires:
                    raise ValueError("待用配置已重新查看或确认已过期，请重新查看。")
                self._require_known_state()
                self._rule_archive_review = None
                # A review that saw the old candidate must not issue a stage
                # ticket just after the archive releases the candidate slot.
                self._rule_stage_generation += 1
                self._rule_stage_review = None
                try:
                    name = candidate.archive(expected)
                except OSError as error:
                    raise ValueError("未能确认归档结果；请重新查看待用配置和本机归档。没有自动重试。") from error
            return {"status": "archived", "archive_name": name, "activation_available": False}


    def review_multi_rule_runtime_readiness(self, requested):
        """Check local prerequisites without attaching a controller or arming writes."""
        from core.common.paths import data_directory
        from core.rules.rule_activation_review import review_activation
        from core.rules.rule_candidate_store import RuleCandidateStore
        from core.rules.rule_write_journal import FILENAME as JOURNAL_FILENAME, RuleWriteJournal

        if requested is not True:
            raise ValueError("请明确选择检查多规则运行条件。")

        lease_status = "not_held"
        lease = self._session_writer_lease
        if lease is not None:
            lease_status = "unverified"
            try:
                with lease.operation() as owned:
                    if owned is True:
                        lease_status = "desktop_held"
            except (OSError, RuntimeError, ValueError):
                pass

        candidate_status, candidate_count = "unverified", 0
        journal_status = "invalid_provenance"
        try:
            root = data_directory()
        except (OSError, RuntimeError, ValueError):
            root = None
        if self._rule_startup_blocker is not None:
            journal_status = self._rule_startup_blocker
        if root is not None:
            # This app has no independently proven durable startup provenance.
            # In particular the absence of a journal does not prove clean history.
            if self._rule_startup_blocker is None:
                journal_status = RuleWriteJournal(root / JOURNAL_FILENAME).startup(known_active=None).status
            store = RuleCandidateStore(root / "staged-auto-rules.json")
            try:
                observed, candidate = store.read()
                if candidate is None:
                    candidate_status = "absent"
                else:
                    try:
                        plans = power_plans.list_plans()
                    except (OSError, RuntimeError, ValueError):
                        plans = []
                    current, _ = store.read()
                    if current != observed:
                        candidate_status = "changed"
                    else:
                        reviewed = review_activation(candidate, plans)
                        candidate_count = len(reviewed["rules"])
                        candidate_status = ("verified_snapshot" if reviewed["status"] == "review_ready"
                                            else reviewed["reason"] or "unverified")
            except (OSError, RuntimeError, ValueError):
                pass

        live = self._switcher.status()
        if live["engaged"]:
            legacy_status = "round_active"
        elif live["paused"]:
            legacy_status = "paused"
        elif live["enabled"]:
            legacy_status = "configured_enabled"
        else:
            legacy_status = "disabled"

        # Live launches of this build cooperate. The lifetime lease is still
        # not a fence against older builds, other sessions or external tools.
        blockers = ["runtime_not_connected", "journal_not_connected"]
        if lease_status != "desktop_held":
            blockers.append("session_lease_unverified")
        if journal_status == "invalid_provenance":
            blockers.append("journal_provenance_unverified")
        if self._rule_startup_blocker is not None:
            blockers.append("startup_recovery_required")
        if candidate_status != "verified_snapshot":
            blockers.append("candidate_not_verified")
        if legacy_status == "round_active":
            blockers.append("legacy_round_active")
        if self._unknown_state:
            blockers.append("power_write_unconfirmed")
        if self._config_issue:
            blockers.append("legacy_settings_unverified")
        return {
            "status": "blocked", "read_only": True, "armed": False, "activation_available": False,
            "session_lease": lease_status, "journal": journal_status, "candidate": candidate_status,
            "candidate_count": candidate_count, "legacy": legacy_status, "blockers": blockers,
        }

    def _local_rule_requires_stop(self):
        return self._local_rule_session is not None and self._local_rule_session.requires_stop

    def _require_legacy_rule_control(self):
        if self._local_rule_requires_stop():
            raise RuntimeError(LOCAL_RULE_STOP_MESSAGE)

    def _native_rule_session_confirmation(self, title, text):
        if not self._desktop_visible or self._closing or not webview.windows:
            return False
        return webview.windows[0].create_confirmation_dialog(title, text) is True

    @staticmethod
    def _local_rule_unavailable():
        return {"status": "blocked", "reason": "runtime_not_admitted", "phase": "unavailable",
                "activation_available": False, "keep_current_available": False}

    @contextmanager
    def _owned_rule_guard(self, *, scheduling=False):
        acquired = self._lock.acquire(blocking=False)
        try:
            if (not acquired or not self._ready or self._closing or self._config_issue
                    or (not scheduling and self._scheduling_policy_blocks_handoff())
                    or (scheduling and self._local_rule_requires_stop())
                    or self._unknown_state is not False or self._pending_recovery is not None
                    or not elevation.helper_drain_confirmed()):
                yield False
                return
            prior = self._rule_startup_blocker
            owned = rule_startup_guard.OWNED_REVIEW
            if prior not in (None, owned):
                yield False
                return
            current = rule_startup_guard.read_startup_status()
            if prior == owned and current == rule_startup_guard.CLEAR:
                self._rule_startup_blocker = rule_startup_guard.OWNER_UNVERIFIED
                yield False
                return
            if current != rule_startup_guard.CLEAR:
                self._rule_startup_blocker = current
            yield current in (rule_startup_guard.CLEAR, owned)
        finally:
            if acquired:
                self._lock.release()

    def _connect_owned_rule_setup(self):
        from desktop.rules.rule_owned_runtime import DesktopOwnedRuleSetup
        if self._owned_rule_setup is not None or self._local_rule_session is not None:
            raise RuntimeError("本机多规则会话已经连接。")
        self._owned_rule_setup = DesktopOwnedRuleSetup(
            lease=self._session_writer_lease, app_guard=self._owned_rule_guard, legacy=self._switcher,
            visibility=self._rule_backup_visibility_epoch, confirm=self._native_rule_session_confirmation,
            mark_unknown=lambda target: self._mark_unknown({"kind": "multi_rule", "plan": target}),
        )

    def local_rule_session_status(self):
        session = self._local_rule_session
        if session is not None:
            return session.status()
        result = self._local_rule_unavailable()
        if self._owned_rule_setup is not None and self._ready and self._rule_backup_visibility_epoch() is not None:
            result.update(reason="explicit_owner_preparation_required", preparation_available=True)
        return result

    def prepare_local_rule_session(self):
        """Visible native Windows consent only; no JS confirmation or plan change."""
        result = self._local_rule_unavailable()
        if self._owned_rule_setup is None:
            return result
        if not self._owned_rule_setup_lock.acquire(blocking=False):
            return {**result, "status": "busy", "reason": "local_rule_session_busy"}
        try:
            if self._local_rule_session is not None:
                return self._local_rule_session.status()
            status, session = self._owned_rule_setup.prepare()
            if status != "prepared" or session is None:
                return {**result, "status": status, "reason": "owner_preparation_" + status}
            # Cannot publish a local session after shutdown reserved the
            # close; no native plan action has happened in preparation.
            with self._lock:
                if self._closing:
                    return result
                self._local_rule_session = session
            return session.status()
        finally:
            self._owned_rule_setup_lock.release()

    def review_local_rule_session(self, action):
        session = self._local_rule_session
        return session.review(action) if session is not None else self._local_rule_unavailable()

    def confirm_local_rule_session(self, review_id):
        session = self._local_rule_session
        return session.confirm(review_id) if session is not None else self._local_rule_unavailable()

    def cancel_local_rule_session(self, review_id):
        session = self._local_rule_session
        return session.cancel(review_id) if session is not None else self._local_rule_unavailable()

    def review_rule_recovery_locally(self):
        """Inspect local history and a fresh inventory without changing either."""
        from core.rules.rule_write_journal import PlanObservation
        from desktop.rules.rule_recovery_view import review_rule_recovery

        with self._exclusive():
            try:
                # Do not use plan_overview: a ready refresh can change
                # scheduling or reconcile another application operation.
                observation = PlanObservation.from_plans(power_plans.list_plans(), 0)
            except (OSError, RuntimeError, ValueError):
                observation = None
            return review_rule_recovery(observation)

    def save_auto_rule_draft(self, name, draft):
        """Append a disabled filename draft; never update live AutoSwitch."""
        candidate = app_settings.validate_autoswitch(draft)
        return self.save_auto_rule_draft_with_condition(name, candidate,
                                                        {"app_match": "running", "power": candidate.get("Supply", "any")})

    def save_auto_rule_draft_with_condition(self, name, draft, condition):
        """Append one filename draft with explicitly chosen conjunctive conditions."""
        from core.rules.rule_conditions import parse_condition

        checked = parse_condition(condition)
        candidate = app_settings.validate_autoswitch(draft)
        if "Supply" in candidate and candidate["Supply"] != condition["power"]:
            raise ValueError("旧单规则供电字段与独立草稿条件冲突，未另存。")
        matches = [{"kind": "name", "value": item} for item in candidate["Processes"]]
        return self._append_auto_rule_draft(name, candidate, matches, condition=checked)

    def save_auto_rule_path_draft(self, name, draft):
        """Save exact path text as an inactive local draft, without opening any EXE."""
        epoch = self._rule_backup_visibility_epoch()
        if epoch is None:
            raise ValueError("请在可见的本机窗口另存草稿。")
        candidate, paths, names, condition = self._local_rule_match_fields(draft, require_path=True)
        matches = [{"kind": "path", "value": item.path} for item in paths]
        matches.extend({"kind": "name", "value": item.name} for item in names)

        @contextmanager
        def visible_publication():
            with self._rule_backup_visibility_guard(epoch) as visible:
                if not visible:
                    raise ValueError("窗口状态已变化，未另存草稿。")
                yield

        saved = self._append_auto_rule_draft(name, candidate, matches, condition=condition,
                                           publish_guard=visible_publication)
        return {**saved, "status": "saved", "activation_available": False}

    @staticmethod
    def _local_rule_match_fields(draft, *, require_path):
        from core.rules.rule_conditions import parse_condition
        from core.rules.rule_preview import Match

        settings = {"TargetPlan", "Restore", "RestorePlan", "CooldownSeconds", "IntervalSeconds"}
        required = settings | {"Paths", "FileNames"}
        if type(draft) is not dict or set(draft) not in (required, required | {"Condition"}):
            raise ValueError("规则草稿字段无效。")
        paths, names = draft["Paths"], draft["FileNames"]
        if (type(paths) is not list or type(names) is not list or (require_path and not paths)
                or not 1 <= len(paths) + len(names) <= app_settings.MAX_PROCESSES):
            raise ValueError("请填写匹配应用，合计不超过 64 个；完整路径规则须保留完整路径。")
        return (app_settings.validate_autoswitch({key: draft[key] for key in settings}),
                tuple(Match.exact(value) for value in paths), tuple(Match.filename(value) for value in names),
                parse_condition(draft["Condition"]) if "Condition" in draft else None)

    def update_auto_rule_draft_locally(self, rule_id, expected_revision, name, draft):
        """Replace one explicitly selected stopped draft without touching staged or live rules."""
        from dataclasses import replace
        from hashlib import sha256

        from core.rules.rule_book import DraftRuleStore, RuleBook, draft_book_view, parse_book, to_object
        from core.common.validation import resolve_guid

        with self._exclusive():
            epoch = self._rule_backup_visibility_epoch()
            if epoch is None or self._unknown_state is not False:
                return {"status": "blocked"}
            if (type(expected_revision) is not str or len(expected_revision) != 64
                    or any(char not in "0123456789abcdef" for char in expected_revision)):
                return {"status": "changed"}
            try:
                rule_id = resolve_guid(rule_id)
                store = DraftRuleStore(self._rule_backup_source())
                raw, book = store.read()
            except (OSError, ValueError):
                return {"status": "changed"}
            original = next((row for row in book.rules if row.id == rule_id), None)
            if (raw is None or sha256(raw).hexdigest() != expected_revision or original is None
                    or any(row.enabled for row in book.rules)):
                return {"status": "changed"}
            try:
                original_paths = {item.name for item in original.matches if item.path is not None}
                original_names = {item.name for item in original.matches if item.path is None}
                settings, paths, filenames, condition = self._local_rule_match_fields(
                    draft, require_path=bool(original_paths))
                if ({item.name for item in filenames} - original_names) & original_paths:
                    return {"status": "path_downgrade"}
                if (type(name) is not str or settings["IntervalSeconds"] != book.interval_seconds
                        or not settings["TargetPlan"]
                        or (settings["Restore"] == "plan" and not settings["RestorePlan"])):
                    return {"status": "invalid"}
                if any(row.id != rule_id and row.name.casefold() == name.strip().casefold() for row in book.rules):
                    return {"status": "name_conflict"}
                # Preserve existing interleaving when the form keeps both lists
                # unchanged. Match modes are never translated into one another.
                queues = {True: deque(paths), False: deque(filenames)}
                matches = []
                for item in original.matches:
                    queue = queues[item.path is not None]
                    if queue:
                        matches.append(queue.popleft())
                matches.extend(queues[True])
                matches.extend(queues[False])
                # Only unchanged path text can carry forward its prior
                # native binding, never a renderer-supplied identity.
                prior = {item.path: item for item in original.matches if item.path is not None}
                matches = [prior.get(item.path, item) for item in matches]
                edited = replace(original, name=name, matches=tuple(matches), target=settings["TargetPlan"],
                                 restore=settings["Restore"], restore_plan=settings["RestorePlan"],
                                 cooldown=settings["CooldownSeconds"],
                                 condition=condition if "Condition" in draft else original.condition)
                candidate = parse_book(to_object(RuleBook(book.interval_seconds, tuple(
                    edited if row.id == rule_id else row for row in book.rules))))
            except ValueError:
                return {"status": "invalid"}
            if self._rule_backup_visibility_epoch() != epoch or self._unknown_state is not False:
                return {"status": "blocked"}
            if candidate == book:
                return {"status": "unchanged", "updated_id": rule_id, "revision": expected_revision}
            try:
                confirm = self._native_rule_session_confirmation(
                    "保存对停用规则草稿的修改",
                    f"更新「{original.name}」这份已存草稿？其顺序不变，运行中的规则、待用配置和电源计划不会更改。")
            except (OSError, RuntimeError, ValueError):
                return {"status": "blocked"}
            if not confirm:
                return {"status": "cancelled"}

            @contextmanager
            def visible_publication():
                with self._rule_backup_visibility_guard(epoch) as visible:
                    if not visible or self._unknown_state is not False:
                        raise ValueError("本机窗口或操作状态已变化。")
                    yield

            if self._rule_backup_visibility_epoch() != epoch or self._unknown_state is not False:
                return {"status": "blocked"}
            try:
                raw, stored = store.save(candidate, expected=raw, publish_guard=visible_publication)
            except ValueError:
                return {"status": "changed"}
            except OSError:
                return {"status": "unconfirmed"}
            view = draft_book_view(raw, stored)
            return {"status": "updated", "updated_id": rule_id, "revision": view["revision"],
                    "draft": next(row for row in view["rules"] if row["id"] == rule_id)}

    def bind_auto_rule_path_locally(self, rule_id, expected_revision, index):
        """Native file choice + explicit local confirmation; only edit a stopped draft."""
        from dataclasses import replace
        from hashlib import sha256

        from core.common.validation import resolve_guid
        from core.rules.rule_book import DraftRuleStore, RuleBook, draft_book_view
        from core.rules.rule_preview import Match
        from desktop.rules.rule_path_binding import hold_picked_executable, _FAILURE

        with self._exclusive():
            epoch = self._rule_backup_visibility_epoch()
            if epoch is None or self._unknown_state is not False:
                return {"status": "blocked"}
            try:
                rule_id = resolve_guid(rule_id)
                store = DraftRuleStore(self._rule_backup_source())
                raw, book = store.read()
                row = next((rule for rule in book.rules if rule.id == rule_id), None)
                if (raw is None or sha256(raw).hexdigest() != expected_revision or row is None
                        or any(rule.enabled for rule in book.rules)
                        or type(index) is not int or not 0 <= index < len(row.matches)
                        or row.matches[index].path is None):
                    return {"status": "changed"}
                original = row.matches[index]
                paths = webview.windows[0].create_file_dialog(
                    webview.FileDialog.OPEN, allow_multiple=False, file_types=("应用程序 (*.exe)",))
                if not paths:
                    return {"status": "cancelled"}
                if (type(paths) not in (tuple, list) or len(paths) != 1
                        or Match.exact(paths[0]).path != original.path):
                    return {"status": "different_path"}
                if self._rule_backup_visibility_epoch() != epoch:
                    return {"status": "blocked"}
                # Never hold an exclusive file handle across a user dialog.
                with hold_picked_executable(paths[0]) as (image, live):
                    if not live():
                        return {"status": "blocked"}
                    binding = Match.bound(original.path, image.path, image.fingerprint)
                deadline = time.monotonic() + 90
                if self._rule_backup_visibility_epoch() != epoch or not self._native_rule_session_confirmation(
                        "绑定停用规则的本机程序",
                        f"仅绑定当前选定的本机程序：\n{binding.binding[0]}\n文件变化后须重新核对绑定。"
                        "\n不会启用规则、修改进程或切换电源计划。继续吗？"):
                    return {"status": "cancelled"}
                if (self._rule_backup_visibility_epoch() != epoch or time.monotonic() >= deadline
                        or self._unknown_state is not False):
                    return {"status": "blocked"}
                with hold_picked_executable(binding.binding[0]) as (fresh, live):
                    if fresh.fingerprint != binding.binding[1] or fresh.path != binding.binding[0]:
                        return {"status": "changed"}
                    revised = replace(row, matches=tuple(binding if i == index else match
                                                         for i, match in enumerate(row.matches)))
                    updated = RuleBook(book.interval_seconds, tuple(revised if rule.id == rule_id else rule
                                                                    for rule in book.rules))

                    @contextmanager
                    def publication():
                        with self._rule_backup_visibility_guard(epoch) as visible:
                            if (not visible or self._unknown_state is not False or not live()
                                    or time.monotonic() >= deadline):
                                raise ValueError("本机程序或授权已变化。")
                            yield

                    if not live():
                        return {"status": "changed"}
                    value, saved = store.save(updated, expected=raw, publish_guard=publication)
                return {"status": "bound", "book": draft_book_view(value, saved)}
            except OSError:
                return {"status": "unconfirmed"}
            except _FAILURE:
                return {"status": "blocked"}

    def _append_auto_rule_draft(self, name, candidate, matches, *, condition=None, publish_guard=nullcontext):
        from core.rules.rule_book import DraftRuleStore, MAX_RULES, draft_book_view, parse_book, to_object

        if type(name) is not str:
            raise ValueError("请填写规则草稿名称。")
        if not matches or not candidate["TargetPlan"]:
            raise ValueError("另存前请填写应用及目标计划。")
        if candidate["Restore"] == "plan" and not candidate["RestorePlan"]:
            raise ValueError("另存前请选择恢复计划。")
        with self._exclusive():
            store = DraftRuleStore(self._rule_backup_source())
            seen, book = store.read()
            saved = to_object(book)
            if any(row["name"].casefold() == name.strip().casefold() for row in saved["rules"]):
                raise ValueError("已有同名的规则草稿，请使用另一个名称。")
            if len(saved["rules"]) >= MAX_RULES:
                raise ValueError("规则草稿数量已达上限。")
            order = max((row["order"] for row in saved["rules"]), default=0) + 1
            if order > MAX_RULES:
                # Compact sparse ranks without changing their relative priority.
                for rank, item in enumerate(saved["rules"], 1):
                    item["order"] = rank
                order = len(saved["rules"]) + 1
            if not saved["rules"]:
                saved["interval_seconds"] = candidate["IntervalSeconds"]
            elif saved["interval_seconds"] != candidate["IntervalSeconds"]:
                raise ValueError(f"独立草稿共用 {saved['interval_seconds']} 秒扫描间隔，请在另存前核对。")
            saved["rules"].append({
                "id": str(uuid.uuid4()), "order": order, "name": name, "enabled": False, "matches": matches,
                "target": candidate["TargetPlan"], "restore": candidate["Restore"],
                "restore_plan": candidate["RestorePlan"], "cooldown": candidate["CooldownSeconds"],
                **({"condition": {"app_match": condition.app_match, "power": condition.power}}
                   if condition is not None else {}),
            })
            raw, stored = store.save(parse_book(saved), expected=seen, publish_guard=publish_guard)
            return draft_book_view(raw, stored)

    def behavior(self):
        result = {"settings": self._settings, "status": self._switcher.status()}
        try:
            result["apps"] = processes.desktop_apps()
        except (OSError, ValueError, RuntimeError):
            result.update(apps=[], appsError="无法读取运行中的应用。可手动填写进程文件名。")
        return result

    def check_processes(self, names):
        selected = app_settings.validate_autoswitch({"Processes": names})["Processes"]
        if not selected:
            raise ValueError("请先添加要检查的应用。")
        running = {name.lower() for name in processes.process_names()}
        return [name for name in selected if name in running]

    def home_status(self):
        # No process enumeration, powercfg, round transitions or auto-resume.
        # Read once for this refresh; unavailable supply data is not a write or rule failure.
        power_status = system_power.read()
        status = self._switcher.status()
        history = list(self._history.copy())
        conflict = possible_plan_conflict(history, now_ms=int(datetime.now(timezone.utc).timestamp() * 1000))
        blocker = self._rule_startup_blocker
        helper_uncertain = not elevation.helper_drain_confirmed()
        issue = (rule_startup_guard.BLOCKED_MESSAGE if blocker else
                 HELPER_DRAIN_MESSAGE if helper_uncertain else self._config_issue)
        unknown = self._unknown_state or blocker is not None or helper_uncertain
        return {"settings": self._settings, "status": status, "issue": issue,
                "summary": ("授权进程退出未确认" if helper_uncertain and not blocker else self._summary(status)),
                "unknown": unknown,
                "explanation": explain(status, unknown=unknown, config_issue=issue),
                "previous": self._previous, "copies": self._copies,
                "planConflict": conflict, "history": list(reversed(history)), "powerStatus": power_status}

    def preview_switch_timeline(self):
        return self._timeline_report.preview(lambda: list(self._history.copy()), version=VERSION)

    def save_switch_timeline(self, preview_id):
        from desktop.rules.app_files import select_local_diagnostic_path

        return self._timeline_report.save(preview_id, select_local_diagnostic_path)

    def clear_history(self):
        with self._exclusive():
            self._timeline_report.clear(self._history.clear)

    def _summary(self, status):
        rule = self._settings["AutoSwitch"]
        if self._rule_startup_blocker is not None:
            return "启动写入保护 · 待核对多规则日志"
        if self._unknown_state:
            return "结果未确认，请刷新并核对"
        if status["paused"]:
            return "已暂停 · " + status["reason"]
        if not status["enabled"]:
            return "自动切换已关闭"
        if status.get("issue"):
            return status["issue"]
        if status["overridden"]:
            return ("已恢复，跳过本轮" if status["skipped"] else "本轮让位，保留当前计划")
        if status["cooling"]:
            cause = "供电条件不满足" if status.get("cooldownCause") == "supply" else "应用已退出"
            return f"{cause}，等待 {rule['CooldownSeconds']} 秒后再次核对"
        if status["engaged"]:
            prefix = status["process"] + (f" 等 {status['count']} 个应用" if status["count"] > 1 else "")
            return prefix + (" · 已自动切换" if status["switched"] else " · 已在目标计划")
        if status.get("supplyState") == "not_met":
            return "应用已运行，等待满足供电条件"
        names = rule["Processes"]
        return ("正在等待 " + names[0] + (f" 等 {len(names)} 个应用" if len(names) > 1 else "")
                if names else "正在等待应用")

    def _finish_decision(self, decision, round_id, *, skip, saving=False):
        status = self._switcher.status()
        if not status["engaged"]:
            return
        if not status["overridden"]:
            if decision not in ("restore", "keep") or round_id != status["round"]:
                raise ValueError("本轮尚未结束，请重新确认恢复或保留当前计划。")
            if decision == "restore":
                self._require_known_state()
        if saving and (decision != "restore" or status["overridden"]):
            # Keeping the plan needs no power operation. Do not change the old
            # round until its replacement has been persisted successfully.
            return
        self._switcher.finish_now(decision == "restore", skip=skip)

    def switch_control(self, action, decision=None, round_id=None):
        with self._exclusive():
            self._require_legacy_rule_control()
            status = self._switcher.status()
            if not status["enabled"]:
                raise ValueError("自动切换已关闭，请先配置规则。")
            if action == "pause":
                self._finish_decision(decision, round_id, skip=True)
                self._switcher.pause()
                return "本次运行已暂停监测。可在首页继续，或在设置中关闭规则。"
            self._require_known_state()
            if action == "resume":
                self._validate_targets(self._settings["AutoSwitch"])
                self._switcher.resume()
                return "已恢复自动切换，下一次检查将按规则处理。"
            if action == "restore" and status["round"] == round_id and not status["overridden"]:
                return self._switcher.finish_now(True, skip=True)["message"]
            raise ValueError("本轮状态已变化。请先刷新并核对。")

    @staticmethod
    def _validate_targets(auto):
        existing = {p["id"] for p in power_plans.list_plans()}
        if auto["TargetPlan"] not in existing or (
                auto["Restore"] == "plan" and auto["RestorePlan"] not in existing):
            raise ValueError("所选计划已不存在，请刷新后重新选择。")

    def save_behavior(self, settings, decision=None, round_id=None):
        with self._exclusive():
            self._require_legacy_rule_control()
            self._ensure_config()
            if not isinstance(settings, dict) or "AutoSwitch" not in settings:
                raise ValueError("缺少自动切换设置。")
            # New rule forms submit AutoSwitch alone. Older clients may
            # intentionally include CloseAction in their combined form.
            config = app_settings.validate_settings({
                **self._settings, "AutoSwitch": settings["AutoSwitch"],
                "CloseAction": settings.get("CloseAction", self._settings["CloseAction"])})
            auto = config["AutoSwitch"]
            if auto["Enabled"]:
                self._require_known_state()
                self._validate_targets(auto)
            changed = auto != self._settings["AutoSwitch"]
            if changed:
                self._finish_decision(decision, round_id, skip=True, saving=True)
            try:
                self._settings = app_settings.save_settings(config)
            except OSError as error:
                if changed and decision == "restore" and self._switcher.status()["skipped"]:
                    raise RuntimeError("已按规则恢复，保存失败。仍保留旧规则，本轮不再切换。") from error
                raise
            if changed:
                if self._switcher.status()["engaged"]:
                    self._switcher.release(reason="replaced")
                self._configure()
            return self._settings

    def scan_hardware_inventory(self, category=None):
        """Local read-only scan; one bounded job at a time, no elevation."""
        if self._closing:
            return {"schema_version": 1, "status": "unavailable", "scan_id": None,
                    "categories": [], "reason": "closing"}
        return self._hardware_inventory.scan(category)

    def begin_inventory_readings(self):
        """A visible hardware view leases full samples from the one desktop worker."""
        with self._monitor_lock, self._desktop_visibility_lock:
            if self._closing or not self._desktop_visible or self._monitor_native_blocked():
                return None
            self._inventory_issued_session += 1
            self._inventory_active_session = self._inventory_issued_session
            return self._inventory_active_session

    def end_inventory_readings(self, session):
        with self._monitor_lock:
            if type(session) is int and self._inventory_active_session == session:
                self._inventory_active_session = None

    def _inventory_view_current(self, session):
        return (not self._closing and self._desktop_visible and not self._monitor_native_blocked()
                and type(session) is int and self._inventory_active_session == session and session >= self._inventory_min_session)

    def hardware_inventory_readings(self, session=None):
        """Read shared desktop cache; never start another optional sensor provider."""
        with self._monitor_lock:
            if session is not None and not self._inventory_view_current(session):
                return None
            reading = self._current_monitor_reading()
            history = list(self._cpu_history)
        snapshot = project_sample(reading, time.time_ns() // 1_000_000)
        at = snapshot["observed_at_ms"]
        fresh = snapshot["status"] == "available"
        from core.monitoring.physical_memory import read_memory
        memory = read_memory()
        if session is not None:
            with self._monitor_lock:
                if not self._inventory_view_current(session):
                    return None
        return {"sensorSnapshot": snapshot, "expiresAt": at + MAX_SAMPLE_AGE_MS if at is not None else None,
                "cpuHistoryBasis": reading.get("cpuHistoryBasis") if fresh else None,
                "cpuHistory": history if fresh else [],
                # This is a separately observed local-only memory reading,
                # not an extra hardware sampler or a shared Agent metric.
                "memoryReading": memory}

    def hardware_inventory_summary_preview(self):
        """Preview the default redacted summary without copying or saving."""
        return self._hardware_inventory.summary_preview()

    def _hardware_image_gate(self):
        epoch = self._hardware_image_epoch
        def allowed():
            try:
                return (self._hardware_image_epoch is epoch and self._process_preview_visible()
                        and elevation.is_process_elevated() is False)
            except (AttributeError, OSError, RuntimeError, ValueError):
                return False
        return epoch, allowed

    def preview_hardware_inventory_image(self):
        """Render only the authoritative sanitized local facts and cached projections."""
        epoch, allowed = self._hardware_image_gate()
        return self._hardware_image.preview(self._hardware_inventory.summary_preview,
            self.hardware_inventory_readings, scope=epoch, allowed=allowed)

    def cancel_hardware_inventory_image(self, preview_id):
        if type(preview_id) is str:
            self._hardware_image.clear(preview_id)

    def save_hardware_inventory_image(self, preview_id):
        epoch, allowed = self._hardware_image_gate()
        visibility = self._visible_desktop_epoch()
        return self._hardware_image.save(preview_id, scope=epoch, allowed=allowed,
            native_publication=lambda: self._personal_preset_publication(visibility))

    def _start_realtime_monitor(self):
        # WebView timers may be suspended while the desktop is in the tray.
        with self._monitor_lock:
            if self._closing or self._monitor_worker is not None:
                return
            self._monitor_worker = threading.Thread(
                target=self._monitor_loop, name="RealtimeMonitor", daemon=True)
            self._monitor_worker.start()

    def _invalidate_monitor_sessions_locked(self):
        # Session allocation and the native hide boundary share visibility lock.
        # The monitor lock is never acquired by this callback.
        self._monitor_min_session = self._monitor_issued_session + 1
        self._inventory_min_session = self._inventory_issued_session + 1

    def _monitor_native_invalidate(self):
        # Lock/suspend may be followed by unlock/resume before the queued UI
        # visibility callback. Revoke renderer sessions at the native event.
        with self._desktop_visibility_lock:
            self._invalidate_monitor_sessions_locked()

    def _monitor_native_blocked(self):
        tray = getattr(self, "_tray", None)
        return (tray is not None and (tray.locked is True or tray.suspended is True or tray.exiting is True))

    def _monitor_scope(self):
        tray = getattr(self, "_tray", None)
        return (self._desktop_visibility_epoch, self._monitor_view_key,
                self._inventory_active_session, getattr(tray, "_card_visible", False),
                getattr(tray, "_monitor_visibility_revision", None))

    @staticmethod
    def _cpu_only_reading(result):
        if result is None:
            return None
        return {**{key: result[key] for key in ("cpu", "cpuHistoryBasis", "sampledAt", "sampleMs", "cold")
                   if key in result}, "gpu": []}

    def _current_monitor_reading(self):
        if (self._monitor_reading_scope != self._monitor_scope() or
                not self._full_monitor_requested()):
            return self._cpu_only_reading(self._monitor_reading)
        return self._monitor_reading

    def _full_monitor_requested(self):
        # Native event flags veto every lease immediately, even before a queued
        # main-window visibility callback has been dispatched.
        if self._closing or self._monitor_native_blocked():
            return False
        if self._monitor_view_key is not None and self._monitor_view_current(*self._monitor_view_key):
            return True
        if self._inventory_view_current(self._inventory_active_session):
            return True
        tray = getattr(self, "_tray", None)
        return (tray is not None and getattr(tray, "_card_visible", False) is True
                and tray.locked is False and tray.suspended is False and tray.exiting is False)

    def _monitor_loop(self):
        delay = 0
        while not self._monitor_stop.wait(delay):
            with self._monitor_lock:
                if self._closing:
                    return
                # Visible requests share the same native counter baseline. Give
                # their 2 s timer a little slack before taking over a missed poll.
                interval = 2.5 if self._monitor_view_key is not None else 2.0
                if self._monitor_last is not None:
                    delay = interval - (time.monotonic() - self._monitor_last)
                    if delay > 0:
                        continue
                try:
                    if self._monitor is None:
                        self._monitor = hardware.Monitor(desktop_cpu_history=True)
                    scope = self._monitor_scope()
                    full = self._full_monitor_requested()
                    result = (self._monitor.sample() if full else self._monitor.sample_cpu_history_only())
                    # Optional results started before native invalidation must
                    # not appear current after hide/lock/dismiss and reopen.
                    if not full or scope != self._monitor_scope() or not self._full_monitor_requested():
                        result, scope = self._cpu_only_reading(result), None
                    self._record_cpu(result, project_sample(result, time.time_ns() // 1_000_000), scope)
                except Exception:
                    # Never bridge a failed sensor read with an invented line.
                    self._monitor_reading = None
                    self._cpu_history.clear()
                self._monitor_last = time.monotonic()
                delay = 2.0

    def _record_cpu(self, result, current, scope=None):
        self._monitor_reading = result
        self._monitor_reading_scope = scope
        at = current["observed_at_ms"]
        if at is None or current["status"] != "available":
            self._cpu_history.clear()
            return
        if self._cpu_history and not 0 < at - self._cpu_history[-1]["at"] < MAX_SAMPLE_AGE_MS:
            self._cpu_history.clear()
        while self._cpu_history and at - self._cpu_history[0]["at"] >= 120_000:
            self._cpu_history.popleft()
        rows = [row for row in current["metrics"]
                if row["target"] == "cpu.total" and row["metric"] == "utilization"]
        self._cpu_history.append({"at": at, "basis": result.get("cpuHistoryBasis"), "metrics": rows})

    def _pause_monitor_view(self):
        self._monitor_view_key = None
        if self._monitor_worker is None:
            self._close_monitor()
        else:
            self._drop_monitor_comparison()

    def begin_hardware(self):
        """Give a new renderer its own sequence without revoking the old one yet."""
        with self._monitor_lock, self._desktop_visibility_lock:
            if self._closing or not self._desktop_visible or self._monitor_native_blocked():
                return None
            self._monitor_issued_session += 1
            return self._monitor_issued_session

    def _monitor_request(self, generation, session):
        # Called only while holding the independent monitor lifecycle lock.
        if any(type(value) is not int or value < 0 for value in (generation, session)):
            raise ValueError("采样代次无效。")
        if (self._closing or not self._desktop_visible or self._monitor_native_blocked()
                or session < self._monitor_min_session
                or session < self._monitor_session
                or session > self._monitor_issued_session):
            return False
        if session > self._monitor_session:
            self._monitor_session = session
            self._monitor_generation = -1
            self._monitor_paused = False
        return generation >= self._monitor_generation

    def _monitor_view_current(self, generation, session):
        return (type(generation) is int and type(session) is int
                and not self._closing and self._desktop_visible and not self._monitor_native_blocked()
                and self._monitor is not None and session >= self._monitor_min_session and not self._monitor_paused
                and self._monitor_view_key == (generation, session))

    def _advance_monitor_comparison_scope(self, revision, focused):
        # A late sample/command from before blur cannot revive its comparison.
        # Only the newer focus scope can start a new, unarmed comparison.
        if revision > self._monitor_comparison_revision:
            self._monitor_comparison_revision = revision
            self._drop_monitor_comparison()
            if focused:
                self._monitor_epoch = self._monitor_comparison.enter()

    def suspend_monitor_comparison(self, generation, session, revision):
        with self._monitor_lock:
            if (self._monitor_view_current(generation, session)
                    and type(revision) is int and revision >= 0):
                self._advance_monitor_comparison_scope(revision, False)

    def _monitor_command_epoch(self, generation, session, revision):
        """Get a live local comparison epoch without resuming a monitor."""
        if (self._monitor_view_current(generation, session) and type(revision) is int
                and revision == self._monitor_comparison_revision):
            return self._monitor_epoch
        return None

    def begin_monitor_comparison(self, generation, session, metric, duration_ms, confirmed, revision=0):
        """Arm an already-visible monitor after the local UI explicitly confirms."""
        with self._monitor_lock:
            epoch = self._monitor_command_epoch(generation, session, revision)
            if epoch is None or confirmed is not True:
                return None
            return self._monitor_comparison.request_before(
                epoch, metric=metric, duration_ms=duration_ms,
                same_workload_confirmed=confirmed, now_ms=time.time_ns() // 1_000_000)

    def continue_monitor_comparison(self, generation, session, ticket, confirmed, revision=0):
        """Arm the after window after a second explicit local confirmation."""
        with self._monitor_lock:
            epoch = self._monitor_command_epoch(generation, session, revision)
            if epoch is None or confirmed is not True:
                return None
            return self._monitor_comparison.request_after(
                epoch, ticket, same_workload_confirmed=confirmed, now_ms=time.time_ns() // 1_000_000)

    def cancel_monitor_comparison(self, generation, session, ticket, revision=0):
        with self._monitor_lock:
            epoch = self._monitor_command_epoch(generation, session, revision)
            return self._monitor_comparison.cancel(epoch, ticket) if epoch is not None else None

    def hardware_status(self, generation=0, session=0, comparison_revision=0, comparison_focused=True):
        # This lock is independent of power writes. Check again after taking
        # it: an older bridge request may arrive after hide or final shutdown.
        if (type(comparison_revision) is not int or comparison_revision < 0
                or type(comparison_focused) is not bool):
            raise ValueError("对照焦点代次无效。")
        with self._monitor_lock:
            if (not self._monitor_request(generation, session)
                    or (generation == self._monitor_generation and self._monitor_paused)):
                return None
            self._monitor_generation = generation
            self._monitor_paused = False
            if self._monitor is None:
                self._monitor = hardware.Monitor(desktop_cpu_history=True)
            key = (generation, session)
            first = self._monitor_view_key != key
            if first:
                # Opening just after a background read can otherwise produce
                # two identical GetSystemTimes counters and invalidate the line.
                if self._monitor_last is not None:
                    remaining = 0.05 - (time.monotonic() - self._monitor_last)
                    if remaining > 0 and self._monitor_stop.wait(remaining):
                        return None
                self._drop_monitor_comparison()
                self._monitor_view_key = key
                self._monitor_comparison_revision = -1
            self._advance_monitor_comparison_scope(comparison_revision, comparison_focused)
            epoch = self._monitor_command_epoch(generation, session, comparison_revision) if comparison_focused else None
            needs_context = self._monitor_comparison.needs_context(epoch)
            evidence = None
            scope = self._monitor_scope()
            if not self._monitor_view_current(generation, session):
                return None

            if needs_context and not self._unknown_state and not self._lock.locked():
                # A narrow, read-only bracket around this already-requested
                # sampling call, never a separate poll or powercfg invocation.
                before = monitor_active_plan.read()
                if not self._monitor_view_current(generation, session):
                    self._drop_monitor_comparison()
                    return None
                try:
                    result, supply, cpu_times = self._monitor.sample_with_power_evidence()
                except Exception:
                    self._monitor_comparison.observation_failed(epoch)
                    raise
                if self._monitor_view_current(generation, session) and before is not None and not self._unknown_state and not self._lock.locked():
                    after = monitor_active_plan.read()
                    if not self._unknown_state and not self._lock.locked():
                        evidence = NativeSampleContext(
                            epoch, result.get("sampledAt"), before, after, supply, cpu_times)
            else:
                try:
                    result = self._monitor.sample()
                except Exception:
                    if needs_context:
                        self._monitor_comparison.observation_failed(epoch)
                    raise

            now = time.time_ns() // 1_000_000
            valid_view = self._monitor_view_current(generation, session)
            if not valid_view or scope != self._monitor_scope():
                self._drop_monitor_comparison()
                if self._monitor_worker is not None and not self._closing:
                    result = self._cpu_only_reading(result)
                    self._monitor_last = time.monotonic()
                    self._record_cpu(result, project_sample(result, now))
                return None
            current = project_sample(result, now)
            history = {}
            if self._monitor_worker is not None:
                self._monitor_last = time.monotonic()
                self._record_cpu(result, current, scope)
                if first:
                    history["cpuHistory"] = list(self._cpu_history)[:-1]
            due = current["observed_at_ms"]
            live = result if due is not None and current["status"] != "stale" else {}
            comparison = self._monitor_comparison.observe(epoch, current, evidence=evidence, now_ms=now)
            return {**live, **history, "sensorSnapshot": current,
                    "expiresAt": due + MAX_SAMPLE_AGE_MS if due is not None else None,
                    **({"comparison": comparison} if comparison is not None else {})}

    def pause_hardware(self, generation=0, session=0):
        with self._monitor_lock:
            if not self._monitor_request(generation, session):
                return
            self._monitor_generation = generation
            self._monitor_paused = True
            self._pause_monitor_view()

    @staticmethod
    def _require_helper_close_ready():
        state = elevation.helper_drain_status()
        if state == "pending":
            raise HelperCloseBlocked("Windows 授权进程还未确认退出，窗口已保留。请稍后再次关闭。")
        if state != "drained":
            raise HelperCloseBlocked("Windows 未返回可核对的授权进程句柄，无法确认退出，窗口已保留。")

    def _can_close(self):
        if self._lock.locked():
            return False
        # The attached WinForms close hook shows the exact retry reason.
        # Before attachment, fail closed as a fallback without pumping UI.
        if not getattr(self._tray, "attached", False):
            if self._local_rule_requires_stop() or self._scheduling_policy_active():
                return False
            try:
                self._require_helper_close_ready()
            except HelperCloseBlocked:
                return False
        return True

    def _begin_close(self, choose=None):
        """Reserve the final exit after the native draft prompt has accepted."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self._require_helper_close_ready()
            if self._local_rule_requires_stop():
                raise HelperCloseBlocked(LOCAL_RULE_STOP_MESSAGE)
            if self._scheduling_policy_active():
                raise HelperCloseBlocked("请先在 CPU 调度预设中停止自动调度规则，选择保留或恢复。")
            status = self._switcher.status()
            if self._unknown_state or (status["engaged"] and not status["overridden"]):
                decision = choose(self._unknown_state) if choose else None
                if decision not in ("restore", "keep"):
                    return False
                self._finish_decision(decision, status["round"], skip=False)
            # Restoration can itself launch a helper; recheck after it, not
            # just before opening the exit dialog.
            self._require_helper_close_ready()
            self._closing = True
            return True
        finally:
            self._lock.release()

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise OperationBusy(
                "已有操作正在进行，本次请求未执行。请等待当前操作结束，"
                "不要重复点击。"
            )
        try:
            if self._closing:
                raise RuntimeError("程序正在退出，本次请求未执行。")
            yield
        finally:
            self._lock.release()

    def _require_known_state(self):
        self._require_legacy_rule_control()
        if not self._check_rule_startup():
            raise RuntimeError(rule_startup_guard.BLOCKED_MESSAGE)
        if not elevation.helper_drain_confirmed():
            raise RuntimeError(HELPER_DRAIN_MESSAGE)
        if self._unknown_state:
            raise RuntimeError(
                "上次写操作的结果未确认，已阻止新的写入。请先刷新并核对"
                "实际状态，再继续操作。"
            )

    def _mark_unknown(self, target):
        self._pending_recovery = target
        self._unknown_state = True
        if self._grant:
            self._grant.revoke()
        status = self._switcher.status()
        if status["enabled"] and not status["paused"]:
            self._switcher.pause("电源操作结果未确认，请刷新核对后再继续监测。")

    def _note_error(self, error, target):
        if isinstance(error, elevation.ElevationError) and error.unconfirmed:
            self._mark_unknown(getattr(error, "recovery_target", target))

    def _clear_unknown(self):
        self._unknown_state = False
        self._pending_recovery = None
        self._switcher.reconciled()

    def _verify_pending_write(self, plans):
        if self._unknown_state:
            if not elevation.helper_drain_confirmed():
                raise RuntimeError(HELPER_DRAIN_MESSAGE)
            target = self._pending_recovery
            if type(target) is dict and target.get("kind") == "multi_rule":
                raise RuntimeError("多规则写入结果待核对。请停止或重启后在“本机多规则会话”中核对；普通刷新不会继续写入。")
            try:
                result = recovery.verify(target, plans)
                if target.get("kind") == "draft_copy":
                    present = any(row["id"] == target["plan"] for row in plans)
                    self._copy_preflight.note_reconciled(target.get("review_id"), present)
                if result:
                    self._reconciled_batch = result
                    if result.get("items") and any(
                            any(item[s] != original["expected"][s] for s in batch_protocol.SIDES)
                            for item, original in zip(result["items"], self._pending_recovery["items"])):
                        result["notice"] = self._custom_copy(result["planId"])
            except Exception as error:
                raise RuntimeError(
                    "上次写操作的结果仍未确认，新的写入和自动切换继续暂停。"
                    "请在目标计划或隐藏项中核对实际状态后再次刷新。\n" + str(error)
                ) from error
            self._clear_unknown()

    def list_plans(self):
        with self._exclusive():
            plans = power_plans.list_plans()
            self._verify_pending_write(plans)
            return plans

    def plan_overview(self, reconcile=True):
        with self._exclusive():
            if self._unknown_state and reconcile is not True:
                return {"status": "partial", "plans": [],
                        "message": "上次写入结果未确认，请手动刷新并核对。"}
            try:
                plans = power_plans.list_plans()
            except power_plans.PlanListError as error:
                message = str(error)
                if self._unknown_state:
                    message += "\n上次写操作的结果仍未确认，新的写入和自动切换继续暂停。"
                return {"status": "partial" if error.plans else "failed",
                        "plans": error.plans, "message": message}
            except (OSError, ValueError, RuntimeError) as error:
                return {"status": "failed", "plans": [], "message": str(error)}
            try:
                self._verify_pending_write(plans)
            except RuntimeError as error:
                return {"status": "partial", "plans": plans, "message": str(error)}
            self._check_rule_startup()
            if not self._ready:
                self._ready = True
                self._configure()
            # Only verify the active indexed plan here. Other copies are
            # re-checked on scenario preview before they can be reused.
            available = {p["id"] for p in plans}
            rule = self._settings["AutoSwitch"]
            if (rule["Enabled"] and not self._switcher.status()["paused"]
                    and (rule["TargetPlan"] not in available
                         or rule["Restore"] == "plan" and rule["RestorePlan"] not in available)):
                self._switcher.pause("目标或恢复计划已不存在，请在设置中重新选择。")
            self._copies = home_presets.labels(available)
            active_id = next(p["id"] for p in plans if p["active"])
            if active_id in self._copies:
                self._copies.pop(active_id)
                self._copies.update(home_presets.labels({active_id}, verify=True))
            if self._previous and not any(
                    p["id"] == self._previous["from"] and p["active"] for p in plans):
                self._previous = None
            reconciled, self._reconciled_batch = self._reconciled_batch, None
            # Inventory is genuinely complete even while writes are inhibited.
            message = rule_startup_guard.BLOCKED_MESSAGE if self._rule_startup_blocker else ""
            return {"status": "ready", "plans": plans, "message": message,
                    "reconciled": reconciled}

    def active_plan(self):
        """Best-effort focus hint, never a write precondition or reconciliation."""
        # Focusing WebView2 often immediately precedes a tray command or click.
        # This read does not change shared state. Do not let it seize the
        # foreground lock and reject the user's subsequent command.
        if self._closing or self._unknown_state or self._lock.locked():
            return None
        return power_plans.get_active_plan_id()

    def mark_draft(self, pending, summary=None, revision=None):
        # A delayed bridge callback must not clear a newer draft warning.
        if type(revision) is int:
            if revision <= self._draft_revision:
                return
            self._draft_revision = revision
        details = [" ".join(str(line).split())[:160] for line in summary or []]
        self._draft_summary = (details or ["未保存的设置"]) if pending else []
        # The native path distinguishes hiding from exiting and names each plan.
        if not self._tray or not self._tray.attached:
            webview.windows[0].confirm_close = bool(pending)

    def system_accent(self):
        return appearance.system_accent()

    def _activated(self, plan_id, previous):
        self._switcher.note_manual_switch(plan_id)
        if previous and previous != plan_id:
            self._previous = {"from": plan_id, "to": previous}

    def activate(self, plan_id, expected_active=None):
        with self._exclusive():
            self._require_known_state()
            try:
                result = (power_plans.activate(plan_id, expected_active=expected_active)
                          if expected_active is not None else power_plans.activate(plan_id))
                self._activated(plan_id, expected_active)
                return result
            except Exception as error:
                self._note_error(error, {"kind": "active"})
                raise

    def restore_previous(self, expected_from, expected_to):
        with self._exclusive():
            self._require_known_state()
            if self._previous != {"from": expected_from, "to": expected_to}:
                raise ValueError("恢复记录已改变。请刷新后重新确认。")
            try:
                result = power_plans.activate(expected_to, expected_active=expected_from)
                self._switcher.note_manual_switch(expected_to)
                self._previous = None
                return result
            except Exception as error:
                self._note_error(error, {"kind": "active"})
                raise

    def preview_scenario(self, preset, base_id=None):
        # Read-only, like a presentation snapshot. A cancelled preview must
        # not block mode changes. apply_scenario validates its token under lock.
        return home_presets.preview(preset, base_id)

    def _record_preset(self, value, preset, previous=None, *, custom=False, version=presets.CLASSIC):
        if value["Unconfirmed"]:
            self._mark_unknown(None)
            self._pending_recovery = recovery.preset_target(value)
            return
        if value["Activated"]:
            self._activated(value["PlanId"], previous)
        if preset and value.get("Complete"):
            value["Notice"] = home_presets.remember(preset, value["PlanId"], custom=custom, version=version)

    def apply_scenario(self, preset, token, choice, base_id=None):
        with self._exclusive():
            self._require_known_state()
            data = home_presets.resolve_choice(preset, token, choice, base_id)
            previous = data["active"]
            try:
                if choice in ("new", "newCopy"):
                    result = presets.create(data["base"], data["newName"], data["targets"], True,
                                            expected_active=previous, preset_id=preset,
                                            version=data["recipeVersion"], token=data["recipeToken"])
                    self._record_preset(result, preset, previous, version=data["recipeVersion"])
                    return result
                if choice == previous:
                    return {"PlanId": previous, "Name": data["previousName"],
                            "Complete": True, "Activated": True, "AlreadyActive": True}
                plans = power_plans.activate(choice, expected_active=previous)
                self._activated(choice, previous)
                return {"PlanId": choice, "Name": next(p["name"] for p in plans if p["active"]),
                        "Complete": True, "Activated": True, "Reused": True}
            except Exception as error:
                self._note_error(error, {"kind": "plans" if choice in ("new", "newCopy") else "active"})
                raise

    def _entry_supported(self):
        return bool(elevation.ENTRY_AUTHORIZATION_AVAILABLE and self._tray
                    and self._tray.events and not elevation.is_process_elevated())

    def authorization_status(self):
        try:
            elevated = elevation.is_process_elevated()
            available = elevated is False and self._entry_supported()
        except (elevation.ElevationError, OSError):
            # A failed token query is not proof of non-elevated execution.
            elevated, available = None, False
        grant = self._grant
        return {"available": available,
                "policy": self._settings["ProAuthorization"] if available else "onSave",
                "expires": grant.expires if grant and grant.active and elevated is not None else None,
                "elevated": elevated}

    def _end_grant(self):
        grant, self._grant = self._grant, None
        if grant is not None:
            grant.close()

    def end_authorization(self):
        with self._exclusive():
            self._end_grant()
            return self.authorization_status()

    def authorize_parameters(self):
        # This endpoint is only called by an explicit confirmation click.
        with self._exclusive():
            self._require_known_state()
            if (not self._entry_supported() or self._settings["ProAuthorization"] != "onEntry"
                    or self._workspace != "pro" or not self._ready or not self._desktop_visible):
                raise ValueError("当前无法申请专业模式授权，仍可浏览和编辑草稿。")
            self._end_grant()
            self._grant = ParameterGrant()
            try:
                if not self._desktop_visible:
                    raise ValueError("窗口已隐藏，请重新确认。")
                self._grant.start()
            except Exception:
                self._end_grant()
                raise
            return self.authorization_status()

    def set_workspace(self, workspace):
        with self._exclusive(), self._appearance_lock:
            prefs = appearance.read_appearance()
            appearance.save_appearance(prefs["Mode"], prefs["Accent"], workspace=workspace)
            self._adopt_workspace(workspace)
            if workspace != "pro":
                self._end_grant()
            return self.authorization_status()

    def _custom_copy(self, identifier):
        if identifier in self._copies:
            self._copies[identifier]["custom"] = True
        try:
            return home_presets.mark_custom(identifier)
        except Exception:
            return "已保存参数，但未能更新副本标记。"

    def _save_batch(self, request):
        # The shared non-blocking operation lock serializes registration,
        # execution, publication and recovery against manual and automatic writes.
        identifier = request["requestId"]
        signature = batch_protocol.digest(request)
        if identifier in self._batches:
            previous, reply = self._batches[identifier]
            if previous != signature:
                raise ValueError("请求标识已绑定其他内容，未执行。")
            return deepcopy(reply)
        self._require_known_state()
        target = recovery.operation_target("saveBatch", request)
        authorization = None
        if (self._entry_supported() and self._settings["ProAuthorization"] == "onEntry"
                and batch_protocol.ordered_steps(request)):
            try:
                if not self._grant or self._workspace != "pro" or not self._desktop_visible:
                    raise ValueError("尚未授权，请确认后选择授权并保存。")
                self._grant.require_budget(request)
                authorization = self._grant
            except ValueError as error:
                reply = {"backup": None, "value": {"requestId": identifier, "planId": request["id"],
                         "status": "rejected", "items": [], "notice": str(error),
                         "activeRefresh": "notNeeded", "backupPath": None}}
                self._batches[identifier] = (signature, deepcopy(reply))
                return reply
        self._switcher.invalidate_scan()
        notify = self._tray.post if self._tray else None
        try:
            reply = execute("saveBatch", _notify=notify, _authorization=authorization, **request)
            result = reply["value"]
            self._last_batch = {"requestId": identifier, "status": result["status"],
                                "items": len(request["items"]), "metrics": result.get("metrics")}
            if result["status"] == "unknown":
                self._mark_unknown(target)
            elif result["status"] in ("verified", "partial") and any(
                    side["observed"] != side["before"] for item in result["items"]
                    for side in (item["ac"], item["dc"])):
                warning = self._custom_copy(request["id"])
                if warning:
                    result["notice"] = " ".join(filter(None, (result["notice"], warning)))
        except Exception:
            self._mark_unknown(target)
            reply = {"backup": None, "value": {"requestId": identifier, "planId": request["id"],
                     "status": "unknown", "activeRefresh": "unknown", "items": [], "backupPath": None,
                     "notice": "无法确认写入结果，请刷新并核对。"}}
        self._batches[identifier] = (signature, deepcopy(reply))
        return reply

    def report_lost_batch(self, request):
        """A renderer lost the reply. Do not replay, even for a known request."""
        normalized = batch_protocol.normalize(request)
        # If the original request is still running, register after it has
        # published its result. If it never arrived, reserve its ID now.
        with self._lock:
            identifier = normalized["requestId"]
            signature = batch_protocol.digest(normalized)
            record = self._batches.get(identifier)
            if record and record[0] != signature:
                raise ValueError("批次内容不匹配。")
            if not record:
                self._batches[identifier] = (signature, {"backup": None, "value": {
                    "requestId": identifier, "planId": normalized["id"], "status": "unknown",
                    "activeRefresh": "unknown", "backupPath": None, "items": [],
                    "notice": "响应丢失，未重放请求。请刷新核对现值。"}})
            if not self._unknown_state:
                self._mark_unknown(recovery.operation_target("saveBatch", normalized))

    def operation(self, action, values):
        allowed = {
            "copy", "rename", "delete", "snapshot", "save", "saveBatch", "visibility",
            "reveal", "restoreVisibility", "appearance", "setAppearance",
            "presets", "previewPreset", "createPreset", "diagnostics", "adminReport",
        }
        if action not in allowed:
            raise ValueError("未知操作")
        if action == "saveBatch":
            request = batch_protocol.normalize(values)
            try:
                with self._exclusive():
                    return self._save_batch(request)
            except OperationBusy as error:
                return {"backup": None, "value": {"requestId": request["requestId"],
                        "planId": request["id"], "status": "busy", "items": [],
                        "notice": str(error), "backupPath": None, "activeRefresh": "notNeeded"}}
        if action == "snapshot":
            # Read-only presentation request. A stale result is discarded by
            # the renderer and never participates in write validation.
            from core.platform import system
            with system.count_commands() as counts:
                result = execute(action, **values)
                result["counts"] = counts
                return result
        if action in ("appearance", "setAppearance"):
            with self._appearance_lock:
                result = execute(action, **values)
                if action == "appearance":
                    if self._config_issue:
                        result["value"]["Workspace"] = "normal"
                    self._adopt_workspace(result["value"].get("Workspace", "normal"))
                return result
        with self._exclusive():
            if action in MUTATING_ACTIONS:
                self._require_known_state()
            if action == "createPreset" and (not values.get("preset") or not values.get("token")):
                raise ValueError("请先预览配方并核对基底设置。")
            if action in ("reveal", "restoreVisibility"):
                # These global writes do not resolve a plan in their own route.
                power_plans.list_plans()
            target = None
            try:
                if action in MUTATING_ACTIONS:
                    target = recovery.operation_target(action, values)
                result = execute(action, **values)
                if action == "createPreset":
                    self._record_preset(result["value"], values.get("preset"),
                                        values.get("expectedActive"), custom=result["value"].get("Custom", True),
                                        version=values.get("version", presets.CLASSIC))
                if action == "save" and result["value"].get("Changed"):
                    warning = self._custom_copy(values["id"])
                    if warning:
                        result["value"]["Notice"] = warning
                return result
            except Exception as error:
                if action in MUTATING_ACTIONS:
                    self._note_error(error, target)
                raise

    def plan_file(self, action, plan_id):
        backup = Path(os.environ["LOCALAPPDATA"]) / "PowerPlanManager/Backups"
        window = webview.windows[0]
        if action not in {"export", "import", "restore"}:
            raise ValueError("未知文件操作")
        if action == "restore" and not backup.is_dir():
            raise ValueError(f"尚无自动备份。备份目录为 {backup}")
        with self._exclusive():
            if action in {"import", "restore"}:
                self._require_known_state()
            try:
                exporting = action == "export"
                paths = window.create_file_dialog(
                    webview.FileDialog.SAVE if exporting else webview.FileDialog.OPEN,
                    directory=str(backup) if action == "restore" else "",
                    save_filename=f"{plan_id}.pow" if exporting else "",
                    file_types=("电源计划 (*.pow)",),
                )
                if not paths:
                    return None
                path = Path(paths[0])
                if exporting:
                    if not path.suffix:
                        path = path.with_suffix(".pow")
                    exists = path.exists()
                    if exists and not window.create_confirmation_dialog("覆盖文件", str(path)):
                        return None
                    return execute("export", id=plan_id, path=str(path), overwrite=exists)
                if action == "restore" and not window.create_confirmation_dialog(
                        "恢复为新计划", f"{path}\n恢复后保留现有计划和当前启用状态。"):
                    return None
                return execute("import", path=str(path))
            except Exception as error:
                self._note_error(error, {"kind": "plans"})
                raise

    def open_backups(self):
        from core.common.paths import backups_directory
        folder = backups_directory()
        if not folder.is_dir():
            raise ValueError("备份目录不存在。")
        os.startfile(str(folder))

    def control_panel(self):
        subprocess.Popen([str(SYSTEM32 / "control.exe"), "/name", "Microsoft.PowerOptions"])
