"""Fail-closed native plan inventory and raw setting-unit evidence."""

import re

from core.assistant.read_queries import PlanInventory, _local_inventory
from core.common.validation import GUID_TEXT, resolve_guid
from core.power import settings
from core.power.read_power_settings import CATALOG

_MAX_PLANS = 128
_UNIT_SPELLINGS = {"%": frozenset(("%", "percent", "百分比")), "s": frozenset(("second", "seconds", "秒"))}
_HEADING_LABEL = r"\s*(?:Power Scheme|电源方案|电源计划)\s+GUID"
_HEADING_PREFIX = re.compile(_HEADING_LABEL, re.I)
_HEADING = re.compile(rf"{_HEADING_LABEL}\s*[:：]\s*({GUID_TEXT})(?:\s+\([^\r\n]*\))?\s*", re.I)


class NativePlanEvidenceError(ValueError):
    """A fixed local status, never command output or a path."""


def inventory(*, read=_local_inventory):
    checked = read()
    if (type(checked) is not PlanInventory or checked.complete is not True
            or type(checked.rows) is not tuple or not 1 <= len(checked.rows) <= _MAX_PLANS):
        raise NativePlanEvidenceError("inventory_unverified")
    result = {}
    for row in checked.rows:
        identifier = resolve_guid(row["id"])
        name, active = row["name"], row["active"]
        if identifier in result or type(active) is not bool or type(name) is not str or not name.strip():
            raise NativePlanEvidenceError("inventory_unverified")
        result[identifier] = name, active
    if sum(active for _, active in result.values()) != 1:
        raise NativePlanEvidenceError("inventory_unverified")
    return result


def raw_units(output, target):
    if type(output) is not str or len(output) > 1024 * 1024:
        raise NativePlanEvidenceError("parameters_unavailable")
    heading_seen, units = False, {}
    group, key = None, None
    for line in output.splitlines():
        if not line.strip():
            continue
        if not heading_seen:
            heading = _HEADING.fullmatch(line)
            if not heading or heading[1].lower() != target:
                raise NativePlanEvidenceError("parameters_unavailable")
            heading_seen = True
            continue
        if _HEADING_PREFIX.match(line):
            # Do not silently skip a second heading merely because it is
            # malformed, or accept a prefix of a longer GUID-looking value.
            raise NativePlanEvidenceError("parameters_unavailable")
        if (match := settings.GROUP_LINE.match(line)):
            group, key = match[1].lower(), None
        elif (match := settings.SETTING_LINE.match(line)):
            key = (group, match[1].lower())
        elif key in CATALOG and (match := settings.UNIT_LINE.match(line)):
            units.setdefault(key, []).append(match[1].strip().casefold())
    if not heading_seen:
        raise NativePlanEvidenceError("parameters_unavailable")
    return units


def unit_matches(observed, unit):
    """One known native spelling, or the expected dimensionless enum."""
    return (observed in ([], [""]) if unit is None
            else len(observed) == 1 and observed[0] in _UNIT_SPELLINGS[unit])
