import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import threading
import winreg

import webview

from core import elevation, power_plans
from desktop.operations import SYSTEM32, execute

MUTATING_ACTIONS = {
    "copy", "rename", "delete", "save", "reveal", "restoreVisibility",
}


class PlanApi:
    def __init__(self):
        self._lock = threading.Lock()
        self._unknown_state = False

    def _can_close(self):
        return not self._lock.locked()

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError(
                "已有操作正在进行，本次请求未执行。请等待当前操作结束，"
                "不要重复点击。"
            )
        try:
            yield
        finally:
            self._lock.release()

    def _require_known_state(self):
        if self._unknown_state:
            raise RuntimeError(
                "上次写操作的结果未确认，已阻止新的写入。请先刷新并核对"
                "实际状态，再继续操作。"
            )

    def _note_error(self, error):
        if isinstance(error, elevation.ElevationError) and error.unconfirmed:
            self._unknown_state = True

    def _clear_unknown(self):
        self._unknown_state = False

    def list_plans(self):
        with self._exclusive():
            plans = power_plans.list_plans()
            self._clear_unknown()
            return plans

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
                return power_plans.activate(plan_id)
            except Exception as error:
                self._note_error(error)
                raise

    def operation(self, action, values):
        allowed = {
            "copy", "rename", "delete", "snapshot", "save", "visibility",
            "reveal", "restoreVisibility", "appearance", "setAppearance",
        }
        if action not in allowed:
            raise ValueError("未知操作")
        with self._exclusive():
            if action in MUTATING_ACTIONS:
                self._require_known_state()
            try:
                return execute(action, **values)
            except Exception as error:
                self._note_error(error)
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
                self._note_error(error)
                raise

    def control_panel(self):
        subprocess.Popen([str(SYSTEM32 / "control.exe"), "/name", "Microsoft.PowerOptions"])
