"""Run the source CLI under Windows without changing a system power plan."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

CLI = Path(__file__).resolve().parents[2] / "src" / "query_cli.py"


def check(condition, step):
    if not condition:
        raise RuntimeError(step)


def main():
    if os.name != "nt":
        raise RuntimeError("This smoke check needs Windows.")
    with TemporaryDirectory(prefix="ppm-agent-readonly-") as profile:
        folder = Path(profile) / "PowerPlanManager"
        env = dict(os.environ, LOCALAPPDATA=profile)

        def call(tool, *args, status=0):
            proc = subprocess.run([sys.executable, str(CLI), tool, *args], env=env,
                                  capture_output=True, text=True, timeout=40)
            check(proc.returncode == status and not proc.stderr, "Unexpected CLI process result: " + tool)
            return json.loads(proc.stdout)

        denied = call("get_power_state", status=3)
        check(denied["status"] == "denied" and not folder.exists(), "Default opt-out did not hold")
        folder.mkdir()
        settings = folder / "settings.json"
        granted = '{"ExternalReadOnly": true}'
        settings.write_text(granted, encoding="utf-8")
        first = call("get_power_state")["result"]
        check(first["complete"] and first["active_plan_id"] and
              first["rule_state"]["status"] == "unavailable", "No verified Windows plan state")
        snapshot = call("get_sensor_snapshot")["result"]
        check(snapshot["status"] in ("available", "unavailable") and snapshot["observed_at_ms"] is not None,
              "Windows monitor did not produce an observation")
        sensors = {row["target"]: row for row in snapshot["metrics"]
                   if row["metric"] in ("temperature", "utilization")}
        check(sensors["cpu.package"]["value"] is None and sensors["cpu.total"]["value"] is None,
              "Source query fabricated CPU package temperature or utilization")
        metadata = call("list_power_settings")["result"]
        check(metadata["status"] in ("available", "partial") and metadata["settings"] and
              metadata["plan_id"] == first["active_plan_id"] and
              all(row["writable"] is False for row in metadata["settings"]),
              "No verified Windows settings for the active plan")
        selected = call("list_power_settings", first["active_plan_id"])["result"]
        check(selected["scope"] == "selected_plan_allowlist" and selected["settings"] == metadata["settings"],
              "Explicit plan read did not match the same active plan")
        review = call("review_plan", first["active_plan_id"])["result"]
        check(review["plan_id"] == first["active_plan_id"] and review["status"] == selected["status"] and
              review["limitations"] and isinstance(review["conflicts"], list),
              "Read-only configuration review did not use the verified plan snapshot")
        after = call("get_power_state")["result"]
        check(after["complete"] and first["active_plan_id"] == after["active_plan_id"],
              "Active plan differed after read-only queries")
        check(settings.read_text(encoding="utf-8") == granted and list(folder.iterdir()) == [settings],
              "Query wrote or created settings files")
        settings.write_text('{"ExternalReadOnly": false}', encoding="utf-8")
        check(call("get_sensor_snapshot", status=3)["status"] == "denied", "Revocation did not hold")
        print("Windows read-only CLI: opt-out, verified state, single-sample semantics, unchanged plan, revocation PASS")


if __name__ == "__main__":
    main()
