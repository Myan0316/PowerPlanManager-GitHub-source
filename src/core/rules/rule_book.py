"""Versioned rule drafts. Loading/migrating this document never enables automation."""

from dataclasses import dataclass, replace
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import unicodedata
from uuid import uuid4

from core.common.app_settings import MAX_BYTES, MAX_PROCESSES, validate_autoswitch
from core.rules.rule_conditions import parse_condition
from core.rules.rule_preview import Match, Rule
from core.common.validation import resolve_guid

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
    if type(row) is not dict or set(row) not in (_RULE_FIELDS, _RULE_FIELDS | {"condition"}):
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
        if type(match) is not dict or set(match) not in ({"kind", "value"}, {"kind", "value", "binding"}):
            raise ValueError("匹配项只接受 kind 与 value。")
        if match["kind"] == "name" and "binding" not in match:
            matches.append(Match.filename(match["value"]))
        elif match["kind"] == "path":
            if "binding" in match:
                binding = match["binding"]
                if type(binding) is not dict or binding.keys() != {"spelling", "fingerprint"}:
                    raise ValueError("完整路径的本机绑定字段无效。")
                matches.append(Match.bound(match["value"], binding["spelling"], binding["fingerprint"]))
            else:
                matches.append(Match.exact(match["value"]))
        else:
            raise ValueError("匹配方式无效。")
    if len({(match.name, match.path) for match in matches}) != len(matches):
        raise ValueError("规则含重复匹配。")
    target = _guid(row["target"], "目标计划", optional=True)
    restore_plan = _guid(row["restore_plan"], "恢复计划", optional=True)
    restore = row["restore"]
    if restore not in ("previous", "plan"):
        raise ValueError("恢复方式无效。")
    if enabled and (not matches or target is None or (restore == "plan" and restore_plan is None)):
        raise ValueError("启用规则需填写应用、目标和必要的恢复计划。")
    return Rule(_guid(row["id"], "规则"), name.strip(), enabled, _integer(row["order"], 1, MAX_RULES, "排序"),
                tuple(matches), target, restore, restore_plan, _integer(row["cooldown"], 3, 120, "冷却秒数"),
                parse_condition(row["condition"]) if "condition" in row else None)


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


def to_object(book, *, public=False, portable=False):
    def serialized(match):
        if match.path is None:
            return {"kind": "name", "value": match.name}
        value = {"kind": "path", "value": match.path}
        if match.binding is not None and not portable:
            if public:
                value["bound"] = True
            else:
                value["binding"] = {"spelling": match.binding[0], "fingerprint": match.binding[1]}
        return value

    return {"version": VERSION, "interval_seconds": book.interval_seconds, "rules": [
        {"id": row.id, "name": row.name, "enabled": row.enabled, "order": row.order,
         "matches": [serialized(match) for match in row.matches],
         "target": row.target, "restore": row.restore, "restore_plan": row.restore_plan,
         "cooldown": row.cooldown,
         **({"condition": {"app_match": row.condition.app_match, "power": row.condition.power}}
            if row.condition is not None else {})} for row in book.rules]}


def draft_book_view(raw, book):
    """An opaque revision for edits, based on the exact document just read."""
    return {**to_object(book, public=True), "revision": None if raw is None else sha256(raw).hexdigest()}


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
         "cooldown": old["CooldownSeconds"],
         **({"condition": {"app_match": "running", "power": old["Supply"]}} if "Supply" in old else {})}]})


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


def _claim_lock(lock):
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


@contextmanager
def _writer_lock(path):
    # Cooperating app instances use one stable lock file. The OS releases
    # the lock if its owner exits; do not unlink and recreate the lock file.
    with path.open("a+b") as lock:
        _claim_lock(lock)
        yield


class MigrationAppendError(ValueError):
    """A known rejection before publication of an independent imported rule."""


class DraftScratchCleanupUnconfirmed(OSError):
    """Scratch ownership or cleanup could not be confirmed."""


