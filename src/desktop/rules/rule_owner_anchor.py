"""Unwired, read-only owner anchor for future desktop journal provenance.

This module does not enroll, arm, reconcile, or decide whether a caller
may write to Windows. The current desktop startup and GUI do not use it.
"""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from enum import Enum
import json
import re
from typing import Protocol


_ANCHOR_KEY = r"Software\PowerPlanManager\RuleJournalOwnershipV2"
_ANCHOR_VALUE = "Record"
_MAX_BYTES = 512
_KEY_QUERY_VALUE = 0x0001
_REG_OPTION_OPEN_LINK = 0x00000008
_REG_BINARY = 3
_ERROR_SUCCESS = 0
_ERROR_FILE_NOT_FOUND = 2
_ERROR_MORE_DATA = 234
# This predefined Win32 HKEY is a sign-extended 32-bit constant, not a
# handle the caller owns. Only the handle returned by RegOpenKeyExW closes.
_HKCU = wintypes.HKEY(-2147483647)


class AnchorStatus(Enum):
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    PRESENT = "present"


class Phase(Enum):
    PROVISIONING_UNARMED = "provisioning_unarmed"
    ENROLLED_UNARMED = "enrolled_unarmed"
    EVER_ELIGIBLE = "ever_eligible"


class ArtifactStatus(Enum):
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    UNVERIFIED = "unverified"
    INVALID = "invalid"
    BOUND = "bound"


class Disposition(Enum):
    # Legacy default is not proof of a new installation or multi-rule authority.
    LEGACY_DEFAULT = "legacy_default"
    ANCHOR_UNAVAILABLE = "anchor_unavailable"
    ANCHOR_INVALID = "anchor_invalid"
    ARTIFACT_UNAVAILABLE = "artifact_unavailable"
    UNOWNED_HISTORY = "unowned_history"
    PROFILE_UNVERIFIED = "profile_unverified"
    PROFILE_MISMATCH = "profile_mismatch"
    OWNERSHIP_CONFLICT = "ownership_conflict"
    PROVISIONING_INCOMPLETE = "provisioning_incomplete"
    OWNED_HISTORY_MISSING = "owned_history_missing"
    OWNED_UNARMED_GENESIS = "owned_unarmed_genesis"
    OWNED_HISTORY_REVIEW_REQUIRED = "owned_history_review_required"


@dataclass(frozen=True)
class _Record:
    phase: Phase
    owner_id: str = field(repr=False)
    profile_binding: str = field(repr=False)
    genesis_revision: str | None = field(repr=False)


@dataclass(frozen=True)
class AnchorRead:
    status: AnchorStatus
    _record: _Record | None = field(default=None, repr=False)


@dataclass(frozen=True)
class MarkerEvidence:
    """Snapshot from a future dedicated marker parser; not a renderer object."""

    status: ArtifactStatus
    owner_id: str | None = field(default=None, repr=False)
    profile_binding: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class JournalEvidence:
    """Snapshot from a future owned journal parser, not a legacy v1 record."""

    status: ArtifactStatus
    owner_id: str | None = field(default=None, repr=False)
    revision: str | None = field(default=None, repr=False)
    genesis: bool = False


class AnchorReadPort(Protocol):
    def read_value(self) -> bytes | None:
        """Return None only if the key was confirmed absent, not the value."""
        raise NotImplementedError


class _InvalidAnchor(ValueError):
    pass


def _advapi32():
    dll = ctypes.WinDLL("advapi32.dll", winmode=0x800)  # System32 only.
    dword_p = ctypes.POINTER(wintypes.DWORD)
    dll.RegOpenKeyExW.argtypes = [
        wintypes.HKEY, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(wintypes.HKEY),
    ]
    dll.RegOpenKeyExW.restype = wintypes.LONG
    dll.RegQueryValueExW.argtypes = [
        wintypes.HKEY, wintypes.LPCWSTR, dword_p, dword_p, wintypes.LPBYTE, dword_p,
    ]
    dll.RegQueryValueExW.restype = wintypes.LONG
    dll.RegCloseKey.argtypes = [wintypes.HKEY]
    dll.RegCloseKey.restype = wintypes.LONG
    return dll


class WindowsAnchorReadPort:
    """Open HKCU only to query one bounded REG_BINARY value; never create."""

    def __init__(self, *, library=None):
        self._library = library

    def read_value(self):
        dll = _advapi32() if self._library is None else self._library
        handle = wintypes.HKEY()
        result = dll.RegOpenKeyExW(
            _HKCU, _ANCHOR_KEY, _REG_OPTION_OPEN_LINK, _KEY_QUERY_VALUE, ctypes.byref(handle),
        )
        if result == _ERROR_FILE_NOT_FOUND:
            return None
        if result != _ERROR_SUCCESS or not handle.value:
            raise OSError("Owner anchor key could not be verified.")
        try:
            # The capacity is fixed before calling Windows. Do not ask Python
            # or Windows to allocate the untrusted registry value's length.
            buffer = (wintypes.BYTE * _MAX_BYTES)()
            size, kind = wintypes.DWORD(_MAX_BYTES), wintypes.DWORD()
            result = dll.RegQueryValueExW(
                handle, _ANCHOR_VALUE, None, ctypes.byref(kind), buffer, ctypes.byref(size),
            )
            if result in (_ERROR_FILE_NOT_FOUND, _ERROR_MORE_DATA):
                raise _InvalidAnchor("Existing owner anchor value is absent or oversized.")
            if result != _ERROR_SUCCESS:
                raise OSError("Owner anchor value could not be verified.")
            if kind.value != _REG_BINARY or not 0 < size.value <= _MAX_BYTES:
                raise _InvalidAnchor("Owner anchor value has an invalid type or size.")
            return bytes(buffer)[:size.value]
        finally:
            if dll.RegCloseKey(handle) != _ERROR_SUCCESS:
                raise OSError("Owner anchor query handle could not be closed.")


