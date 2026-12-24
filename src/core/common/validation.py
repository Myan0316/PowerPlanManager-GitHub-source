"""Shared validation for identifiers, names and powercfg numbers."""

import re
from uuid import UUID

GUID_TEXT = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
GUID_PATTERN = re.compile(rf"^{GUID_TEXT}$", re.I)
UINT32_MAX = 0xFFFFFFFF


def resolve_guid(value):
    """Return a lowercase, non-empty GUID string or raise a user-facing error."""
    if not isinstance(value, str) or not GUID_PATTERN.fullmatch(value):
        raise ValueError("电源计划或设置 GUID 无效。请刷新后重新选择。")
    parsed = UUID(value)
    if parsed.int == 0:
        raise ValueError("电源计划或设置 GUID 无效。请刷新后重新选择。")
    return str(parsed)


def validate_plan_name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("名称须为 1 至 128 个字符，且不能含换行或控制字符。")
    if len(value) > 128 or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("名称须为 1 至 128 个字符，且不能含换行或控制字符。")
    return value


def parse_powercfg_number(value):
    """Parse powercfg's decimal or 0x-prefixed uint32 text; return None if unknown."""
    if value is None:
        return None
    text = str(value).strip()
    if re.fullmatch(r"0x[0-9a-f]{1,8}", text, re.I):
        number = int(text[2:], 16)
    elif re.fullmatch(r"[0-9]+", text):
        number = int(text, 10)
    else:
        return None
    return number if 0 <= number <= UINT32_MAX else None


def parse_input_number(value):
    """Parse an AC/DC value from the frontend. Only plain decimal uint32 is accepted."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= UINT32_MAX else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        number = int(value, 10)
        return number if 0 <= number <= UINT32_MAX else None
    return None
