"""Format independent disabled rule drafts for a deliberate local backup."""
from collections import Counter
from dataclasses import dataclass, field, replace
import json
import unicodedata

from core.common.app_settings import validate_autoswitch
from core.rules.rule_book import MAX_RULES, RuleBook, _unique, migrate_legacy, parse_book, to_object


FORMAT = "PowerPlanManager.RuleDraftBackup"
VERSION = 1
MAX_BYTES = 128 * 1024


@dataclass(frozen=True)
class PreparedBackup:
    complete: bool
    rule_count: int
    excluded_path_rules: int
    full_path_count: int
    filename_count: int
    payload: bytes | None = field(repr=False)

    def summary(self):
        return {"format_version": VERSION, "scope": "complete" if self.complete else "redacted",
                "rule_count": self.rule_count, "excluded_path_rules": self.excluded_path_rules,
                "full_path_count": self.full_path_count, "filename_count": self.filename_count,
                "original_names_included": self.complete and self.rule_count > 0,
                "plan_guids_included": self.rule_count > 0}


class InvalidBackup(ValueError):
    """Bounded error, never expose the selected file or its contents."""


@dataclass(frozen=True)
class ImportedBackup:
    scope: str
    book: RuleBook = field(repr=False)
    literal_path_orders: frozenset[int] = field(repr=False)


