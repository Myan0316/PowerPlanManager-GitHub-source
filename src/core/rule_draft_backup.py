"""Format independent disabled rule drafts for a deliberate local backup."""
from dataclasses import dataclass, field, replace
import json

from core.rule_book import RuleBook, to_object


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
                   "drafts": to_object(RuleBook(book.interval_seconds, chosen))}
        data = (json.dumps(wrapper, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("草稿备份超过大小限制。")
    return PreparedBackup(complete, len(chosen), hidden, paths, filenames, data)
