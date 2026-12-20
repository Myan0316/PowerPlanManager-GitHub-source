"""Read-only scenario previews and a local index of successfully created copies.

The index is only a hint. Never modify an indexed plan or trust its display
name. Before reuse, enumerate Windows plans and compare their real AC/DC
settings. An edited copy can still be selected explicitly as a custom plan.
"""

import hashlib
import json
import os
import uuid

from core import hardware, paths, power_plans, presets, settings
from core.validation import resolve_guid

NAMES = {"quiet": "清凉静音", "performance": "满血高性能",
         "overnight": "夜间挂机", "battery": "离电长续航"}
MAX_COPIES = 64


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def fingerprint(identifier):
    snapshot = settings.snapshot(identifier, True)
    if snapshot["PlanId"] != identifier or snapshot["SettingsError"] or not snapshot["Settings"]:
        raise ValueError("无法核对副本的参数。")
    rows = [(s.get("GroupId") or "", s.get("SettingId") or "", s.get("AcValue"), s.get("DcValue"))
            for s in snapshot["Settings"]]
    return _digest(sorted(rows, key=lambda row: row[:2]))


def _index():
    try:
        path = paths.data_directory() / "preset-copies.json"
        if path.stat().st_size > 32768:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or len(data) > MAX_COPIES:
            return {}
        return {resolve_guid(key): item for key, item in data.items()
                if isinstance(item, dict) and item.get("preset") in NAMES
                and isinstance(item.get("stamp"), str) and len(item["stamp"]) <= 64}
    except (ValueError, TypeError, RuntimeError, OSError):
        return {}


def remember(preset, identifier, *, custom=False):
    """Metadata failure must never turn a confirmed power operation into failure."""
    try:
        identifier = resolve_guid(identifier)
        if preset not in NAMES:
            raise ValueError("未知预设")
        index = _index()
        index[identifier] = {"preset": preset, "stamp": "" if custom else fingerprint(identifier)}
        while len(index) > MAX_COPIES:
            del index[next(iter(index))]
        path = paths.data_directory() / "preset-copies.json"
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            tmp.write_text(json.dumps(index), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return ""
    except Exception:
        return "未能记录副本来源。下次请在预览时核对同名计划。"


def mark_custom(identifier):
    item = _index().get(identifier)
    if item and item["stamp"]:
        return remember(item["preset"], identifier, custom=True)
    return ""


def labels(plan_ids, *, verify=False):
    result = {}
    for key, item in _index().items():
        if key not in plan_ids:
            continue
        custom = not item["stamp"]
        if verify and not custom:
            try:
                custom = fingerprint(key) != item["stamp"]
            except (ValueError, OSError, RuntimeError):
                custom = True
        result[key] = {"preset": item["preset"], "custom": custom}
    return result


def _new_name(title, plans):
    names = {p["name"].strip().casefold() for p in plans}
    candidate = title
    number = 2
    while candidate.casefold() in names:
        candidate = f"{title} ({number})"
        number += 1
    return candidate


def _targets(preview):
    changed, skipped = [], []
    compatible = 0
    for row in preview["Items"]:
        if row["Status"] in ("missing", "readonly", "partial"):
            skipped.append({"name": row["Name"], "reason": row["Note"]})
        if "Ac" not in row:
            continue
        sides = {side: row[side]["Target"] for side in ("Ac", "Dc")
                 if not row[side].get("Unsupported") and row[side]["Note"] != "保持基底"}
        if sides:
            compatible += 1
        if row["Selected"] and sides:
            changed.append({key: row[key] for key in ("Name", "GroupId", "SettingId")} | sides)
    return changed, skipped, compatible


def preview(preset):
    if not isinstance(preset, str) or preset not in NAMES:
        raise ValueError("未知预设。")
    plans = power_plans.list_plans()
    active = next(p for p in plans if p["active"])
    title = NAMES[preset]
    base = presets.default_base(plans, preset)
    original = presets.preview(preset, base)
    targets, skipped, compatible = _targets(original)
    copies = _index()
    options = []
    for plan in plans:
        key = plan["id"]
        recorded = copies.get(key)
        known = recorded and recorded["preset"] == preset
        if not known and plan["name"].strip() not in (title, original["Name"]):
            continue
        try:
            current = fingerprint(key)
        except (OSError, ValueError, RuntimeError):
            current = None
        kind = "sameName"
        if known:
            kind = "verified" if current and recorded["stamp"] == current else "custom"
        options.append({"id": key, "name": plan["name"], "kind": kind,
                        "stamp": current, "active": plan["active"]})
    # Do not create a duplicate if a verified copy is already available.
    reusable = [item for item in options if item["kind"] == "verified"]
    if not reusable and compatible and not targets and not any(o["id"] == base for o in options):
        options.append({"id": base, "name": original["BaseName"], "kind": "base",
                        "stamp": fingerprint(base), "active": active["id"] == base})
    result = {
        "preset": preset, "title": title, "active": active["id"], "previousName": active["name"],
        "base": base, "baseName": original["BaseName"], "options": options, "skipped": skipped,
        "compatible": compatible, "targets": targets, "newName": _new_name(title, plans),
        "create": bool(targets and not reusable),
        "default": reusable[0]["id"] if len(reusable) == 1 else ("new" if not options and targets else ""),
    }
    if preset == "battery" and hardware.battery_present() is False:
        result.update(create=False, default="", options=[], unavailable="本机未检测到电池，离电参数无法生效。")
    # Includes current values and alignment metadata so a stale preview cannot
    # silently inherit a changed setting when the user confirms.
    result["token"] = _digest([result, original["Items"]])
    return result


def resolve_choice(preset, token, choice):
    current = preview(preset)
    if current["token"] != token:
        raise ValueError("计划、参数或可用选项已变化。请返回并重新预览。")
    if choice == "new" and current["create"]:
        return current
    if not any(item["id"] == choice and item["stamp"] for item in current["options"]):
        raise ValueError("请先选择已核对的计划或创建独立副本。")
    return current