def prepare_backup(book, scope):
    """Keep rule semantics; never silently replace an exact path with a name."""
    if type(scope) is not str or scope not in ("redacted", "complete"):
        raise ValueError("请选择默认隐私范围或完整本机备份。")
    if type(book) is not RuleBook or any(rule.enabled for rule in book.rules):
        raise ValueError("只允许备份已保存的独立停用草稿。")
    complete = scope == "complete"
    chosen = tuple(rule for rule in book.rules if complete or all(match.path is None for match in rule.matches))
    hidden = len(book.rules) - len(chosen)
    if not complete:
        # Titles are free text and may themselves contain paths or account
        # names, so retaining them would defeat the default privacy scope.
        chosen = tuple(replace(rule, name=f"规则 {rule.order}") for rule in chosen)
    paths = sum(match.path is not None for rule in chosen for match in rule.matches)
    filenames = sum(match.path is None for rule in chosen for match in rule.matches)
    data = None
    if chosen:
        wrapper = {"format": FORMAT, "version": VERSION, "scope": scope,
                   "drafts": to_object(RuleBook(book.interval_seconds, chosen), portable=True)}
        data = (json.dumps(wrapper, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("草稿备份超过大小限制。")
    return PreparedBackup(complete, len(chosen), hidden, paths, filenames, data)


def parse_backup(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise InvalidBackup("invalid_backup")
    try:
        wrapper = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError, RecursionError):
        raise InvalidBackup("invalid_backup") from None
    if (type(wrapper) is not dict or wrapper.keys() != {"format", "version", "scope", "drafts"}
            or wrapper["format"] != FORMAT):
        raise InvalidBackup("invalid_backup")
    if type(wrapper["version"]) is not int or wrapper["version"] != VERSION:
        raise InvalidBackup("unsupported_backup_version")
    scope = wrapper["scope"]
    if type(scope) is not str or scope not in ("redacted", "complete"):
        raise InvalidBackup("invalid_backup")
    try:
        book = parse_book(wrapper["drafts"])
    except (TypeError, ValueError, RecursionError):
        raise InvalidBackup("invalid_backup") from None
    if (not book.rules or any(rule.enabled for rule in book.rules)
            or any(match.binding is not None for rule in book.rules for match in rule.matches)):
        raise InvalidBackup("invalid_backup")
    if scope == "redacted" and any(rule.name != f"规则 {rule.order}" or any(m.path for m in rule.matches)
                                   for rule in book.rules):
        raise InvalidBackup("invalid_backup")
    # The normal rule parser case-normalizes paths. A migrated path must
    # instead be provably identical to the text in the selected backup.
    # Keep only eligible row numbers, not a second copy of private path text.
    source_paths = {
        row["order"]: tuple(match["value"] for match in row["matches"] if match["kind"] == "path")
        for row in wrapper["drafts"]["rules"]
    }
    literal_paths = frozenset(rule.order for rule in book.rules if source_paths[rule.order]
                              and source_paths[rule.order] == tuple(
                                  match.path for match in rule.matches if match.path is not None))
    return ImportedBackup(scope, book, literal_paths)


def preview_migration(backup, local_book, verified_plan_ids):
    """Return a migration checklist, not a book that can be saved or run."""
    known_local = type(local_book) is RuleBook
    local_rules = local_book.rules if known_local else ()
    used_ids = {rule.id for rule in local_rules}
    used_names = {rule.name.casefold() for rule in local_rules}
    incoming_names = Counter(rule.name.casefold() for rule in backup.book.rules)
    interval_conflict = (bool(local_rules and local_book.interval_seconds != backup.book.interval_seconds)
                         if known_local else None)
    capacity_conflict = (len(local_rules) + len(backup.book.rules) > MAX_RULES if known_local else None)

    def plan_reference(guid):
        if guid is None:
            return "not_set"
        if verified_plan_ids is None:
            return "unverified"
        return "verified" if guid in verified_plan_ids else "missing"

    rows = []
    for rule in backup.book.rules:
        path_count = sum(match.path is not None for match in rule.matches)
        target = plan_reference(rule.target)
        restore = "previous" if rule.restore == "previous" else plan_reference(rule.restore_plan)
        issues = []
        if not rule.matches:
            issues.append("no_application")
        if path_count:
            issues.append("paths_unverified")
            if rule.order not in backup.literal_path_orders:
                issues.append("path_spelling_changed")
        if target != "verified":
            issues.append("target_" + target)
        if restore not in ("previous", "verified"):
            issues.append("restore_" + restore)
        if not known_local:
            issues.append("local_drafts_unverified")
        if rule.id in used_ids:
            issues.append("local_id_conflict")
        if rule.name.casefold() in used_names:
            issues.append("local_name_conflict")
        if incoming_names[rule.name.casefold()] > 1:
            issues.append("backup_name_conflict")
        if interval_conflict:
            issues.append("interval_conflict")
        if capacity_conflict:
            issues.append("capacity_conflict")
        rows.append({"order": rule.order, "enabled": False, "state": "needs_review" if issues else "can_review_as_new",
                     "path_count": path_count, "filename_count": len(rule.matches) - path_count,
                     "target_id": rule.target, "target_state": target,
                     "restore_id": rule.restore_plan if rule.restore == "plan" else None,
                     "restore_state": restore, "issues": issues,
                     **({"condition": {"app_match": rule.condition.app_match,
                                       "power": rule.condition.power}} if rule.condition is not None else {})})
    ready = sum(row["state"] == "can_review_as_new" for row in rows)
    return {"status": "preview_ready", "read_only": True, "persisted": False, "activation_available": False,
            "format_version": VERSION, "scope": backup.scope, "rule_count": len(rows), "can_review_count": ready,
            "needs_review_count": len(rows) - ready, "inventory_verified": verified_plan_ids is not None,
            "local_drafts_verified": known_local, "interval_conflict": interval_conflict,
            "capacity_conflict": capacity_conflict, "rows": rows}


def conditional_rule_copy(backup, order, verified_plan_ids, *, reviewed_plan_replacements=None):
    """Return the exact typed, stopped filename rule, never a legacy editor."""
    rule = next((rule for rule in backup.book.rules if rule.order == order), None)
    if rule is not None and reviewed_plan_replacements is not None:
        rule = replace(rule, target=reviewed_plan_replacements.get("target", rule.target),
                       restore_plan=reviewed_plan_replacements.get("restore_plan", rule.restore_plan))
    if (rule is None or rule.enabled or rule.condition is None or not rule.matches
            or any(match.path is not None or match.binding is not None for match in rule.matches)
            or any(char in rule.name for char in "\\/:") or not verified_plan_ids
            or rule.target not in verified_plan_ids
            or (rule.restore == "previous" and rule.restore_plan is not None)
            or (rule.restore == "plan" and rule.restore_plan not in verified_plan_ids)):
        return None
    return rule


def path_rule_copy(backup, order, verified_plan_ids, *, reviewed_plan_replacements=None):
    """Keep a complete backup's literal path matches, without local identity."""
    rule = next((rule for rule in backup.book.rules if rule.order == order), None)
    if rule is not None and reviewed_plan_replacements is not None:
        rule = replace(rule, target=reviewed_plan_replacements.get("target", rule.target),
                       restore_plan=reviewed_plan_replacements.get("restore_plan", rule.restore_plan))
    if (backup.scope != "complete" or order not in backup.literal_path_orders or rule is None or rule.enabled
            or not any(match.path is not None for match in rule.matches)
            or any(match.binding is not None for match in rule.matches)
            or not verified_plan_ids or rule.target not in verified_plan_ids
            or (rule.restore == "previous" and rule.restore_plan is not None)
            or (rule.restore == "plan" and rule.restore_plan not in verified_plan_ids)):
        return None
    # Never abbreviate untrusted path text in the native confirmation. Bound
    # this ordinary dialog to a readable amount and reject invisible controls.
    literals = (rule.name, *(match.path if match.path is not None else match.name for match in rule.matches))
    if (len(rule.matches) > 8 or sum(map(len, literals)) > 600
            or any(unicodedata.category(char).startswith("C") or unicodedata.category(char) in ("Zl", "Zp")
                   for value in literals for char in value)):
        return None
    return rule


def single_editor_draft(backup, order, verified_plan_ids, *, reviewed_plan_replacements=None):
    """Project an exact stopped copy, allowing only explicitly reviewed plan changes."""
    rule = next((rule for rule in backup.book.rules if rule.order == order), None)
    if rule is not None and reviewed_plan_replacements is not None:
        rule = replace(rule, target=reviewed_plan_replacements.get("target", rule.target),
                       restore_plan=reviewed_plan_replacements.get("restore_plan", rule.restore_plan))
    if (rule is None or rule.enabled or rule.condition is not None or not rule.matches
            or any(match.path is not None for match in rule.matches)
            or any(char in rule.name for char in "\\/:") or verified_plan_ids is None
            or rule.target not in verified_plan_ids
            or (rule.restore_plan is not None and rule.restore_plan not in verified_plan_ids)):
        return None
    candidate = {"Enabled": False, "Processes": [match.name for match in rule.matches],
                 "TargetPlan": rule.target, "Restore": rule.restore, "RestorePlan": rule.restore_plan,
                 "CooldownSeconds": rule.cooldown, "IntervalSeconds": backup.book.interval_seconds}
    try:
        config = validate_autoswitch(candidate)
        projected = migrate_legacy(config, rule.id).rules[0]
    except (TypeError, ValueError):
        return None
    if config != candidate or projected != replace(rule, name=projected.name, order=projected.order):
        return None
    return {"draft_name": rule.name, "draft": config}
