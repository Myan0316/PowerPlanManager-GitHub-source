"""Read-only local comparison of one fixed sample on one exact plan."""

import json

from core.power import settings
from core.power.online_preset_samples import BALANCED, BATTERY_TIMERS, TIMER_ROWS
from core.power.preset_draft import _within, preview_draft
from core.power.read_power_settings import project
from desktop.power.native_plan_evidence import inventory, raw_units, unit_matches


def preview(sample_id, side, *, read_inventory=inventory, read_settings=settings.snapshot):
    if type(sample_id) is not str or sample_id != BATTERY_TIMERS or type(side) is not str or side not in ("ac", "dc"):
        return {"status": "invalid_request"}

    unavailable = {"status": "parameters_unverified"}
    try:
        before = read_inventory()
        if BALANCED not in before:
            return {"status": "balanced_missing"}
        snapshot = read_settings(BALANCED, True)
        if read_inventory() != before:
            return {"status": "inventory_changed"}
        if (type(snapshot) is not dict or snapshot.get("PlanId") != BALANCED or snapshot.get("SettingsError") != ""
                or type(snapshot.get("Settings")) is not list):
            return unavailable
        units = raw_units(snapshot.get("RawOutput"), BALANCED)
        data = project(snapshot["Settings"])
        if data is None:
            return unavailable
        available = {(row["group_id"], row["setting_id"]): row for row in data[0]}

        checked, goals, rows = [], [], []
        for key, ac, dc in TIMER_ROWS:
            target = ac if side == "ac" else dc
            row = available.get(key)
            if (row is None or row["unit"] != "s" or row["value_status"] != "available"
                    or not unit_matches(units.get(key, []), "s") or not _within(target, row["allowed_values"])):
                return unavailable
            checked.append(row)
            goals.append({"group_id": key[0], "setting_id": key[1], "value": target, "unit": "s"})
            rows.append({"name": row["name"], "before": row[side + "_value"], "after": target, "unit": "s"})

        # All rows, including the opposite side and any unchanged values, are
        # independently verified above. Only the existing read-only draft
        # comparison is permitted, with no path to any writer or stored draft.
        raw = json.dumps({"schema_version": 1, "plan_id": BALANCED, "supply": side, "changes": goals})
        report = preview_draft(raw, lambda _: {"status": "available", "plan_id": BALANCED,
                                              "reason": None, "observed_at_ms": None, "settings": checked})
        if any(row["before"] != row["after"] for row in rows) and report["status"] != "preview_only":
            return unavailable
        return {"status": "preview_only", "plan_id": BALANCED, "supply": side, "rows": rows}
    except (OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError):
        # Do not return paths, OEM names, command output or partial diffs.
        return unavailable
