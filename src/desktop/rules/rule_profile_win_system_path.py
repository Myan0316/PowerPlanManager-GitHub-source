"""Decision logic for injected samples of an app directory on the system volume.

This module performs no Windows API calls. It is neither an ABA/administrator
fence nor ownership, token, consent or authorization evidence. Callers retain and close the exact native directory objects in this walk.
No result alone grants write authority.
"""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from enum import Enum
import re
import struct

from desktop.rules.rule_profile_binding import _directory, _Rejected as _InvalidDirectory
from desktop.rules.rule_profile_win_directory import DirectoryReadStatus
from desktop.rules.rule_profile_win_localappdata import LocalAppDataStatus, _supported_spelling


class SystemPathStatus(Enum):
    OBSERVED_DIRECTORY = "observed_directory"
    PARENT_ONLY = "parent_only"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    CHANGED = "changed"


@dataclass(frozen=True)
class SuppliedPathSample:
    classification: SystemPathStatus
    source: str = field(default="supplied_port_observations", init=False)


class _Rejected(Exception):
    def __init__(self, status):
        self.status = status


class _CloseRejected(_Rejected):
    """A tracked handle could not be confirmed closed."""


@dataclass(frozen=True)
class _Ports:
    known: object
    configured: object
    mapped_system_dll: object
    dos_target: object
    open_existing: object
    root_nt_name: object
    fixed_ntfs: object
    directory: object
    close: object


_DEVICE = r"\\Device\\HarddiskVolume[1-9][0-9]{0,9}"
_SYSTEM_DLL = re.compile(r"(" + _DEVICE + r")\\[^\x00\r\n]+\\System32\\kernel32\.dll", re.I | re.ASCII)
_FOLD_ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_APP = "PowerPlanManager"
_NAME_NOT_FOUND = 0xC0000034
_MAX_CAPACITY = 4096
_MAX_DEPTH = 24
_INVALID_HANDLE = (1 << (8 * struct.calcsize("P"))) - 1


def _handle_valid(handle):
    return type(handle) is int and 0 < handle < _INVALID_HANDLE


def _inputs(ports):
    read = ports.known()
    if read.status is not LocalAppDataStatus.CANDIDATE:
        raise _Rejected(SystemPathStatus.UNSUPPORTED if read.status is LocalAppDataStatus.UNSUPPORTED_PATH
                        else SystemPathStatus.UNAVAILABLE)
    known = read._candidate
    if (type(known) is not str or len(known) >= _MAX_CAPACITY or not _supported_spelling(known)
            or len(known.encode("utf-16-le")) >= 2 * _MAX_CAPACITY or ports.configured() != known + "\\" + _APP):
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    parts = tuple(known[3:].split("\\")) + (_APP,)
    if len(parts) > _MAX_DEPTH:
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    mapped = ports.mapped_system_dll()
    match = _SYSTEM_DLL.fullmatch(mapped) if type(mapped) is str and len(mapped) < _MAX_CAPACITY else None
    if match is None:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    # Independent system DLL observation chooses the device. A process/user
    # DOS alias is checked only for agreement, never used to open anything.
    device = match[1].translate(_FOLD_ASCII)
    alias = ports.dos_target(known[:2])
    if type(alias) is not str or alias.translate(_FOLD_ASCII) != device:
        raise _Rejected(SystemPathStatus.UNSUPPORTED)
    return known, mapped, device, parts


def _inspect(ports, handle):
    observed = ports.directory(handle)
    if observed.status is not DirectoryReadStatus.OBSERVED or observed._identity is None:
        rejected = (SystemPathStatus.UNSUPPORTED if observed.status is DirectoryReadStatus.UNSUPPORTED_OBJECT
                    else SystemPathStatus.UNAVAILABLE)
        raise _Rejected(rejected)
    item = observed._identity
    validated = _directory(item)
    actual_parts = tuple(item.path.partition("}\\")[2].split("\\")) if validated[1] else ()
    return (validated[0], actual_parts, *validated[2:])


