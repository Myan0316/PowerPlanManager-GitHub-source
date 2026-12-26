"""Read-only scenario previews and a local index of successfully created copies.

The index is only a hint. Never modify an indexed plan or trust its display
name. Before reuse, enumerate Windows plans and compare their real AC/DC
settings. An edited copy can still be selected explicitly as a custom plan.
"""

import hashlib
import json
import os
import uuid

from core.common import paths
from core.platform import system_power
from core.power import power_plans, presets, settings
from core.common.validation import resolve_guid

NAMES = {"quiet": "安静办公", "performance": "游戏与渲染",
         "overnight": "挂机下载", "battery": "外出省电"}
LEGACY_NAMES = {"quiet": ("清凉静音",), "performance": ("高性能", "满血高性能"),
                "overnight": ("夜间挂机",), "battery": ("离电长续航",)}
HOME_VERSION = presets.CANDIDATE
COMPARISON_KEYS = {(item[0], item[1]): (key, item[2])
                   for key, item in presets.SETTINGS.items()}
PRINCIPAL = set(presets.PRINCIPAL)
MAX_COPIES = 64


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def fingerprint(identifier):
    snapshot = settings.snapshot(identifier, True)
    if snapshot["PlanId"] != identifier or snapshot["SettingsError"] or not snapshot["Settings"]:
        raise ValueError("无法核对副本的参数。")
    return _fingerprint(snapshot["Settings"])


def _fingerprint(settings_rows):
    rows = [(s.get("GroupId") or "", s.get("SettingId") or "", s.get("AcValue"), s.get("DcValue"))
            for s in settings_rows]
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


def remember(preset, identifier, *, custom=False, version=presets.CLASSIC):
    """Metadata failure must never turn a confirmed power operation into failure."""
    try:
        identifier = resolve_guid(identifier)
        if preset not in NAMES:
            raise ValueError("未知预设")
        index = _index()
        index[identifier] = {"preset": preset, "recipeVersion": version,
                             "stamp": "" if custom else fingerprint(identifier)}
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
        return remember(item["preset"], identifier, custom=True,
                        version=item.get("recipeVersion", presets.CLASSIC))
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
                continue
        result[key] = {"preset": item["preset"], "custom": custom,
                       "version": item.get("recipeVersion", presets.CLASSIC)}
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


def _read_settings(identifier):
    try:
        data = settings.snapshot(identifier, True)
        if data.get("PlanId") != identifier or data.get("SettingsError") or not data.get("Settings"):
            return {}
        rows = data["Settings"]
        indexed = {(row.get("GroupId"), row.get("SettingId")): row for row in rows}
        if len(indexed) != len(rows) or any(not all(key) for key in indexed):
            return {}
        return indexed
    except (OSError, ValueError, RuntimeError):
        return {}


def _comparison(current, other, targets=()):
    """Compare verified active values against the real selected plan or
    the base after overlaying only the settings the recipe will write."""
    proposed = {(row["GroupId"], row["SettingId"]): row for row in targets}
    rows = []
    complete = bool(current and other)
    for key in sorted(current.keys() | other.keys()):
        before, after = current.get(key, {}), other.get(key, {})
        source = after or before
        kind, name = COMPARISON_KEYS.get(key, ("", source.get("Name") or "未命名设置"))
        for side in ("Ac", "Dc"):
            was = before.get(side + "Value")
            will = proposed.get(key, {}).get(side, after.get(side + "Value"))
            if was is None or will is None:
                complete = False
            changed = was != will and was is not None and will is not None
            if changed or was is None or will is None or kind in PRINCIPAL:
                rows.append({"Name": name, "Kind": kind, "Side": side,
                             "Current": was, "Target": will,
                             "Choices": source.get("Choices") or [], "Unit": source.get("Unit") or "",
                             "Changed": changed, "Inherited": side not in proposed.get(key, {})})
    return {"rows": rows, "complete": complete}