def _write_reviewed_value(path, value, expected, *, publish_guard=nullcontext, recheck=None,
                          stale_error=None, read_current=None):
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    parent_id = path.parent.stat(follow_symlinks=False)
    if (not stat.S_ISDIR(parent_id.st_mode) or parent_id.st_ino == 0
            or getattr(parent_id, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("无法核对草稿文件夹。")
    owned = None
    # Leave a competing entry untouched if exclusive creation fails.
    stream = tmp.open("xb")
    replaced = False

    def same_scratch():
        parent = path.parent.stat(follow_symlinks=False)
        found = tmp.stat(follow_symlinks=False)
        return (owned is not None and owned.st_ino != 0
                and stat.S_ISDIR(parent.st_mode) and stat.S_ISREG(found.st_mode)
                and not any(getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            for entry in (parent, found))
                and os.path.samestat(parent_id, parent) and os.path.samestat(owned, found))

    try:
        with stream:
            owned = os.fstat(stream.fileno())
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        if recheck is not None:
            recheck()
        if (_read(path)[0] if read_current is None else read_current()) != expected:
            raise (stale_error or ValueError("规则草稿已被修改，请重新读取后再保存。"))
        with publish_guard():
            if not same_scratch():
                raise DraftScratchCleanupUnconfirmed("草稿暂存状态无法核对。")
            if expected is None:
                # Never replace a newly created file outside the cooperative lock.
                os.link(tmp, path)
            else:
                os.replace(tmp, path)
                # The replace consumed our scratch name; never remove a new
                # file created at the same name after that publication.
                replaced = True
    finally:
        if not replaced:
            try:
                if not same_scratch():
                    raise OSError("scratch no longer verifies")
                tmp.unlink()
            except OSError as error:
                raise DraftScratchCleanupUnconfirmed("草稿暂存清理状态无法核对。") from error


def _append_existing_bytes(raw, records):
    """Insert at the root rules array end, retaining every original byte."""
    text = raw.decode("utf-8")
    decoder = json.JSONDecoder(object_pairs_hook=_unique)

    def skip(index):
        while index < len(text) and text[index] in " \t\r\n":
            index += 1
        return index

    cursor = skip(0) + 1  # The caller already parsed and validated this book.
    for _ in _BOOK_FIELDS:
        key, cursor = decoder.raw_decode(text, skip(cursor))
        value, end = decoder.raw_decode(text, skip(skip(cursor) + 1))
        if key == "rules":
            addition = ("," if value else "") + "\n" + ",\n".join(
                json.dumps(record, ensure_ascii=False) for record in records)
            return (text[:end - 1] + addition + text[end - 1:]).encode("utf-8")
        cursor = skip(end) + 1
    raise MigrationAppendError("drafts_unverified")


class DraftRuleStore:
    """Persist app-owned drafts only. Compare with the last-read document."""

    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        return _read(self.path)

    @contextmanager
    def review_guard(self):
        """Exclude cooperating saves when a lock exists, without creating one."""
        path = self.path.with_name(f".{self.path.name}.lock")
        try:
            handle = path.open("r+b")
        except FileNotFoundError:
            yield
            # A first cooperating writer could have created the lock during
            # this read. Do not claim a stable revision in that case.
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                raise MigrationAppendError("drafts_changed")
        else:
            with handle:
                _claim_lock(handle)
                yield

    def save(self, book, *, expected, publish_guard=nullcontext):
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
            _write_reviewed_value(self.path, value, expected, publish_guard=publish_guard)
            return value, book

    def append_migration(self, rule, interval, *, expected, original_id, recheck, publish_guard):
        return self.append_migrations((rule,), interval, expected=expected, original_ids=(original_id,),
                                      recheck=recheck, publish_guard=publish_guard)

    def append_migrations(self, rules, interval, *, expected, original_ids, recheck, publish_guard,
                          verify_published=False, allow_unbound_paths=False):
        """Append reviewed disabled rows; optionally independently read back the published book."""
        if (not rules or len(rules) != len(original_ids)
                or any(type(rule) is not Rule or rule.enabled or any(match.binding is not None for match in rule.matches)
                       for rule in rules)):
            raise MigrationAppendError("backup_rule_not_loadable")
        has_path = any(match.path is not None for rule in rules for match in rule.matches)
        if (has_path and not allow_unbound_paths
                or allow_unbound_paths and (not has_path or len(rules) != 1 or verify_published is not True)):
            raise MigrationAppendError("backup_rule_not_loadable")
        incoming_ids = {rule.id for rule in rules} | set(original_ids)
        if len(incoming_ids) != 2 * len(rules):
            raise MigrationAppendError("draft_id_conflict")
        names = {rule.name.casefold() for rule in rules}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _writer_lock(self.path.with_name(f".{self.path.name}.lock")):
            current, book = _read(self.path)
            if current != expected:
                raise MigrationAppendError("drafts_changed")
            if current is not None and book.interval_seconds != interval:
                raise MigrationAppendError("interval_conflict")
            if any(previous.id in incoming_ids for previous in book.rules):
                raise MigrationAppendError("draft_id_conflict")
            order = max((previous.order for previous in book.rules), default=0) + 1
            if order + len(rules) - 1 > MAX_RULES:
                raise MigrationAppendError("no_tail_rule_order")
            if len(names) != len(rules) or any(previous.name.casefold() in names for previous in book.rules):
                # Correctable only if all evidence remains fresh and no
                # publication or scratch creation has been attempted.
                recheck()
                if _read(self.path)[0] != expected:
                    raise MigrationAppendError("drafts_changed")
                with publish_guard():
                    raise MigrationAppendError("draft_name_conflict")
            tail = tuple(replace(rule, order=order + offset) for offset, rule in enumerate(rules))
            candidate = RuleBook(interval, (*book.rules, *tail))
            rows = to_object(RuleBook(interval, tail))["rules"]
            value = ((json.dumps(to_object(candidate), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                     if current is None else _append_existing_bytes(current, rows))
            if len(value) > MAX_BYTES:
                raise MigrationAppendError("drafts_too_large")
            if parse_book(json.loads(value.decode("utf-8"), object_pairs_hook=_unique)) != candidate:
                raise MigrationAppendError("drafts_unverified")
            _write_reviewed_value(self.path, value, expected, publish_guard=publish_guard, recheck=recheck,
                                  stale_error=MigrationAppendError("drafts_changed"))
            if verify_published:
                # Reopen the published target, not the staged bytes or the
                # in-memory candidate, while the cooperating writer lock is
                # still held. A failed read after publication is uncertain.
                try:
                    published, observed = _read(self.path)
                    if published != value or observed != candidate:
                        raise ValueError("published draft does not match")
                except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                    raise RuntimeError("draft_save_unconfirmed") from None
            return value, candidate