def _tracked_open(ports, retained, stack, parent, name, optional=False):
    status, handle, completed = ports.open_existing(parent, name)
    if optional and status == _NAME_NOT_FOUND and handle is None:
        return None
    if status or not _handle_valid(handle) or handle in retained:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)

    def close():
        try:
            closed = ports.close(handle)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as error:
            raise _CloseRejected(SystemPathStatus.UNAVAILABLE) from error
        if not closed:
            raise _CloseRejected(SystemPathStatus.UNAVAILABLE)

    stack.callback(close)
    if completed is not True:
        raise _Rejected(SystemPathStatus.UNAVAILABLE)
    return handle


@dataclass(frozen=True, repr=False)
class _PinnedPath:
    """Only valid while inside _pin_system_path, with its handles held."""
    status: SystemPathStatus
    handles: tuple
    identities: tuple
    verify: object


@contextmanager
def _pin_system_path(ports, *, open_owner=None):
    inputs = _inputs(ports)
    _, _, device, parts = inputs
    retained = {}
    with ExitStack() as stack:
        root = _tracked_open(ports, retained, stack, None, device + "\\")
        root_value = _inspect(ports, root)
        if root_value[1] or not _root_agrees(ports, root, device):
            raise _Rejected(SystemPathStatus.UNSUPPORTED)
        retained[root] = root_value
        volume, _, serial, root_id, _ = root_value
        ids, names, parent, absent = {root_id}, (), root, False
        for index, part in enumerate(parts):
            access = ports
            if open_owner is not None and index >= len(parts) - 2:
                # Only the two app-profile leaves need READ_CONTROL.
                access = _Ports(ports.known, ports.configured, ports.mapped_system_dll, ports.dos_target,
                                open_owner, ports.root_nt_name, ports.fixed_ntfs, ports.directory, ports.close)
            handle = _tracked_open(access, retained, stack, parent, part, optional=index == len(parts) - 1)
            if handle is None:
                absent = True
                break
            # Initial support is exact spelling, not any DOS alias or ASCII
            # same-case assumption in a case-sensitive NTFS directory.
            names += (part,)
            value = _inspect(ports, handle)
            if value[:3] != (volume, names, serial) or value[3] in ids:
                raise _Rejected(SystemPathStatus.CHANGED)
            retained[handle] = value
            ids.add(value[3])
            parent = handle
        # A second relative final-name attempt brackets an absent observation.
        # A newly opened object is closed by the stack without being inspected.
        if absent and _tracked_open(ports, retained, stack, parent, _APP, optional=True) is not None:
            raise _Rejected(SystemPathStatus.CHANGED)
        def verify():
            if (_inputs(ports) != inputs or not _root_agrees(ports, root, device)
                    or any(_inspect(ports, handle) != value for handle, value in retained.items())):
                raise _Rejected(SystemPathStatus.CHANGED)

        verify()
        yield _PinnedPath(SystemPathStatus.PARENT_ONLY if absent else SystemPathStatus.OBSERVED_DIRECTORY,
                          tuple(retained), tuple(retained.values()), verify)


def _walk(ports):
    with _pin_system_path(ports) as pinned:
        return pinned.status


def _root_agrees(ports, root, device):
    name = ports.root_nt_name(root)
    return (type(name) is str and name.translate(_FOLD_ASCII) == device + "\\"
            and ports.fixed_ntfs(root) is True)


def classify_supplied_system_path(ports: _Ports) -> SuppliedPathSample:
    """Classify injected observations; their origin is not authenticated here.

    There is no native backend, pending callback, or default input path.
    Calling this module with simulated observations establishes no Windows fact.
    """
    if type(ports) is not _Ports:
        return SuppliedPathSample(SystemPathStatus.UNAVAILABLE)
    try:
        return SuppliedPathSample(_walk(ports))
    except _Rejected as rejected:
        return SuppliedPathSample(rejected.status)
    except (_InvalidDirectory, AttributeError, OSError, RuntimeError, ValueError):
        return SuppliedPathSample(SystemPathStatus.UNAVAILABLE)
