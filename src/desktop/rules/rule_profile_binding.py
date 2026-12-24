"""Detached validation of supplied Windows profile observations.

None of these objects authenticates its own source. A future native adapter
would hold the directory handles, obtain two real observations and pass
them here. This module does not query Windows, the environment or storage,
and its result never permits enrollment, repair or power writes.
"""

from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
import json
import re


class ProfileStatus(Enum):
    UNAVAILABLE = "unavailable"
    INVALID_EVIDENCE = "invalid_evidence"
    UNSUPPORTED_TOKEN = "unsupported_token"
    UNSUPPORTED_STORAGE = "unsupported_storage"
    PATH_MISMATCH = "path_mismatch"
    UNSTABLE = "unstable"
    PARENT_ONLY = "parent_only"
    MATCHED = "matched"


class ChildState(Enum):
    # None instead denotes that the caller could not verify the child.
    MISSING = "missing"


@dataclass(frozen=True)
class TokenSnapshot:
    sid: str = field(repr=False)
    integrity_sid: str = field(repr=False)
    process_session: int = field(repr=False)
    token_session: int = field(repr=False)
    primary: bool
    elevated: bool
    impersonating: bool
    active_session: bool
    visible_station: bool
    input_desktop: bool


@dataclass(frozen=True)
class DirectoryIdentity:
    # Normalized final Win32 volume-GUID path from the open handle.
    path: str = field(repr=False)
    volume_serial: int = field(repr=False)
    file_id: bytes = field(repr=False)
    attributes: int


@dataclass(frozen=True)
class DirectoryChain:
    direct_local: bool
    drive_type: int
    filesystem: str
    # From the volume root to LocalAppData, without skipped components.
    ancestors: tuple[DirectoryIdentity, ...] = field(repr=False)
    child: DirectoryIdentity | ChildState | None = field(repr=False)


@dataclass(frozen=True)
class ProfileSnapshot:
    token: TokenSnapshot | None = field(repr=False)
    known_folder: DirectoryChain | None = field(repr=False)
    configured_folder: DirectoryChain | None = field(repr=False)


@dataclass(frozen=True)
class ProfileCheck:
    status: ProfileStatus
    _binding: str | None = field(default=None, repr=False)


class _Rejected(ValueError):
    def __init__(self, status):
        super().__init__(status.value)
        self.status = status


_DIRECTORY = 0x10
_REPARSE = 0x400
_VOLUME_PREFIX = "\\\\?\\Volume{"
_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_SID = re.compile(r"S-1-(0|[1-9][0-9]{0,14})((?:-(?:0|[1-9][0-9]{0,9})){1,15})")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _uint(value, bits):
    return type(value) is int and 0 <= value < 2 ** bits


def _valid_sid(sid):
    if type(sid) is not str or len(sid) > 184 or (match := _SID.fullmatch(sid)) is None:
        return False
    return int(match[1]) < 2 ** 48 and all(int(part) < 2 ** 32 for part in match[2][1:].split("-"))


def _token(token):
    if token is None:
        raise _Rejected(ProfileStatus.UNAVAILABLE)
    if (type(token) is not TokenSnapshot or not _valid_sid(token.sid)
            or type(token.integrity_sid) is not str
            or not _uint(token.process_session, 32) or not _uint(token.token_session, 32)
            or any(type(value) is not bool for value in (
                token.primary, token.elevated, token.impersonating, token.active_session,
                token.visible_station, token.input_desktop))):
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    if (token.sid in {"S-1-5-18", "S-1-5-19", "S-1-5-20"}
            or token.integrity_sid != "S-1-16-8192" or not token.primary
            or token.elevated or token.impersonating or not token.active_session
            or not token.visible_station or not token.input_desktop
            or token.process_session != token.token_session
            or token.process_session in (0, 0xFFFFFFFF)):
        raise _Rejected(ProfileStatus.UNSUPPORTED_TOKEN)


