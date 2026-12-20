import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import threading
import winreg

import webview

from core import app_settings, elevation, hardware, power_plans, processes
from desktop.autoswitch import AutoSwitcher
from desktop.operations import SYSTEM32, execute
from desktop import recovery

MUTATING_ACTIONS = {
    "copy", "rename", "delete", "save", "reveal", "restoreVisibility", "createPreset",
}


class PlanApi:
    def __init__(self):
        self._lock = threading.Lock()
        self._appearance_lock = threading.Lock()
        self._unknown_state = False
        self._pending_recovery = None
        self._monitor = hardware.Monitor()
        self._monitor_lock = threading.Lock()
        self._monitor_issued_session = 0
        self._monitor_session = 0
        self._monitor_generation = -1
        self._monitor_paused = False
        self._settings = app_settings.read_settings()
        self._switcher = AutoSwitcher(guard=self._background_guard, notify=self._notify)
        self._tray = None
        self._closing = False

    @contextmanager
    def _background_guard(self):
        acquired = self._lock.acquire(blocking=False)
        try:
            yield acquired and not self._unknown_state and not self._closing
        finally:
            if acquired:
                self._lock.release()

    def _notify(self, event):
        # AutoSwitcher calls this while holding the shared operation guard.
        # Record uncertainty before notifying the UI; do not acquire that same
        # non-reentrant lock again from the callback.
        if event.get("unconfirmed"):
            self._mark_unknown(event.get("recovery"))
        if self._tray and not self._closing:
            self._tray.post(event)

    def _configure(self):
        config = self._settings["AutoSwitch"]
        self._switcher.configure(config)
        if config["Enabled"]:
            self._switcher.resume()
            self._switcher.start()
        else:
            self._switcher.stop()

    def _shutdown(self):
        # Normal window exits reserve closing in _begin_close(). This fallback
        # also serialises shutdown with an already-running operation.
        with self._lock:
            self._closing = True
        self._switcher.stop()
        with self._monitor_lock:
            self._monitor_paused = True
            self._monitor.close()

    def behavior(self):
        return {"settings": self._settings, "status": self._switcher.status(),
                "apps": processes.desktop_apps()}

    def save_behavior(self, settings):
        with self._exclusive():
            config = app_settings.validate_settings(settings)
            auto = config["AutoSwitch"]
            if auto["Enabled"]:
                existing = {p["id"] for p in power_plans.list_plans()}
                if auto["TargetPlan"] not in existing or (
                        auto["Restore"] == "plan" and auto["RestorePlan"] not in existing):
                    raise ValueError("所选计划已不存在，请刷新后重新选择。")
            self._settings = app_settings.save_settings(config)
            self._configure()
            return self._settings

    def begin_hardware(self):
        """Give a new renderer its own sequence without revoking the old one yet."""
        with self._monitor_lock:
            if self._closing:
                return None
            self._monitor_issued_session += 1
            return self._monitor_issued_session

    def _monitor_request(self, generation, session):
        # Called only while holding the independent monitor lifecycle lock.
        if any(type(value) is not int or value < 0 for value in (generation, session)):
            raise ValueError("采样代次无效。")
        if (self._closing or session < self._monitor_session
                or session > self._monitor_issued_session):
            return False
        if session > self._monitor_session:
            self._monitor_session = session
            self._monitor_generation = -1
            self._monitor_paused = False
        return generation >= self._monitor_generation

    def hardware_status(self, generation=0, session=0):
        # This lock is independent of power writes. Check again after taking
        # it: an older bridge request may arrive after hide or final shutdown.
        with self._monitor_lock:
            if (not self._monitor_request(generation, session)
                    or (generation == self._monitor_generation and self._monitor_paused)):
                return None
            self._monitor_generation = generation
            self._monitor_paused = False
            return self._monitor.sample()

    def pause_hardware(self, generation=0, session=0):
        with self._monitor_lock:
            if not self._monitor_request(generation, session):
                return
            self._monitor_generation = generation
            self._monitor_paused = True
            self._monitor.close()

    def _can_close(self):
        return not self._lock.locked()

    def _begin_close(self):
        """Reserve the final exit after the native draft prompt has accepted."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self._closing = True
            return True
        finally:
            self._lock.release()

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError(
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
        if self._unknown_state:
            raise RuntimeError(
                "上次写操作的结果未确认，已阻止新的写入。请先刷新并核对"
                "实际状态，再继续操作。"
            )

    def _mark_unknown(self, target):
        self._pending_recovery = target
        self._unknown_state = True

    def _note_error(self, error, target):
        if isinstance(error, elevation.ElevationError) and error.unconfirmed:
            self._mark_unknown(getattr(error, "recovery_target", target))

    def _clear_unknown(self):
        self._unknown_state = False
        self._pending_recovery = None

    def _verify_pending_write(self, plans):
        if self._unknown_state:
            try:
                recovery.verify(self._pending_recovery, plans)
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

    def plan_overview(self):
        with self._exclusive():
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
            return {"status": "ready", "plans": plans, "message": ""}

    def mark_draft(self, pending):
        webview.windows[0].confirm_close = bool(pending)

    def system_accent(self):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
                color, _ = winreg.QueryValueEx(key, "AccentColor")
            return f"#{color & 255:02x}{color >> 8 & 255:02x}{color >> 16 & 255:02x}"
        except OSError:
            return "#2563eb"

    def activate(self, plan_id):
        with self._exclusive():
            self._require_known_state()
            try:
                result = power_plans.activate(plan_id)
                self._switcher.note_manual_switch(plan_id)
                return result
            except Exception as error:
                self._note_error(error, {"kind": "active"})
                raise

    def set_window_size(self, size):
        from core import appearance
        from desktop.window import apply_window_size

        if not isinstance(size, str) or size not in appearance.WINDOW_SIZES:
            raise ValueError("窗口尺寸无效。")
        with self._appearance_lock:
            prefs = appearance.read_appearance()
            apply_window_size(webview.windows[0], size)
            appearance.save_appearance(prefs["Mode"], prefs["Accent"], size=size)

    def operation(self, action, values):
        allowed = {
            "copy", "rename", "delete", "snapshot", "save", "visibility",
            "reveal", "restoreVisibility", "appearance", "setAppearance",
            "presets", "previewPreset", "createPreset", "diagnostics", "adminReport",
        }
        if action not in allowed:
            raise ValueError("未知操作")
        if action in ("appearance", "setAppearance"):
            with self._appearance_lock:
                return execute(action, **values)
        with self._exclusive():
            if action in MUTATING_ACTIONS:
                self._require_known_state()
            if action in ("reveal", "restoreVisibility"):
                # These global writes do not resolve a plan in their own route.
                power_plans.list_plans()
            target = None
            try:
                if action in MUTATING_ACTIONS:
                    target = recovery.operation_target(action, values)
                result = execute(action, **values)
                if action == "createPreset":
                    if result["value"]["Unconfirmed"]:
                        # Mark first so malformed recovery metadata also fails
                        # closed instead of allowing another system write.
                        self._mark_unknown(None)
                        self._pending_recovery = recovery.preset_target(result["value"])
                    if result["value"]["Activated"]:
                        self._switcher.note_manual_switch(result["value"]["PlanId"])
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

    def control_panel(self):
        subprocess.Popen([str(SYSTEM32 / "control.exe"), "/name", "Microsoft.PowerOptions"])
