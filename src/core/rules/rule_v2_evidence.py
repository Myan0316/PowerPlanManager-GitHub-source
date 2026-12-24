"""Strict syntax and byte identities for proposed v2 rule-history artifacts.

Parsed fields are local declarations, not evidence of ownership or a past
Windows result. This detached module reads no files, checks no registry,
and provides no eligibility decision, recovery action or writer.
"""

from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
import json
import re

from core.common.validation import resolve_guid


MAX_MARKER_BYTES = 512
MAX_JOURNAL_BYTES = 4096
_MARKER_FIELDS = {"version", "owner_id", "profile_binding"}
_JOURNAL_FIELDS = {"version", "owner_id", "instance", "state", "expected", "target", "observed"}


class InvalidV2Evidence(ValueError):
    """Unsupported, malformed or unavailable bytes; never implies absence."""


class JournalState(Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    RECONCILED = "reconciled"


@dataclass(frozen=True)
class MarkerDeclaration:
    revision: str = field(repr=False)
    owner_id: str = field(repr=False)
    profile_binding: str = field(repr=False)


@dataclass(frozen=True)
class JournalDeclaration:
    revision: str = field(repr=False)
    owner_id: str = field(repr=False)
    instance: str = field(repr=False)
    state: JournalState
    expected: str | None = field(repr=False)
    target: str | None = field(repr=False)
    observed: str | None = field(repr=False)

    @property
    def genesis(self):
        """Shape only; the independent anchor must bind the exact genesis."""
        return self.state is JournalState.RECONCILED and self.expected is None and self.target is None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidV2Evidence("Duplicate artifact fields.")
    return result


def _decode(raw, limit, fields):
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise InvalidV2Evidence("Artifact bytes are empty, unavailable or exceed the bound.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise InvalidV2Evidence("Artifact is not supported UTF-8 JSON.") from None
    if (type(data) is not dict or set(data) != fields
            or type(data["version"]) is not int or data["version"] != 2):
        raise InvalidV2Evidence("Unsupported artifact version or fields.")
    return data


def _hex(value, size):
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{" + str(size) + "}", value) is None:
        raise InvalidV2Evidence("Invalid artifact identifier.")
    return value


def _guid(value):
    if type(value) is str:
        try:
            if resolve_guid(value) == value:
                return value
        except ValueError:
            pass
    raise InvalidV2Evidence("Invalid canonical plan GUID.")


def parse_marker_bytes(raw: bytes) -> MarkerDeclaration:
    data = _decode(raw, MAX_MARKER_BYTES, _MARKER_FIELDS)
    return MarkerDeclaration(sha256(raw).hexdigest(), _hex(data["owner_id"], 32),
                             _hex(data["profile_binding"], 64))


def parse_journal_bytes(raw: bytes) -> JournalDeclaration:
    data = _decode(raw, MAX_JOURNAL_BYTES, _JOURNAL_FIELDS)
    owner_id, nonce = _hex(data["owner_id"], 32), _hex(data["instance"], 32)
    if type(data["state"]) is not str:
        raise InvalidV2Evidence("Unsupported journal state.")
    try:
        state = JournalState(data["state"])
    except ValueError:
        raise InvalidV2Evidence("Unsupported journal state.") from None
    expected, target, observed = (data[key] for key in ("expected", "target", "observed"))
    if not (state is JournalState.RECONCILED and expected is None and target is None):
        expected, target = _guid(expected), _guid(target)
        if expected == target:
            raise InvalidV2Evidence("An attempted journal transition must change the plan.")
    if state is JournalState.PENDING:
        if observed is not None:
            raise InvalidV2Evidence("A pending record cannot declare a read-back.")
    else:
        observed = _guid(observed)
        if state is JournalState.CONFIRMED and observed != target:
            raise InvalidV2Evidence("A confirmed record must declare its own target as observed.")
    return JournalDeclaration(sha256(raw).hexdigest(), owner_id, nonce, state, expected, target, observed)