def _hex(value, size):
    return type(value) is str and re.fullmatch("[0-9a-f]{" + str(size) + "}", value) is not None


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise _InvalidAnchor("Duplicate owner anchor fields.")
    return values


def _valid_record(record):
    return (type(record) is _Record and type(record.phase) is Phase
            and _hex(record.owner_id, 32) and _hex(record.profile_binding, 64)
            and (record.genesis_revision is None if record.phase is Phase.PROVISIONING_UNARMED
                 else _hex(record.genesis_revision, 64)))


def read_anchor(port: AnchorReadPort) -> AnchorRead:
    """Parse strictly without exposing raw bytes or identifiers in diagnostics."""
    try:
        raw = port.read_value()
        if raw is None:
            return AnchorRead(AnchorStatus.MISSING)
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX_BYTES:
            return AnchorRead(AnchorStatus.INVALID)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (type(data) is not dict or set(data) != {
                "version", "phase", "owner_id", "profile_binding", "genesis_revision",
        } or type(data["version"]) is not int or data["version"] != 2):
            return AnchorRead(AnchorStatus.INVALID)
        record = _Record(Phase(data["phase"]), data["owner_id"], data["profile_binding"],
                         data["genesis_revision"])
        return (AnchorRead(AnchorStatus.PRESENT, record) if _valid_record(record)
                else AnchorRead(AnchorStatus.INVALID))
    except (ValueError, TypeError, RecursionError):
        return AnchorRead(AnchorStatus.INVALID)
    except (OSError, RuntimeError, AttributeError):
        return AnchorRead(AnchorStatus.UNAVAILABLE)


def _valid_artifacts(marker, journal):
    if (type(marker) is not MarkerEvidence or type(journal) is not JournalEvidence
            or type(marker.status) is not ArtifactStatus or type(journal.status) is not ArtifactStatus
            or type(journal.genesis) is not bool):
        return False
    if marker.status is ArtifactStatus.BOUND:
        if not (_hex(marker.owner_id, 32) and _hex(marker.profile_binding, 64)):
            return False
    elif marker.owner_id is not None or marker.profile_binding is not None:
        return False
    if journal.status is ArtifactStatus.BOUND:
        return _hex(journal.owner_id, 32) and _hex(journal.revision, 64)
    return journal.owner_id is None and journal.revision is None and not journal.genesis


def classify_ownership(anchor, *, trusted_profile_binding, marker, journal) -> Disposition:
    """Pure private table. No result releases a gate, authorizes, or repairs.

    The future caller must independently bind the real Windows user/profile
    and read exact marker/journal snapshots; this module does not derive any
    profile from environment strings or accept renderer-supplied evidence.
    """
    if type(anchor) is not AnchorRead or type(anchor.status) is not AnchorStatus:
        return Disposition.ANCHOR_INVALID
    if anchor.status is AnchorStatus.UNAVAILABLE:
        return Disposition.ANCHOR_UNAVAILABLE
    if anchor.status is AnchorStatus.INVALID:
        return Disposition.ANCHOR_INVALID
    if not _valid_artifacts(marker, journal):
        return Disposition.OWNERSHIP_CONFLICT
    artifacts = marker.status, journal.status
    if ArtifactStatus.UNAVAILABLE in artifacts:
        return Disposition.ARTIFACT_UNAVAILABLE
    if anchor.status is AnchorStatus.MISSING:
        if anchor._record is not None:
            return Disposition.ANCHOR_INVALID
        if artifacts == (ArtifactStatus.MISSING, ArtifactStatus.MISSING):
            return Disposition.LEGACY_DEFAULT
        return Disposition.UNOWNED_HISTORY
    record = anchor._record
    if not _valid_record(record):
        return Disposition.ANCHOR_INVALID
    if not _hex(trusted_profile_binding, 64):
        return Disposition.PROFILE_UNVERIFIED
    if trusted_profile_binding != record.profile_binding:
        return Disposition.PROFILE_MISMATCH
    if (any(status in (ArtifactStatus.UNVERIFIED, ArtifactStatus.INVALID) for status in artifacts)
            or (marker.status is ArtifactStatus.BOUND
                and (marker.owner_id, marker.profile_binding) != (record.owner_id, record.profile_binding))
            or (journal.status is ArtifactStatus.BOUND and journal.owner_id != record.owner_id)):
        return Disposition.OWNERSHIP_CONFLICT
    if record.phase is Phase.PROVISIONING_UNARMED:
        if journal.status is ArtifactStatus.BOUND and not journal.genesis:
            return Disposition.OWNERSHIP_CONFLICT
        return Disposition.PROVISIONING_INCOMPLETE
    if ArtifactStatus.MISSING in artifacts:
        return Disposition.OWNED_HISTORY_MISSING
    if journal.genesis != (journal.revision == record.genesis_revision):
        return Disposition.OWNERSHIP_CONFLICT
    if record.phase is Phase.ENROLLED_UNARMED:
        return Disposition.OWNED_UNARMED_GENESIS if journal.genesis else Disposition.OWNERSHIP_CONFLICT
    return Disposition.OWNED_HISTORY_REVIEW_REQUIRED
