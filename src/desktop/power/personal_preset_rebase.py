"""Review one explicitly selected local replacement for a missing draft base.

Only a fresh inactive draft can be returned. No Windows or preset-store
writer, path supplied by the renderer, or external API is used here.
"""

from dataclasses import dataclass, field
import json
import re
from threading import Lock, Timer
from time import monotonic
from uuid import uuid4

from core.power import settings
from core.power.preset_draft import _within, parse_draft, preview_draft
from core.power.read_power_settings import CATALOG, project
from core.assistant.read_queries import PlanInventory, _local_inventory
from core.common.validation import GUID_TEXT, resolve_guid

_TTL = 120
_MAX_PLANS = 128
_PROCESSORS = frozenset(key for key, (_, _, unit, _) in CATALOG.items() if unit == "%")
_UNIT_SPELLINGS = {"%": frozenset(("%", "percent", "百分比")), "s": frozenset(("second", "seconds", "秒"))}
_HEADING_LABEL = r"\s*(?:Power Scheme|电源方案|电源计划)\s+GUID"
_HEADING_PREFIX = re.compile(_HEADING_LABEL, re.I)
_HEADING = re.compile(rf"{_HEADING_LABEL}\s*[:：]\s*({GUID_TEXT})(?:\s+\([^\r\n]*\))?\s*", re.I)


class RebaseError(ValueError):
    """A fixed local status, never command output or a path."""


def inventory(*, read=_local_inventory):
    checked = read()
    if (type(checked) is not PlanInventory or checked.complete is not True
            or type(checked.rows) is not tuple or not 1 <= len(checked.rows) <= _MAX_PLANS):
        raise RebaseError("inventory_unverified")
    result = {}
    for row in checked.rows:
        identifier = resolve_guid(row["id"])
        name, active = row["name"], row["active"]
        if identifier in result or type(active) is not bool or type(name) is not str or not name.strip():
            raise RebaseError("inventory_unverified")
        result[identifier] = name, active
    if sum(active for _, active in result.values()) != 1:
        raise RebaseError("inventory_unverified")
    return result


def choices(found):
    def label(name):
        # OS-local display only: don't export path-like names, addresses or
        # control text. The precise GUID remains available for disambiguation.
        return (name if len(name) <= 128 and all(c.isprintable() and c not in ":/\\@" for c in name)
                else "本机电源计划（名称未显示）")
    return [{"id": identifier, "label": label(name), "active": active}
            for identifier, (name, active) in sorted(found.items())]


def _raw_units(output, target):
    if type(output) is not str or len(output) > 1024 * 1024:
        raise RebaseError("parameters_unavailable")
    heading_seen, units = False, {}
    group, key = None, None
    for line in output.splitlines():
        if not line.strip():
            continue
        if not heading_seen:
            heading = _HEADING.fullmatch(line)
            if not heading or heading[1].lower() != target:
                raise RebaseError("parameters_unavailable")
            heading_seen = True
            continue
        if _HEADING_PREFIX.match(line):
            # Do not silently skip a second heading merely because it is
            # malformed, or accept a prefix of a longer GUID-looking value.
            raise RebaseError("parameters_unavailable")
        if (match := settings.GROUP_LINE.match(line)):
            group, key = match[1].lower(), None
        elif (match := settings.SETTING_LINE.match(line)):
            key = (group, match[1].lower())
        elif key in CATALOG and (match := settings.UNIT_LINE.match(line)):
            units.setdefault(key, []).append(match[1].strip().casefold())
    if not heading_seen:
        raise RebaseError("parameters_unavailable")
    return units


@dataclass(frozen=True)
class Review:
    report: dict
    draft: dict = field(repr=False)
    binding: tuple = field(repr=False)


