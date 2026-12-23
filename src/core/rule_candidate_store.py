"""Create one inactive rule candidate in a separate app-owned file.

This store has no update, delete, activation, or mode-selection operation.
Publish only fully written bytes, and never replace a staged candidate.
"""
from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile

from core.app_settings import MAX_BYTES
from core.rule_book import RuleBook, parse_book, to_object

FILENAME = "staged-auto-rules.json"
_VERSION = 1
_STATE = "staged_disabled"
_FIELDS = {"version", "state", "book"}


def _canonical_candidate(book):
    if type(book) is not RuleBook:
        raise ValueError("待保存规则草稿无法核对。")
    try:
        parsed = parse_book(to_object(book))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("待保存规则草稿无法核对。") from error
    if not parsed.rules or any(rule.enabled for rule in parsed.rules):
        raise ValueError("只能暂存非空且全部停用的规则草稿。")
    return parsed


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("待用规则含重复字段。")
    return value


def _ordinary_file(info):
    return (stat.S_ISREG(info.st_mode) and
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


class RuleCandidateStore:
    """Operate only on the trusted app's dedicated candidate filename."""

    def __init__(self, path):
        self.path = Path(path)
        if self.path.name != FILENAME:
            raise ValueError("仅能访问独立的待用规则文件。")

    def read(self):
        """Return a SHA-256 revision and canonical book, or (None, None).

        Unknown versions, malformed files and reparse points are not absence
        and are never modified. Callers must not silently install or enable a
        candidate from the returned data.
        """
        try:
            before = self.path.lstat()
        except FileNotFoundError:
            return None, None
        if not _ordinary_file(before) or before.st_size > MAX_BYTES:
            raise ValueError("待用规则不是普通文件或超过大小限制，原文件已保留。")

        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            # If a noncooperating writer substitutes a FIFO after lstat, do
            # not block waiting for its writer before checking its type.
            flags |= getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(self.path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not _ordinary_file(opened) or not os.path.samestat(before, opened):
                    raise ValueError("待用规则读取期间被替换。")
                value = stream.read(MAX_BYTES + 1)
                after_read = os.fstat(stream.fileno())
            after = self.path.lstat()
            if (len(value) > MAX_BYTES or len(value) != opened.st_size or not _ordinary_file(after)
                    or not os.path.samestat(opened, after)
                    or opened.st_size != after_read.st_size or opened.st_mtime_ns != after_read.st_mtime_ns
                    or after_read.st_size != after.st_size or after_read.st_mtime_ns != after.st_mtime_ns):
                raise ValueError("待用规则达到读取限制或在读取期间变化。")
            data = json.loads(value.decode("utf-8"), object_pairs_hook=_unique)
            if (type(data) is not dict or set(data) != _FIELDS or type(data["version"]) is not int
                    or data["version"] != _VERSION or data["state"] != _STATE):
                raise ValueError("待用规则状态或版本不受支持。")
            book = _canonical_candidate(parse_book(data["book"]))
        except (OSError, ValueError, RecursionError) as error:
            raise ValueError("待用规则无法核对，原文件已保留。") from error
        return sha256(value).hexdigest(), book

    def create(self, book):
        """Publish exactly once; an existing candidate wins any race.

        The same-directory hard link publishes whole bytes without ever
        overwriting the name. A filesystem without hard-link support fails
        closed; there is deliberately no fallback to a replacing rename.
        """
        parsed = _canonical_candidate(book)
        value = (json.dumps({"version": _VERSION, "state": _STATE, "book": to_object(parsed)},
                            ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(value) > MAX_BYTES:
            raise ValueError("待用规则超过大小限制。")
        try:
            self.path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("待用规则文件已存在，未覆盖。")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=f".{FILENAME}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(name, self.path)
            except FileExistsError as error:
                raise ValueError("另一操作已创建待用规则文件，未覆盖。") from error
        finally:
            # Never unlink the public name, including after an uncertain
            # failure. Removing only the private link cannot undo publication.
            with suppress(OSError):
                Path(name).unlink(missing_ok=True)
        return sha256(value).hexdigest(), parsed