def preview(preset, base_id=None):
    if not isinstance(preset, str) or preset not in NAMES:
        raise ValueError("未知预设。")
    plans = power_plans.list_plans()
    active = next(p for p in plans if p["active"])
    title = NAMES[preset]
    identifiers = {plan["id"] for plan in plans}
    base = resolve_guid(base_id) if base_id is not None else (
        presets.BALANCED if presets.BALANCED in identifiers else presets.default_base(plans, preset))
    if base not in identifiers:
        raise ValueError("基底计划已不存在，请重新选择。")
    original = presets.preview(preset, base, HOME_VERSION)
    snapshots = {}

    def snapshot(identifier):
        if identifier not in snapshots:
            snapshots[identifier] = _read_settings(identifier)
        return snapshots[identifier]

    active_settings = snapshot(active["id"])
    base_settings = snapshot(base)
    power = system_power.read()
    targets, skipped, compatible = _targets(original)
    copies = _index()
    options = []
    for plan in plans:
        key = plan["id"]
        recorded = copies.get(key)
        known = recorded and recorded["preset"] == preset
        titles = (title, original["Name"], *LEGACY_NAMES[preset])
        if not known and plan["name"].strip() not in titles:
            continue
        try:
            current = fingerprint(key)
        except (OSError, ValueError, RuntimeError):
            current = None
        kind = "sameName"
        if known:
            if current and recorded["stamp"] == current:
                kind = "verified" if recorded.get("recipeVersion", presets.CLASSIC) == HOME_VERSION else "other"
            elif current:
                kind = "custom"
            else:
                kind = "unknown"
        options.append({"id": key, "name": plan["name"], "kind": kind,
                        "stamp": current, "active": plan["active"]})
    # Check the *active* plan too. It can already provide this exact result
    # without being a managed copy, having a familiar name, or using this base.
    already_matching = False
    if active_settings:
        active_recipe = presets._preview(preset, HOME_VERSION, active, {
            "PlanId": active["id"], "SettingsError": "", "Settings": list(active_settings.values()),
        })
        edits, omitted, supported = _targets(active_recipe)
        already_matching = (bool(supported) and not edits and not omitted
                            and not active_recipe.get("Unavailable")
                            and all(row["Status"] == "ok" for row in active_recipe["Items"]))
        if already_matching:
            matching = next((item for item in options if item["active"]), None)
            active_stamp = _fingerprint(active_settings.values())
            if matching:
                matching.update(stamp=active_stamp, matchesRecipe=True)
            else:
                options.append({"id": active["id"], "name": active["name"], "kind": "matching",
                                "stamp": active_stamp, "active": True, "matchesRecipe": True})
    # Reuse is preferred. A duplicate requires an explicit separate choice.
    reusable = [item for item in options if item["kind"] == "verified"]
    can_create = bool(targets and not original.get("Limited"))
    if not reusable and compatible and not targets and not original.get("Limited") and not any(o["id"] == base for o in options):
        try:
            base_stamp = fingerprint(base)
        except (OSError, ValueError, RuntimeError):
            base_stamp = None
        options.append({"id": base, "name": original["BaseName"], "kind": "base",
                        "stamp": base_stamp, "active": active["id"] == base})
    for option in options:
        if option["stamp"]:
            option["impact"] = _comparison(active_settings, snapshot(option["id"]))
    default = ""
    if already_matching:
        default = active["id"]
    elif len(reusable) == 1:
        default = reusable[0]["id"]
    elif len(options) == 1 and options[0]["kind"] == "base" and options[0]["stamp"]:
        default = options[0]["id"]
    elif not options and can_create:
        default = "new"
    result = {
        "preset": preset, "title": title, "active": active["id"], "previousName": active["name"],
        "base": base, "baseName": original["BaseName"], "options": options, "skipped": skipped,
        "compatible": compatible, "targets": targets, "newName": _new_name(title, plans),
        "create": bool(can_create and not reusable), "duplicate": bool(can_create and reusable),
        "recipeVersion": HOME_VERSION, "recipeToken": original.get("Token"),
        "impact": _comparison(active_settings, base_settings, targets),
        "powerStatus": power,
        "items": original["Items"], "principal": original.get("Principal", []),
        "limited": original.get("Limited", False), "summary": original.get("Summary", ""),
        "chooseBase": presets.BALANCED not in identifiers and base_id is None,
        "baseOptions": [{"id": plan["id"], "name": plan["name"]} for plan in plans],
        "default": default,
    }
    if original.get("Unavailable") or (preset == "battery" and power["battery_present"] is False):
        result.update(create=False, duplicate=False, default="", options=[],
                      unavailable=original.get("Unavailable") or "本机未检测到电池，离电参数无法生效。")
    elif not options and not can_create:
        result["unavailable"] = ("本机无法核对这个场景所需的关键参数，未提供新建操作。"
                                 if original.get("Limited") else "暂无可用的场景方案。")
    # Includes current values and alignment metadata so a stale preview cannot
    # silently inherit a changed setting when the user confirms.
    result["token"] = _digest([result, original["Items"]])
    return result


def resolve_choice(preset, token, choice, base_id=None):
    current = preview(preset, base_id)
    if current["token"] != token:
        raise ValueError("计划、参数或可用选项已变化。请返回并重新预览。")
    if (choice == "new" and current["create"]) or (choice == "newCopy" and current["duplicate"]):
        if current["chooseBase"]:
            raise ValueError("未找到平衡计划，请先选择基底并重新预览。")
        return current
    if not any(item["id"] == choice and item["stamp"] for item in current["options"]):
        raise ValueError("请先选择已核对的计划或创建独立副本。")
    return current