def _volume_path(path):
    if (type(path) is not str or len(path) > 32767
            or len(path.encode("utf-16-le", errors="surrogatepass")) > 2 * 32767):
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    prefix, separator, remainder = path.partition("}")
    if (not separator or prefix[:len(_VOLUME_PREFIX)].translate(_ASCII_LOWER)
            != _VOLUME_PREFIX.translate(_ASCII_LOWER)
            or _GUID.fullmatch(prefix[len(_VOLUME_PREFIX):]) is None
            or not remainder.startswith("\\")):
        raise _Rejected(ProfileStatus.UNSUPPORTED_STORAGE)
    parts = remainder[1:].split("\\") if remainder[1:] else []
    if any(not part or part in (".", "..") or part.endswith((".", " "))
           or any(c in '<>:"/|?*' or ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in part)
           for part in parts):
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    # Only fold ASCII, and always compare exact handle identity as well.
    return prefix[len(_VOLUME_PREFIX):].lower(), tuple(part.translate(_ASCII_LOWER) for part in parts)


def _directory(directory):
    if (type(directory) is not DirectoryIdentity or not _uint(directory.attributes, 32)
            or not _uint(directory.volume_serial, 64) or type(directory.file_id) is not bytes
            or len(directory.file_id) != 16 or not any(directory.file_id)):
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    if directory.attributes & _REPARSE or not directory.attributes & _DIRECTORY:
        raise _Rejected(ProfileStatus.UNSUPPORTED_STORAGE)
    volume, parts = _volume_path(directory.path)
    return volume, parts, directory.volume_serial, directory.file_id, directory.attributes


def _chain(chain):
    if chain is None:
        raise _Rejected(ProfileStatus.UNAVAILABLE)
    if (type(chain) is not DirectoryChain or type(chain.direct_local) is not bool
            or not _uint(chain.drive_type, 32) or type(chain.filesystem) is not str
            or type(chain.ancestors) is not tuple or not 2 <= len(chain.ancestors) <= 128):
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    if not chain.direct_local or chain.drive_type != 3 or chain.filesystem != "NTFS":
        raise _Rejected(ProfileStatus.UNSUPPORTED_STORAGE)
    checked = tuple(_directory(item) for item in chain.ancestors)
    first_volume, first_parts, first_serial, _, _ = checked[0]
    seen, parent = set(), ()
    if first_parts:
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    for index, (volume, parts, serial, file_id, _) in enumerate(checked):
        if (volume != first_volume or serial != first_serial or file_id in seen
                or len(parts) != index or parts[:-1] != parent):
            raise _Rejected(ProfileStatus.PATH_MISMATCH)
        seen.add(file_id)
        parent = parts
    if chain.child is None:
        raise _Rejected(ProfileStatus.UNAVAILABLE)
    if chain.child is ChildState.MISSING:
        return checked, None
    child = _directory(chain.child)
    if (child[0] != first_volume or child[2] != first_serial or child[3] in seen
            or child[1] != (*parent, "powerplanmanager")):
        raise _Rejected(ProfileStatus.PATH_MISMATCH)
    return checked, child


def _sample(snapshot):
    if snapshot is None:
        raise _Rejected(ProfileStatus.UNAVAILABLE)
    if type(snapshot) is not ProfileSnapshot:
        raise _Rejected(ProfileStatus.INVALID_EVIDENCE)
    _token(snapshot.token)
    native = _chain(snapshot.known_folder)
    configured = _chain(snapshot.configured_folder)
    if native != configured:
        raise _Rejected(ProfileStatus.PATH_MISMATCH)
    return snapshot.token, native


def validate_profile(before: ProfileSnapshot | None, after: ProfileSnapshot | None) -> ProfileCheck:
    """Match two checked observations; only the complete match has a digest.

    This is not an authorization or an authentication API. Matching samples
    cannot reveal a change away and back that neither observation witnessed.
    """
    try:
        first, last = _sample(before), _sample(after)
    except _Rejected as rejected:
        return ProfileCheck(rejected.status)
    if first != last:
        return ProfileCheck(ProfileStatus.UNSTABLE)
    token, (ancestors, child) = last
    if child is None:
        return ProfileCheck(ProfileStatus.PARENT_ONLY)
    volume, parts, serial, file_id, _ = ancestors[-1]
    # Bind the real LocalAppData directory, not its app child or login session.
    encoded = json.dumps([token.sid, volume, parts, serial, file_id.hex()],
                         ensure_ascii=True, separators=(",", ":")).encode("ascii")
    binding = sha256(b"PowerPlanManager/RuleProfileBinding/v2\0" + encoded).hexdigest()
    return ProfileCheck(ProfileStatus.MATCHED, binding)
