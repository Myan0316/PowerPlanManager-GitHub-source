"""Run the source CLI under Windows without changing a system power plan."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

CLI = Path(__file__).resolve().parents[3] / "src" / "query_cli.py"


def check(condition, step):
    if not condition:
        raise RuntimeError(step)


def draft_copy_readback(active_id, metadata):
    # Use production readers only; this path has no way to create or alter
    # a power plan. Both observations include all settings, including hidden.
    sys.path.insert(0, str(CLI.parent))
    from desktop.power.draft_copy_preflight import CopyPreflight
    from core.power.power_plans import list_plans
    from uuid import uuid4

    before = {(p["id"], p["name"], p["active"]) for p in list_plans()}
    display = next((row for row in metadata["settings"] if row["setting_id"] ==
                    "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e" and row["value_status"] == "available"), None)
    check(display is not None and display["allowed_values"]["kind"] == "range",
          "No verified display timeout to exercise local copy preflight")
    domain = display["allowed_values"]
    before_value = display["ac_value"]
    target = domain["minimum"] if before_value != domain["minimum"] else domain["minimum"] + domain["step"]
    check(0 <= target <= domain["maximum"] and target != before_value, "No display timeout alternative")
    raw = json.dumps({"schema_version": 1, "plan_id": active_id, "supply": "ac", "changes": [
        {"group_id": display["group_id"], "setting_id": display["setting_id"], "value": target, "unit": "s"}
    ]})
    preflight = CopyPreflight()
    proposed = preflight.preview(raw, "PPM-read-only-" + uuid4().hex)
    reviewed = preflight.recheck(proposed["review_id"])
    check(proposed["status"] == "review_only" and proposed["base_id"] == active_id
          and proposed["changes"][0]["before"] == before_value
          and proposed["changes"][0]["after"] == target and reviewed.active_id == active_id,
          "Copy preflight did not re-read the same real Windows baseline")
    after = {(p["id"], p["name"], p["active"]) for p in list_plans()}
    check(before == after, "Read-only copy review changed the Windows inventory")
    print("Windows copy preflight read-only: full baseline reverified, nothing created or enabled PASS")
    return raw


def rule_preview_readback(active_id):
    from core.power.power_plans import list_plans
    from core.scheduling.processes import process_names
    from core.rules.rule_preview import preview_rules, single_rule

    before = list_plans()
    name = Path(sys.executable).name.lower()
    running = [{"name": item} for item in process_names()]
    draft = {"Enabled": True, "Processes": [name], "TargetPlan": active_id}
    observed = preview_rules([single_rule(draft)], before, running)
    check(observed["status"] == "keep" and observed["read_only"] and observed["target"] == active_id
          and observed["restore_target"] == active_id and name in observed["states"][0]["matched_names"],
          "Read-only rule preview could not match this running Python or explain the already active plan.")
    check({(p["id"], p["name"], p["active"]) for p in before} ==
          {(p["id"], p["name"], p["active"]) for p in list_plans()},
          "One-shot rule preview changed the Windows inventory.")


def ranked_rule_preview_readback(active_id):
    """Exercise the same ranked evaluator and draft store with real Windows reads."""
    from dataclasses import replace
    from core.power.power_plans import list_plans
    from core.scheduling.processes import process_names
    from core.rules.rule_book import DraftRuleStore, parse_book
    from core.rules.rule_preview import preview_rules

    name = Path(sys.executable).name.lower()
    first_id, waiter_id = "44444444-4444-4444-8444-444444444444", "55555555-5555-4555-8555-555555555555"

    def inventory():
        return {(p["id"], p["name"], p["active"]) for p in list_plans()}

    before = inventory()
    with TemporaryDirectory(prefix="ppm-ranked-readonly-") as profile:
        folder = Path(profile) / "PowerPlanManager"
        folder.mkdir()
        store = DraftRuleStore(folder / "auto-rule-drafts.json")
        book = parse_book({"version": 1, "interval_seconds": 3, "rules": [
            {"id": identifier, "name": label, "enabled": False, "order": priority,
             "matches": [{"kind": "name", "value": name}], "target": active_id,
             "restore": "previous", "restore_plan": None, "cooldown": seconds}
            for identifier, label, priority, seconds in [
                (waiter_id, "waiter", 2, 12), (first_id, "first", 1, 5),
            ]
        ]})
        store.save(book, expected=None)
        initial = {p.name: p.read_bytes() for p in folder.iterdir()}
        _, stored = store.read()
        plans = list_plans()
        running = [{"name": item} for item in process_names()]
        check(all(not rule.enabled for rule in stored.rules), "Draft fixture was not disabled.")
        result = preview_rules([replace(rule, enabled=True) for rule in stored.rules], plans, running)
        check(result["status"] == "keep" and result["read_only"]
              and result["winner"] == first_id and result["waiting"] == [waiter_id]
              and result["target"] == active_id and result["restore_target"] == active_id
              and result["cooldown_seconds"] == 5
              and all(name in row["matched_names"] for row in result["states"]),
              "Preview did not rank two disabled drafts against the real Python process.")
        check({p.name: p.read_bytes() for p in folder.iterdir()} == initial,
              "Ranked preview changed or created a profile file.")
    check(inventory() == before, "Ranked preview changed real Windows plan inventory.")
    print("Windows ranked draft preview: real process, expected priority, unchanged profile and plans PASS")


def agent_app_rule_preview_readback(call, active_id):
    # Use only the already verified GUID and a synthetic executable name.
    # Even the hypothetical target and restore plan are the same active GUID.
    raw = json.dumps({
        "schema_version": 1, "initial_plan_id": active_id, "apps": ["ppm-hypothetical.exe"],
        "rules": [{"apps": [0], "target_plan_id": active_id, "restore": "previous",
                   "restore_plan_id": None, "cooldown_seconds": 3}],
        "steps": [{"at_seconds": 0, "running": [0], "foreground": 0, "supply": "ac"},
                  {"at_seconds": 1, "running": [], "foreground": None, "supply": "ac"},
                  {"at_seconds": 4, "running": [], "foreground": None, "supply": "ac"}],
    })
    result = call("preview_app_rules", raw)["result"]
    check(result["status"] == "preview_ready" and result["hypothetical"] is True
          and result["read_only"] is True and result["executed"] is False
          and result["initial_plan_id"] == active_id,
          "Hypothetical application preview did not verify the caller's active-plan GUID")
    steps = result["steps"]
    check([(row["at_seconds"], row["winner"], row["reason"]) for row in steps] ==
          [(0, 0, "first_winner"), (1, None, "all_apps_exited"), (4, None, "already_restored")]
          and all(row["active_before"] == row["active_after"] == row["restore_target"] == active_id
                  and row["restore_rule"] == 0 and row["restore_basis"] == "previous"
                  and row["cooldown_seconds"] == 3 for row in steps),
          "Hypothetical application preview did not match the caller's start, cooldown and restore")
    print("Windows Agent rule preview: verified inventory, synthetic start/exit/restore PASS")
    return raw


def agent_cpu_policy_preview_readback(call, topology):
    # The existing native topology assertion precedes this function. Preview
    # currently supports single-group group 0 only; do not fabricate coordinates.
    groups = topology["groups"]
    if (len(groups) != 1 or groups[0]["group_id"] != 0
            or not 1 <= topology["logical_processor_count"] <= 64):
        print("Windows Agent CPU policy preview: SKIP unsupported processor group topology")
        return None
    coordinate = groups[0]["processor_numbers"][0]
    raw = json.dumps({"schema_version": 1, "kind": "affinity",
                      "topology": topology, "processors": [coordinate]})
    result = call("preview_cpu_policy", raw)["result"]
    check(result == {"status": "preview_only", "reason": None, "kind": "affinity",
                     "group_id": 0, "processors": [coordinate], "priority": None,
                     "local_confirmation": "required", "system_write": False,
                     "saved": False, "target_checked": False},
          "CPU policy preview did not verify the caller's processor against fresh topology")
    print("Windows Agent CPU policy preview: verified group-0 coordinate, no process target PASS")
    return raw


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
        check(call("get_cpu_topology", status=3)["status"] == "denied" and not folder.exists(),
              "Topology opt-out did not hold")
        # Denial precedes parsing and evidence collection, even with an invalid draft.
        for tool in ("preview_app_rules", "preview_cpu_policy"):
            check(call(tool, "{}", status=3) ==
                  {"status": "denied", "reason": "external_read_not_enabled"} and not folder.exists(),
                  "Hypothetical preview opt-out did not hold: " + tool)
        folder.mkdir()
        settings = folder / "settings.json"
        granted = '{"ExternalReadOnly": true}'
        settings.write_text(granted, encoding="utf-8")
        first = call("get_power_state")["result"]
        check(first["complete"] and first["active_plan_id"] and
              first["rule_state"]["status"] == "unavailable", "No verified Windows plan state")
        topology = call("get_cpu_topology")["result"]
        check(topology["status"] == "available"
              and topology["source"] == "windows.get_logical_processor_information_ex"
              and topology["physical_core_count"] == len(topology["cores"]) > 0
              and topology["logical_processor_count"] ==
              sum(group["logical_processor_count"] for group in topology["groups"]) > 0
              and topology["ccd"]["status"] == topology["core_type"]["status"] == "unknown",
              "Windows did not return a verified read-only topology snapshot")
        print("Windows read-only topology: verified core/group counts; CCD and P/E unknown PASS")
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
        raw = draft_copy_readback(first["active_plan_id"], selected)
        rule_preview_readback(first["active_plan_id"])
        ranked_rule_preview_readback(first["active_plan_id"])
        preview = call("preview_preset", raw)["result"]
        proposed = call("propose_preset", json.dumps({
            "intent": "Windows read-only integration", "draft": json.loads(raw),
            "reasons": ["disposable draft only"],
        }))["result"]
        check(preview["status"] == "preview_only" and proposed["preview"] == preview
              and proposed["draft"] == json.loads(raw) and not proposed["saved"] and not proposed["system_write"],
              "Preview/proposal did not use the same verified Windows data")
        app_raw = agent_app_rule_preview_readback(call, first["active_plan_id"])
        cpu_raw = agent_cpu_policy_preview_readback(call, topology)
        after = call("get_power_state")["result"]
        check(after["complete"] and first["active_plan_id"] == after["active_plan_id"],
              "Active plan differed after read-only queries")
        check(call("list_power_settings")["result"]["settings"] == metadata["settings"],
              "Draft queries changed a base setting")
        check(settings.read_text(encoding="utf-8") == granted and list(folder.iterdir()) == [settings],
              "Query wrote or created settings files")
        revoked = '{"ExternalReadOnly": false}'
        settings.write_text(revoked, encoding="utf-8")
        check(call("get_sensor_snapshot", status=3)["status"] == "denied", "Revocation did not hold")
        check(call("get_cpu_topology", status=3)["status"] == "denied", "Topology revocation did not hold")
        check(call("preview_preset", raw, status=3)["status"] == "denied", "Draft permission revocation did not hold")
        for tool, draft in (("preview_app_rules", app_raw), ("preview_cpu_policy", cpu_raw or "{}")):
            check(call(tool, draft, status=3) == {"status": "denied", "reason": "external_read_not_enabled"},
                  "Hypothetical preview revocation did not hold: " + tool)
        check(settings.read_text(encoding="utf-8") == revoked and list(folder.iterdir()) == [settings],
              "Revoked queries wrote or created settings files")
        print("Windows read-only CLI: opt-out, verified state, single-sample semantics, unchanged plan, revocation PASS")


if __name__ == "__main__":
    main()
