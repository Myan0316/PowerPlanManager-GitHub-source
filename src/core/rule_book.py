"""Versioned rule drafts. Loading/migrating this document never enables automation."""

from dataclasses import dataclass, replace
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import unicodedata
from uuid import uuid4

from core.app_settings import MAX_BYTES, MAX_PROCESSES, validate_autoswitch
from core.rule_preview import Match, Rule
from core.validation import resolve_guid

VERSION = 1
MAX_RULES = 32
_BOOK_FIELDS = {"version", "interval_seconds", "rules"}
_RULE_FIELDS = {"id", "name", "enabled", "order", "matches", "target", "restore", "restore_plan", "cooldown"}


@dataclass(frozen=True)
class RuleBook:
    interval_seconds: int
    rules: tuple[Rule, ...]


def _integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}须为 {low} 至 {high} 之间的整数。")
    return value


def _guid(value, label, optional=False):
    if optional and value is None:
        return None
    try:
        return resolve_guid(value)
    except ValueError:
        raise ValueError(f"{label}的标识无效。") from None


def _parse_rule(row):
    if type(row) is not dict or set(row) != _RULE_FIELDS:
        raise ValueError("规则字段不完整或含未知字段。")
    name = row["name"]
    if (type(name) is not str or not name.strip() or len(name) > 64
            or any(unicodedata.category(char).startswith("C") for char in name)):
        raise ValueError("规则名称须为 1 到 64 个可见字符。")
    enabled, raw = row["enabled"], row["matches"]
    if type(enabled) is not bool or type(raw) is not list or len(raw) > MAX_PROCESSES:
        raise ValueError("启用状态或应用列表无效。")
    matches = []
    for match in raw:
        if type(match) is not dict or set(match) != {"kind", "value"}:
            raise ValueError("匹配项只接受 kind 与 value。")
        if match["kind"] == "name":
            matches.append(Match.filename(match["value"]))
        elif match["kind"] == "path":
            matches.append(Match.exact(match["value"]))
        else:
            raise ValueError("匹配方式无效。")
    if len(set(matches)) != len(matches):
        raise ValueError("规则含重复匹配。")
    target = _guid(row["target"], "目标计划", optional=True)
    restore_plan = _guid(row["restore_plan"], "恢复计划", optional=True)
    restore = row["restore"]
    if restore not in ("previous", "plan"):
        raise ValueError("恢复方式无效。")
    if enabled and (not matches or target is None or (restore == "plan" and restore_plan is None)):
        raise ValueError("启用规则需填写应用、目标和必要的恢复计划。")
    return Rule(_guid(row["id"], "规则"), name.strip(), enabled, _integer(row["order"], 1, MAX_RULES, "排序"),
                tuple(matches), target, restore, restore_plan, _integer(row["cooldown"], 3, 120, "冷却秒数"))


def parse_book(data):
    if type(data) is not dict or set(data) != _BOOK_FIELDS or type(data["version"]) is not int or data["version"] != VERSION:
        raise ValueError("无法读取此版本的规则草稿。")
    raw = data["rules"]
    if type(raw) is not list or len(raw) > MAX_RULES:
        raise ValueError("规则数量超过限制或格式无效。")
    rules = tuple(sorted((_parse_rule(row) for row in raw), key=lambda row: row.order))
    if len({row.order for row in rules}) != len(rules) or len({row.id for row in rules}) != len(rules):
        raise ValueError("规则排序和标识不得重复。")
    return RuleBook(_integer(data["interval_seconds"], 3, 5, "扫描秒数"), rules)


def to_object(book):
    return {"version": VERSION, "interval_seconds": book.interval_seconds, "rules": [
        {"id": row.id, "name": row.name, "enabled": row.enabled, "order": row.order,
         "matches": [{"kind": "path", "value": match.path} if match.path is not None
                     else {"kind": "name", "value": match.name} for match in row.matches],
         "target": row.target, "restore": row.restore, "restore_plan": row.restore_plan,
         "cooldown": row.cooldown} for row in book.rules]}


