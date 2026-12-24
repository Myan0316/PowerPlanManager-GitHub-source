"""Read one explicitly picked backup; never open referenced paths or write data."""
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
import stat
from uuid import uuid4

from core.common.app_settings import validate_autoswitch
from core.rules.rule_activation_review import _inventory
from core.rules.rule_book import (MAX_RULES, DraftRuleStore, DraftScratchCleanupUnconfirmed, MigrationAppendError, RuleBook,
                            draft_book_view, migrate_legacy, parse_book, to_object)
from core.rules.rule_draft_backup import (ImportedBackup, InvalidBackup, MAX_BYTES, conditional_rule_copy,
                                         parse_backup, path_rule_copy, preview_migration, single_editor_draft)
from core.common.validation import resolve_guid
from desktop.rules.rule_draft_backup import _local_disk


def _reparse(entry):
    return bool(getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _selected_file(paths):
    if type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str:
        raise ValueError("expected one native selection")
    path = Path(paths[0])
    if (not path.is_absolute() or path.drive.startswith("\\") or path.suffix.lower() != ".json"
            or path.is_reserved() or ":" in path.name or path.name.endswith((" ", "."))):
        raise ValueError("expected a local JSON file")
    parent = path.parent.resolve(strict=True)
    if parent.drive.startswith("\\") or not _local_disk(parent):
        raise ValueError("expected a local disk")
    return parent / path.name


def _file_sample(entry):
    if (not stat.S_ISREG(entry.st_mode) or _reparse(entry) or entry.st_nlink != 1
            or not 0 < entry.st_size <= MAX_BYTES):
        raise ValueError("backup is not a bounded ordinary file")
    return (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)


def _read_selected(path):
    parent = path.parent.stat(follow_symlinks=False)
    if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
        raise ValueError("cannot verify backup parent")
    before = _file_sample(path.lstat())
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _file_sample(os.fstat(stream.fileno())) != before:
            raise ValueError("backup changed while opening")
        raw = stream.read(MAX_BYTES + 1)
        after = _file_sample(os.fstat(stream.fileno()))
    current_parent = path.parent.stat(follow_symlinks=False)
    if (len(raw) != before[2] or after != before or _file_sample(path.lstat()) != before
            or _reparse(current_parent) or not os.path.samestat(parent, current_parent)):
        raise ValueError("backup changed while reading")
    return raw, before, (parent.st_dev, parent.st_ino)


@dataclass(frozen=True)
class LoadOffer:
    path: Path = field(repr=False)
    evidence: tuple = field(repr=False)
    local_path: Path = field(repr=False)
    local_bytes: bytes | None = field(repr=False)
    inventory: tuple = field(repr=False)
    backup: ImportedBackup = field(repr=False)
    orders: frozenset[int]
    mapped_orders: frozenset[int]
    batch_orders: frozenset[int]
    batch_limit: int
    epoch: int
    conditional_orders: frozenset[int]
    conditional_mapped_orders: frozenset[int]
    path_orders: frozenset[int]
    path_mapped_orders: frozenset[int]


def blocked(reason):
    return {"status": "blocked", "reason": reason, "read_only": True, "persisted": False,
            "activation_available": False}


def _same_backup(offer):
    try:
        return _read_selected(offer.path) == offer.evidence
    except (OSError, RuntimeError, ValueError):
        return False


def _current_inventory(read_inventory, inventory_allowed):
    if inventory_allowed() is not True:
        return None
    try:
        first, last = _inventory(read_inventory()), _inventory(read_inventory())
        if first == last and last[0] is not None and inventory_allowed() is True:
            return tuple(sorted(last[0].items())), last[1]
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def preview_local_import(*, native_pick, visible_epoch, draft_source, read_inventory, inventory_allowed, retain):

    epoch = visible_epoch()
    if epoch is None:
        return blocked("visible_local_window_required")
    try:
        paths = native_pick()
    except (OSError, RuntimeError, AttributeError, ValueError, IndexError):
        return blocked("native_dialog_unavailable")
    if not paths:
        return {**blocked("selection_cancelled"), "status": "cancelled"}
    if visible_epoch() != epoch:
        return blocked("visible_local_window_required")
    try:
        path = _selected_file(paths)
        evidence = _read_selected(path)
        backup = parse_backup(evidence[0])
    except InvalidBackup as error:
        return blocked(error.args[0])
    except (OSError, RuntimeError, AttributeError, ValueError):
        return blocked("backup_file_unverified")
    local = None
    store = None
    try:
        store = DraftRuleStore(draft_source())
        local_bytes, local = store.read()
    except (OSError, RuntimeError, ValueError):
        store, local = None, None
    inventory = _current_inventory(read_inventory, inventory_allowed)
    if store is not None:
        try:
            if draft_source() != store.path or store.read()[0] != local_bytes:
                local = None
        except (OSError, RuntimeError, ValueError):
            local = None
    try:
        if _read_selected(path) != evidence:
            return blocked("backup_changed")
    except (OSError, RuntimeError, ValueError):
        return blocked("backup_changed")
    if visible_epoch() != epoch:
        return blocked("visible_local_window_required")
    if inventory_allowed() is not True:
        inventory = None
    plan_ids = frozenset(guid for guid, _ in inventory[0]) if inventory is not None else None
    view = preview_migration(backup, local, plan_ids)
    allowed, mapped, batch = set(), set(), set()
    conditional, conditional_mapped = set(), set()
    full_paths, paths_mapped = set(), set()
    batch_limit = 0
    if local is not None and (local_bytes is None or local.interval_seconds == backup.book.interval_seconds):
        batch_limit = MAX_RULES - max((row.order for row in local.rules), default=0)
    for row in view["rows"]:
        if row["path_count"]:
            # A complete backup can be copied as a literal, unbound stopped
            # draft. Its path and title never enter this preview payload.
            issues = set(row["issues"]) - {"paths_unverified", "capacity_conflict"}
            if batch_limit >= 1 and plan_ids:
                if not issues:
                    if path_rule_copy(backup, row["order"], plan_ids) is not None:
                        full_paths.add(row["order"])
                        row["path_save_available"] = True
                    else:
                        row["issues"].append("path_native_review_unavailable")
                elif issues <= {"target_missing", "restore_missing"}:
                    originals = {row["target_id"], row["restore_id"]} - {None}
                    if path_rule_copy(backup, row["order"], plan_ids | originals) is not None:
                        paths_mapped.add(row["order"])
                        row["path_mapping_available"] = True
                    else:
                        row["issues"].append("path_native_review_unavailable")
            continue
        if "condition" in row:
            # Never load a conditional rule into the legacy editor. Offer a
            # separate native-confirmed exact append; only reviewed GUID
            # replacements may differ from the backup.
            issues = set(row["issues"])
            exact = None
            if batch_limit >= 1 and not issues - {"capacity_conflict"}:
                exact = conditional_rule_copy(backup, row["order"], plan_ids)
                if exact is not None:
                    conditional.add(row["order"])
                    row["conditional_save_available"] = True
            elif (batch_limit >= 1 and plan_ids and issues & {"target_missing", "restore_missing"}
                  and not issues - {"target_missing", "restore_missing", "capacity_conflict"}):
                originals = {row["target_id"], row["restore_id"]} - {None}
                exact = conditional_rule_copy(backup, row["order"], plan_ids | originals)
                if exact is not None:
                    conditional_mapped.add(row["order"])
                    row["conditional_mapping_available"] = True
            if exact is not None:
                row["local_label"] = {"name": exact.name, "filenames": [match.name for match in exact.matches]}
            elif row["state"] == "can_review_as_new":
                row["state"] = "needs_review"
                row["issues"].append("editor_cannot_preserve")
                view["can_review_count"] -= 1
                view["needs_review_count"] += 1
            continue
        batch_candidate = batch_limit >= 2 and not set(row["issues"]) - {"capacity_conflict"}
        projection = None
        if batch_candidate or row["state"] == "can_review_as_new":
            projection = single_editor_draft(backup, row["order"], plan_ids)
        if batch_candidate and projection is not None:
            batch.add(row["order"])
        if row["state"] == "can_review_as_new":
            if projection is not None:
                allowed.add(row["order"])
                row["editor_load_available"] = True
            else:
                row["state"] = "needs_review"
                row["issues"].append("editor_cannot_preserve")
                view["can_review_count"] -= 1
                view["needs_review_count"] += 1
        elif plan_ids and row["issues"] and set(row["issues"]) <= {"target_missing", "restore_missing"}:
            # A projection using the original IDs verifies that plan
            # absence is the only obstacle; it makes no mapping choice.
            originals = {row["target_id"], row["restore_id"]} - {None}
            projection = single_editor_draft(backup, row["order"], plan_ids | originals)
            if projection is not None:
                row["editor_mapping_available"] = True
                mapped.add(row["order"])
        if projection is not None:
            # Local native-picker presentation only. The verified projection
            # excludes paths and path-like titles; export/core previews stay redacted.
            row["local_label"] = {"name": projection["draft_name"],
                                  "filenames": projection["draft"]["Processes"]}
    if mapped or conditional_mapped or paths_mapped:
        view["local_mapping_plans"] = [{"id": guid, "name": name} for guid, name in inventory[0]]
    if len(batch) < 2:
        batch.clear()
    if batch:
        view["batch"] = {"orders": sorted(batch), "limit": min(batch_limit, len(batch)),
                         "interval_seconds": backup.book.interval_seconds}
    if allowed or mapped or batch or conditional or conditional_mapped or full_paths or paths_mapped:
        view["load_review_id"] = retain(LoadOffer(
            path, evidence, store.path, local_bytes, inventory, backup, frozenset(allowed), frozenset(mapped),
            frozenset(batch), batch_limit, epoch, frozenset(conditional), frozenset(conditional_mapped),
            frozenset(full_paths), frozenset(paths_mapped)))
    return view


def _reviewed_plan_replacements(offer, order, choices):
    ids = frozenset(guid for guid, _ in offer.inventory[0])
    original = next(rule for rule in offer.backup.book.rules if rule.order == order)
    required = {}
    if original.target not in ids:
        required["target"] = original.target
    if original.restore == "plan" and original.restore_plan not in ids:
        required["restore_plan"] = original.restore_plan
    if (type(choices) is not dict or not required or None in required.values()
            or choices.keys() != required.keys()):
        return None
    try:
        replacements = {field: resolve_guid(value) for field, value in choices.items()}
    except ValueError:
        return None
    return replacements if set(replacements.values()) <= ids else None


def load_editor_draft(offer, order, *, visible_epoch, draft_source, read_inventory, inventory_allowed,
                      fresh_time, choices=None):
    orders = offer.orders if choices is None else offer.mapped_orders
    if type(order) is not int or order not in orders:
        return blocked("backup_rule_not_loadable")
    replacements = None
    if choices is not None:
        replacements = _reviewed_plan_replacements(offer, order, choices)
        if replacements is None:
            return blocked("mapping_unverified")
    if visible_epoch() != offer.epoch:
        return blocked("visible_local_window_required")
    if not fresh_time():
        return blocked("review_expired")
    inventory = _current_inventory(read_inventory, inventory_allowed)
    if inventory != offer.inventory:
        return blocked("inventory_unverified" if inventory is None else "inventory_changed")
    if not _same_backup(offer):
        return blocked("backup_changed")
    store = DraftRuleStore(offer.local_path)
    try:
        with store.review_guard():
            if draft_source() != store.path or store.read()[0] != offer.local_bytes:
                return blocked("drafts_changed")
            if visible_epoch() != offer.epoch:
                return blocked("visible_local_window_required")
            if inventory_allowed() is not True:
                return blocked("inventory_unverified")
            if not fresh_time():
                return blocked("review_expired")
            payload = single_editor_draft(offer.backup, order, frozenset(guid for guid, _ in inventory[0]),
                                          reviewed_plan_replacements=replacements)
            if payload is None:
                return blocked("backup_rule_not_loadable")
            return {"status": "draft_ready", "read_only": True, "persisted": False,
                    "activation_available": False, **payload}
    except MigrationAppendError as error:
        return blocked(error.args[0])
    except (OSError, RuntimeError, ValueError):
        return blocked("drafts_unverified")


def append_editor_draft(offer, order, name, draft, *, visible_epoch, draft_source, read_inventory,
                        inventory_allowed, fresh_time, publish_guard, mapped_payload=None):
    if visible_epoch() != offer.epoch:
        return blocked("visible_local_window_required")
    if not fresh_time():
        return blocked("review_expired")
    if type(name) is not str or not name.strip() or type(draft) is not dict or draft.get("Enabled") is not False:
        return blocked("backup_rule_not_loadable")
    if mapped_payload is not None and (name != mapped_payload["draft_name"] or draft != mapped_payload["draft"]):
        return blocked("mapped_draft_changed")
    try:
        candidate = validate_autoswitch(draft)
        if "Supply" in candidate or not candidate["Processes"] or not candidate["TargetPlan"]:
            return blocked("backup_rule_not_loadable")
        if candidate["Restore"] == "plan" and not candidate["RestorePlan"]:
            return blocked("backup_rule_not_loadable")
        new_rule = replace(migrate_legacy(candidate, str(uuid4())).rules[0], name=name.strip())
        # Validate the user-edited title before the append operation.
        parse_book(to_object(RuleBook(candidate["IntervalSeconds"], (new_rule,))))
    except (TypeError, ValueError):
        return blocked("backup_rule_not_loadable")
    inventory = _current_inventory(read_inventory, inventory_allowed)
    if inventory is None:
        return blocked("inventory_unverified")
    if inventory != offer.inventory:
        return blocked("inventory_changed")
    ids = dict(inventory[0])
    if new_rule.target not in ids or new_rule.restore_plan is not None and new_rule.restore_plan not in ids:
        return blocked("inventory_changed")

    def recheck():
        current = _current_inventory(read_inventory, inventory_allowed)
        if current != inventory:
            raise MigrationAppendError("inventory_unverified" if current is None else "inventory_changed")
        if not _same_backup(offer):
            raise MigrationAppendError("backup_changed")

    try:
        if not _same_backup(offer):
            return blocked("backup_changed")
        if draft_source() != offer.local_path:
            return blocked("drafts_changed")
        store = DraftRuleStore(offer.local_path)
        original_id = next(rule.id for rule in offer.backup.book.rules if rule.order == order)
        value, saved = store.append_migration(new_rule, candidate["IntervalSeconds"], expected=offer.local_bytes,
                                              original_id=original_id, recheck=recheck, publish_guard=publish_guard)
    except MigrationAppendError as error:
        return blocked(error.args[0])
    except DraftScratchCleanupUnconfirmed:
        return {**blocked("draft_scratch_cleanup_unconfirmed"), "read_only": False, "persisted": None}
    except (OSError, RuntimeError, ValueError):
        return {**blocked("draft_save_unconfirmed"), "read_only": False, "persisted": None}
    return {"status": "saved", "persisted": True, "activation_available": False,
            "book": draft_book_view(value, saved)}


def append_backup_batch(offer, orders, *, visible_epoch, draft_source, read_inventory, inventory_allowed,
                        native_confirm, fresh_time, publish_guard, conditional=False, full_path=False, choices=None):
    """Append reviewed snapshots only; typed rows bypass legacy editing."""
    interval = offer.backup.book.interval_seconds
    if conditional and full_path:
        return blocked("backup_rule_not_loadable")
    if conditional or full_path:
        if full_path:
            offered = offer.path_orders if choices is None else offer.path_mapped_orders
            project = path_rule_copy
        else:
            offered = offer.conditional_orders if choices is None else offer.conditional_mapped_orders
            project = conditional_rule_copy
        if (type(orders) is not list or len(orders) != 1 or type(orders[0]) is not int
                or orders[0] not in offered):
            return blocked("backup_rule_not_loadable")
        order = orders[0]
        replacements = None
        if choices is not None:
            replacements = _reviewed_plan_replacements(offer, order, choices)
            if replacements is None:
                return blocked("mapping_unverified")
        plan_ids = frozenset(guid for guid, _ in offer.inventory[0])
        rule = project(offer.backup, order, plan_ids, reviewed_plan_replacements=replacements)
        if rule is None:
            return blocked("backup_rule_not_loadable")
        selected = (rule,)
        # The native dialog names the exact condition, applications and both
        # original/mapped GUIDs, not a renderer-supplied draft.
        original = next(row for row in offer.backup.book.rules if row.order == order)
        trigger = {"running": "应用在运行", "foreground": "应用在前台"}[
            rule.condition.app_match if rule.condition is not None else "running"]
        supply = {"any": "不限供电", "ac": "仅插电", "battery": "仅电池"}[
            rule.condition.power if rule.condition is not None else "any"]
        if full_path:
            names = "\n" + "\n".join(f"完整路径：{match.path}" if match.path is not None else f"文件名：{match.name}"
                                    for match in rule.matches)
            note = ("\n只保留备份中上述路径文字，不检查是否存在或更改路径；不会打开程序、绑定本机身份。"
                    "\n以后需用已存草稿的本机绑定入口独立选择并核对实际 EXE。")
        else:
            names = "、".join(match.name for match in rule.matches)
            note = ""
        target = original.target if rule.target == original.target else f"{original.target} → {rule.target}"
        restore = ("恢复至本轮之前的计划" if rule.restore == "previous" else original.restore_plan
                   if rule.restore_plan == original.restore_plan else f"{original.restore_plan} → {rule.restore_plan}")
        title = "另存未绑定的完整路径规则草稿" if full_path else "另存带条件的停用规则草稿"
        prompt = (f"第 {order} 条：{rule.name}\n匹配应用：{names}\n触发条件：{trigger}，{supply}"
                  f"\n目标计划：{target}\n恢复：{restore}\n冷却 {rule.cooldown} 秒；检查间隔 {interval} 秒。"
                  f"{note}\n只追加一条独立停用草稿，不覆盖、启用规则或更改电源计划。是否继续？")
    else:
        if (choices is not None or type(orders) is not list or not 2 <= len(orders) <= offer.batch_limit
                or any(type(order) is not int or order not in offer.batch_orders for order in orders)
                or len(set(orders)) != len(orders)):
            return blocked("backup_batch_not_loadable")
        # The backup book is sorted by original priority. A bridge caller
        # cannot change that order with its selection list.
        chosen = set(orders)
        selected = tuple(rule for rule in offer.backup.book.rules if rule.order in chosen)
        order_text = "、".join(str(rule.order) for rule in selected)
        title = "批量另存停用规则草稿"
        prompt = (f"按备份顺序（{order_text}）追加 {len(selected)} 条停用草稿？"
                  f"检查间隔为 {interval} 秒，名称无冲突，不会覆盖、启用规则或更改电源计划。")
    store = DraftRuleStore(offer.local_path)

    def recheck():
        if visible_epoch() != offer.epoch:
            raise MigrationAppendError("visible_local_window_required")
        if not fresh_time():
            raise MigrationAppendError("review_expired")
        inventory = _current_inventory(read_inventory, inventory_allowed)
        if inventory != offer.inventory:
            raise MigrationAppendError("inventory_unverified" if inventory is None else "inventory_changed")
        if not _same_backup(offer):
            raise MigrationAppendError("backup_changed")
        if draft_source() != offer.local_path:
            raise MigrationAppendError("drafts_changed")

    try:
        recheck()
        if store.read()[0] != offer.local_bytes:
            return blocked("drafts_changed")
        with publish_guard():
            pass
    except MigrationAppendError as error:
        return blocked(error.args[0])
    except (OSError, RuntimeError, ValueError):
        return blocked("drafts_unverified")

    try:
        if native_confirm(title, prompt) is not True:
            return {**blocked("selection_cancelled"), "status": "cancelled"}
    except (OSError, RuntimeError, AttributeError, ValueError, IndexError):
        return blocked("native_dialog_unavailable")

    try:
        recheck()
        new_rules = tuple(replace(rule, id=str(uuid4())) for rule in selected)
        verification = {"verify_published": True} if conditional or full_path else {}
        if full_path:
            verification["allow_unbound_paths"] = True
        store.append_migrations(new_rules, interval, expected=offer.local_bytes,
                                original_ids=tuple(rule.id for rule in selected), recheck=recheck,
                                publish_guard=publish_guard, **verification)
    except MigrationAppendError as error:
        return blocked(error.args[0])
    except DraftScratchCleanupUnconfirmed:
        return {**blocked("draft_scratch_cleanup_unconfirmed"), "read_only": False, "persisted": None}
    except (OSError, RuntimeError, ValueError):
        return {**blocked("draft_save_unconfirmed"), "read_only": False, "persisted": None}
    return {"status": "saved", "persisted": True, "activation_available": False, "count": len(selected)}