def review(draft, original_inventory, target, *, read_inventory=inventory, read_settings=settings.snapshot):
    """Check both supply values and native units/domain for every required row."""
    original = draft["plan_id"]
    # Do not fall back to matching names, read unknown plans, or silently pick
    # a base based on the active-plan flag.
    if (target not in original_inventory or target == original
            or read_inventory() != original_inventory or original in original_inventory):
        raise RebaseError("inventory_changed")
    snapshot = read_settings(target, True)
    if read_inventory() != original_inventory:
        raise RebaseError("inventory_changed")
    if (type(snapshot) is not dict or snapshot.get("PlanId") != target or snapshot.get("SettingsError") != ""
            or type(snapshot.get("Settings")) is not list or not snapshot["Settings"]):
        raise RebaseError("parameters_unavailable")
    units = _raw_units(snapshot.get("RawOutput"), target)
    projected = project(snapshot["Settings"])
    if projected is None:
        raise RebaseError("parameters_unavailable")
    available = {(row["group_id"], row["setting_id"]): row for row in projected[0]}
    proposed = {**draft, "plan_id": target}
    _, side, changes = parse_draft(json.dumps(proposed))
    required = set(changes)
    if required & _PROCESSORS:
        required |= _PROCESSORS

    def checked(key):
        row = available.get(key)
        unit = CATALOG[key][2]
        observed = units.get(key, [])
        # No conversions: verify the raw setting declares this unit, or
        # represents the expected dimensionless enum with no range unit.
        valid_unit = (observed in ([], [""]) if unit is None
                      else len(observed) == 1 and observed[0] in _UNIT_SPELLINGS[unit])
        return row if row and row["value_status"] == "available" and valid_unit else None

    rows, issues, binding = [], [], []
    for key in sorted(required):
        if (row := checked(key)) is not None:
            binding.append((key, tuple(units.get(key, [])), row["ac_value"], row["dc_value"], row["allowed_values"]))
        elif key not in changes:
            issues.append("无法核对处理器上下限所需的另一项参数、单位或交流/直流现值。")

    for key, value in changes.items():
        row = checked(key)
        name, _, unit, _ = CATALOG[key]
        current = row[side + "_value"] if row else None
        if row is None:
            state = "unverified"
        elif not _within(value, row["allowed_values"]):
            state = "out_of_domain"
        else:
            state = "same" if current == value else "difference"
        rows.append({"name": name, "before": current, "after": value, "unit": unit, "state": state})
        if state in ("unverified", "out_of_domain"):
            issues.append("有参数无法核对或超出新基底的范围。不会换算、钳制或跳过其中任何一项。")
    if not issues:
        preview = preview_draft(json.dumps(proposed), lambda _: {
            "status": "available", "reason": None, "plan_id": target, "observed_at_ms": None,
            "settings": [row for key in required if (row := checked(key)) is not None],
        })
        if preview["status"] != "preview_only":
            issues.extend(preview["issues"])

    return Review({"status": "review_blocked" if issues else "review_ready",
                   "source_id": original, "target_id": target, "supply": side, "rows": rows,
                   "issues": list(dict.fromkeys(issues))}, proposed, tuple(binding))


@dataclass
class _Round:
    epoch: int
    ticket: str
    deadline: float
    path: object = field(repr=False)
    source: object = field(repr=False)
    draft: dict = field(repr=False)
    plans: dict = field(repr=False)
    preview: Review | None = field(default=None, repr=False)
    phase: str = "select"
    timer: object = field(default=None, repr=False)


class RebaseSession:
    """At most one native picker selection and one use of each numbered stage."""

    def __init__(self, clock=monotonic, make_timer=Timer):
        self._clock, self._make_timer = clock, make_timer
        self._lock, self._current = Lock(), None

    def _drop(self):
        previous, self._current = self._current, None
        if previous and previous.timer:
            previous.timer.cancel()

    def clear(self, ticket=None):
        with self._lock:
            if ticket is None or (self._current and self._current.ticket == ticket):
                self._drop()

    def offer(self, epoch, path, source, draft, plans):
        with self._lock:
            self._drop()
            ticket = uuid4().hex
            current = _Round(epoch, ticket, self._clock() + _TTL, path, source, draft, plans)
            timer = self._make_timer(_TTL, self.clear, args=(ticket,))
            timer.daemon = True
            current.timer = timer
            self._current = current
            try:
                timer.start()
            except (OSError, RuntimeError, ValueError):
                self._drop()
                raise RebaseError("unavailable") from None
        return {"status": "base_missing_rebase", "ticket": ticket, "source_id": draft["plan_id"],
                "supply": draft["supply"], "plans": choices(plans)}

    def _request(self, epoch, ticket):
        current = self._current
        if (not current or type(ticket) is not str or current.ticket != ticket or epoch != current.epoch):
            raise RebaseError("review_stale")
        if self._clock() >= current.deadline:
            self._drop()
            raise RebaseError("review_stale")
        return current

    def claim(self, epoch, ticket, phase):
        with self._lock:
            current = self._request(epoch, ticket)
            if current.phase != phase:
                raise RebaseError("review_stale")
            current.phase = "checking_" + phase
            return current

    def check(self, current):
        with self._lock:
            if self._request(current.epoch, current.ticket) is not current:
                raise RebaseError("review_stale")

    def reviewed(self, current, result):
        with self._lock:
            if self._request(current.epoch, current.ticket) is not current or current.phase != "checking_select":
                raise RebaseError("review_stale")
            if result.report["status"] == "review_ready":
                current.preview, current.phase = result, "load"
            else:
                self._drop()
        return result.report

    def loaded(self, current, result):
        with self._lock:
            if self._request(current.epoch, current.ticket) is not current:
                raise RebaseError("review_stale")
            if current.phase != "checking_load" or current.preview != result:
                self._drop()
                raise RebaseError("review_stale")
            self._drop()
        return {"status": "draft_only", "draft": result.draft}