def draft_book_view(raw, book):
    """An opaque revision for edits, based on the exact document just read."""
    return {**to_object(book), "revision": None if raw is None else sha256(raw).hexdigest()}


def move_draft(book, rule_id, direction):
    """Swap adjacent ranks without changing either draft's meaning."""
    if type(direction) is not str or direction not in ("up", "down"):
        raise ValueError("只支持将草稿上移或下移一位。")
    rule_id = _guid(rule_id, "规则")
    if any(rule.enabled for rule in book.rules):
        raise ValueError("只能调整全部停用的规则草稿。")
    ordered = sorted(book.rules, key=lambda rule: rule.order)
    index = next((i for i, rule in enumerate(ordered) if rule.id == rule_id), None)
    if index is None:
        raise ValueError("找不到这份规则草稿，请重新查看。")
    neighbor = index + (-1 if direction == "up" else 1)
    if not 0 <= neighbor < len(ordered):
        raise ValueError("草稿已在列表边界，不能再移动。")
    selected, adjacent = ordered[index], ordered[neighbor]
    ordered[index], ordered[neighbor] = replace(adjacent, order=selected.order), replace(selected, order=adjacent.order)
    return RuleBook(book.interval_seconds, tuple(ordered))


def migrate_legacy(legacy, identifier):
    """Preview an exact legacy equivalent as a draft; do not change legacy config."""
    old = validate_autoswitch(legacy)
    return parse_book({"version": VERSION, "interval_seconds": old["IntervalSeconds"], "rules": [
        {"id": identifier, "name": "原有规则", "enabled": old["Enabled"], "order": 1,
         "matches": [{"kind": "name", "value": name} for name in old["Processes"]],
         "target": old["TargetPlan"], "restore": old["Restore"], "restore_plan": old["RestorePlan"],
         "cooldown": old["CooldownSeconds"]}]})


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("规则草稿含重复字段。")
    return result


def _read(path):
    try:
        with path.open("rb") as stream:
            value = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None, RuleBook(4, ())
    if len(value) > MAX_BYTES:
        raise ValueError("规则草稿超过大小限制。")
    try:
        parsed = parse_book(json.loads(value.decode("utf-8"), object_pairs_hook=_unique))
        if any(rule.enabled for rule in parsed.rules):
            raise ValueError("草稿文件不得包含启用规则。")
    except (ValueError, RecursionError) as error:
        raise ValueError("规则草稿无法核对，原文件已保留。") from error
    return value, parsed


@contextmanager
def _writer_lock(path):
    # Cooperating app instances use one stable lock file. The OS releases
    # the lock if its owner exits; do not unlink and recreate the lock file.
    with path.open("a+b") as lock:
        try:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("规则草稿正在保存，请刷新后重试。") from error
        yield


class DraftRuleStore:
    """Persist app-owned drafts only. Compare with the last-read document."""

    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        return _read(self.path)

    def save(self, book, *, expected):
        book = parse_book(to_object(book))
        if any(rule.enabled for rule in book.rules):
            raise ValueError("只能保存停用的独立规则草稿。")
        value = (json.dumps(to_object(book), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(value) > MAX_BYTES:
            raise ValueError("规则草稿超过大小限制。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _writer_lock(self.path.with_name(f".{self.path.name}.lock")):
            current, _ = _read(self.path)
            if current != expected:
                raise ValueError("规则草稿已被修改，请重新读取后再保存。")
            if current == value:
                return current, book
            tmp = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
            try:
                with tmp.open("xb") as stream:
                    stream.write(value)
                    stream.flush()
                    os.fsync(stream.fileno())
                if _read(self.path)[0] != expected:
                    raise ValueError("规则草稿已被修改，请重新读取后再保存。")
                if expected is None:
                    # Never overwrite the file if another writer creates it
                    # between our absent-file check and the final publish.
                    os.link(tmp, self.path)
                else:
                    os.replace(tmp, self.path)
            finally:
                tmp.unlink(missing_ok=True)
            return value, book
