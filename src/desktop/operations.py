import json
import os
from pathlib import Path
import subprocess

SCRIPT = Path(__file__).with_name("operations.ps1")
SYSTEM32 = Path(os.environ["SystemRoot"]) / "System32"


def execute(action, **values):
    process = subprocess.run(
        [str(SYSTEM32 / "WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile",
         "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)],
        input=json.dumps(dict(values, action=action)), encoding="utf-8",
        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or "操作未完成，请刷新核对。")
    return json.loads(process.stdout)
