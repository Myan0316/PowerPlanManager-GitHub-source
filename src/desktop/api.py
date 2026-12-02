import os
from pathlib import Path
import subprocess
import threading
import winreg

import webview

from core import power_plans
from desktop.operations import SYSTEM32, execute


class PlanApi:
    def __init__(self):
        self._lock = threading.Lock()

    def _can_close(self):
        return not self._lock.locked()

    def list_plans(self):
        return power_plans.list_plans()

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
        with self._lock:
            return power_plans.activate(plan_id)

    def operation(self, action, values):
        allowed = {"copy", "rename", "delete", "snapshot", "save", "visibility",
                   "reveal", "restoreVisibility", "appearance", "setAppearance"}
        if action not in allowed:
            raise ValueError("未知操作")
        with self._lock:
            return execute(action, **values)

    def plan_file(self, action, plan_id):
        backup = Path(os.environ["LOCALAPPDATA"]) / "PowerPlanManager/Backups"
        window = webview.windows[0]
        if action not in {"export", "import", "restore"}:
            raise ValueError("未知文件操作")
        if action == "restore" and not backup.is_dir():
            raise ValueError(f"尚无自动备份。备份目录为 {backup}")
        with self._lock:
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

    def control_panel(self):
        subprocess.Popen([str(SYSTEM32 / "control.exe"), "/name", "Microsoft.PowerOptions"])
