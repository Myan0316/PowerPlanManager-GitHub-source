"""GitHub-hosted-only directory mutation of a proven, owned scratch fixture.

No real PowerPlanManager directory is created or changed. No file contents,
user records or anchors are read. The production classifier has no writer.
"""

from collections import ChainMap
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import ctypes as C
from dataclasses import dataclass, replace
from enum import Enum
import io
import os
import re
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from pathlib import Path

# Direct acceptance invocations use the same shared Python test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import support  # noqa: F401
from desktop.rules import rule_profile_win_localappdata as appdata
from desktop.rules import rule_profile_win_system_path as path, rule_profile_win_token as token
from desktop.rules.rule_profile_binding import DirectoryIdentity
from desktop.rules.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus
from desktop.rules.rule_profile_win_localappdata import LocalAppDataRead, LocalAppDataStatus, _supported_spelling
from test_rules import test_rule_profile_win_system_path as source


_U32, _HANDLE, _UTF16 = C.c_uint32, C.c_void_p, C.c_uint16
_WORKER = "--ppm-hosted-existing-directory-fixture-worker"
_NONCE = re.compile(r"ppm-system-path-[a-f0-9]{32}")
_FLAG = "PPM_CI_RULE_SYSTEM_EXISTING_FIXTURE"
_LOCATION = "PPM_CI_RULE_SYSTEM_EXISTING_FIXTURE_LOCATION"
_DEFAULT_INDEPENDENT_PATH = 0x400 | 0x200  # KF_FLAG_DEFAULT_PATH | KF_FLAG_NOT_PARENT_RELATIVE
_STATES = (path.SystemPathStatus.PARENT_ONLY, path.SystemPathStatus.OBSERVED_DIRECTORY)
_DIRECT_DEVICE = re.compile(path._DEVICE, re.I | re.ASCII)


class _FixtureLocation(Enum):
    KNOWN_FOLDER_TEMP = "known_folder_temp"
    RUNNER_TEMP = "runner_temp"


class _Reason(Enum):
    NOT_SYSTEM_VOLUME = "not_system_volume"
    TEMP_UNVERIFIED = "temp_parent_unverified"
    KNOWN_FOLDER_REDIRECTED = "known_folder_redirected"
    OWNER_MISMATCH = "owner_mismatch"
    OWNER_UNVERIFIED = "owner_unverified"
    ACTUAL_UNVERIFIED = "actual_app_data_unverified"
    FIXTURE_NOT_OBSERVED = "fixture_not_observed"
    CLEANUP_UNKNOWN = "cleanup_unknown"
    WORKER_TIMEOUT = "worker_timeout"
    NATIVE_PENDING = "native_pending"
    OTHER = "other"


class _Blocked(AssertionError):
    def __init__(self, reason):
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class _FixtureOps:
    open_owner: object
    same_user_owner: object
    create: object
    open_delete: object
    delete_empty: object


def _fixture_name(name):
    return name in ("Local", "PowerPlanManager") or _NONCE.fullmatch(name) is not None


def _nt_fixture_open(create_file, on_pending, intent, parent, name):
    if (not path._handle_valid(parent) or type(name) is not str or "\\" in name
            or not _supported_spelling("C:\\" + name) or (intent != "owner" and not _fixture_name(name))):
        raise AssertionError("unsafe fixture component")
    # Relative only. OPEN_REPARSE_POINT on existing probes; not combined with
    # DIRECTORY_FILE on create. Name collision never counts as fixture ownership.
    access, options, disposition, action = {
        "owner": (0x00120080, 0x00200020, 1, 1),  # READ_CONTROL | SYNCHRONIZE | FILE_READ_ATTRIBUTES
        "create": (0x00100080, 0x00000021, 2, 2),  # FILE_CREATE, DIRECTORY_FILE | SYNCHRONOUS_IO_NONALERT
        "delete": (0x00110080, 0x00200020, 1, 1),  # DELETE | SYNCHRONIZE | FILE_READ_ATTRIBUTES
    }[intent]
    encoded = name.encode("utf-16-le")
    wire = (_UTF16 * (len(encoded) // 2 + 1))()
    C.memmove(wire, encoded, len(encoded))
    view = source._UnicodeString(len(encoded), C.sizeof(wire), wire)
    # Also ask the Object Manager to reject reparsing on the exclusive create;
    # do not depend on it to replace the pinned-parent and collision checks.
    attrs = source._ObjectAttributes(C.sizeof(source._ObjectAttributes), parent, C.pointer(view),
                                     0x1040 if intent == "create" else 0x40, None, None)
    out, io = _HANDLE(), source._io_block()
    raw = create_file(C.byref(out), access, C.byref(attrs), C.byref(io), None, 0, 3, disposition, options, None, 0)
    status = source._completed(raw, on_pending, out, io, attrs, view, wire)
    return status, out.value, status == 0 and io.result.status == 0 and io.information == action


def _owner_sid(raw):
    if len(raw) < 8 or raw[0] != 1 or not 1 <= raw[1] <= 15 or len(raw) != 8 + 4 * raw[1]:
        return None
    numbers = (int.from_bytes(raw[8 + i * 4:12 + i * 4], "little") for i in range(raw[1]))
    return "S-1-" + str(int.from_bytes(raw[2:8], "big")) + "".join("-" + str(n) for n in numbers)


def _fixture_ops(kernel, ntdll, advapi, pending_exit):
    from ctypes import wintypes as w

    def bind(dll, name, result, *arguments):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, arguments
        return fn

    handle_p = C.POINTER(_HANDLE)
    set_info = bind(kernel, "SetFileInformationByHandle", C.c_int32, _HANDLE, C.c_int32, C.c_void_p, _U32)
    query_security = bind(advapi, "GetSecurityInfo", _U32, _HANDLE, C.c_int32, _U32,
                          handle_p, handle_p, handle_p, handle_p, handle_p)
    desc_len = bind(advapi, "GetSecurityDescriptorLength", _U32, _HANDLE)
    free = bind(kernel, "LocalFree", _HANDLE, _HANDLE)
    # The existing checked token adapter provides the bounded TokenUser SID
    # reader without granting token mutation rights or requiring Medium here.
    t = token._windows_apis()
    process, thread = t.kernel.GetCurrentProcess(), t.kernel.GetCurrentThread()

    def same_user_owner(handle):
        token._require_no_thread_token(t, thread, (process, thread))
        own_token = w.HANDLE()
        if not t.advapi.OpenProcessToken(process, token._TOKEN_QUERY, C.byref(own_token)):
            return False
        owned = token._owned(own_token, (process, thread))
        try:
            sid = token._read_sid(t, owned, token._TOKEN_USER)
        finally:
            token._close(t, owned)
        owner, descriptor = _HANDLE(), _HANDLE()
        code = query_security(handle, 1, 1, C.byref(owner), None, None, None, C.byref(descriptor))
        if code != 0 or not descriptor.value:
            return False
        try:
            size = desc_len(descriptor)
            if not owner.value or not 20 <= size <= 65536:
                return False
            offset = owner.value - descriptor.value
            if not 20 <= offset <= size - 8:
                return False
            head = C.string_at(owner, 8)
            nbytes = 8 + 4 * head[1]
            if not 1 <= head[1] <= 15 or offset + nbytes > size:
                return False
            token._require_no_thread_token(t, thread, (process, thread))
            owner_sid = _owner_sid(C.string_at(owner, nbytes))
            if owner_sid is None:
                return False
            if owner_sid != sid:
                raise _Blocked(_Reason.OWNER_MISMATCH)
            return True
        finally:
            if free(descriptor):
                raise AssertionError("fixture owner query could not release metadata")

    def delete_empty(handle):
        # FileDispositionInfo uses BOOLEAN, not a Win32 BOOL. Nonrecursive:
        # Windows rejects disposition of a populated directory.
        value = C.c_ubyte(1)
        return bool(set_info(handle, 4, C.byref(value), C.sizeof(value)))

    def open_for(intent):
        return lambda parent, name: _nt_fixture_open(ntdll.NtCreateFile, pending_exit, intent, parent, name)

    return _FixtureOps(open_for("owner"), same_user_owner, open_for("create"), open_for("delete"), delete_empty)


def _at_path(ports, candidate):
    return replace(ports, known=lambda: LocalAppDataRead(LocalAppDataStatus.CANDIDATE, candidate),
                   configured=lambda: candidate + "\\PowerPlanManager")


def _temp_inputs(ports, candidate, system_device=None):
    if (type(candidate) is not str or len(candidate) >= path._MAX_CAPACITY or not _supported_spelling(candidate)):
        raise _Blocked(_Reason.TEMP_UNVERIFIED)
    if system_device is not None:
        target = ports.dos_target(candidate[:2])
        # Only positively identifying a *different direct disk-volume device*
        # proves an off-system volume. Null, shares and aliases are unknown.
        if type(target) is not str or not _DIRECT_DEVICE.fullmatch(target):
            raise _Blocked(_Reason.TEMP_UNVERIFIED)
        if target.translate(path._FOLD_ASCII) != system_device:
            raise _Blocked(_Reason.NOT_SYSTEM_VOLUME)
    try:
        return path._inputs(_at_path(ports, candidate))
    except path._Rejected:
        raise _Blocked(_Reason.TEMP_UNVERIFIED) from None


def _check_child(ports, handle, previous, name):
    value = path._inspect(ports, handle)
    if value[:3] != (previous[0], previous[1] + (name,), previous[2]) or value[3] == previous[3]:
        raise AssertionError("fixture directory identity did not match its retained parent")
    return value


def _opened(ports, opener, retained, stack, parent, name, optional=False):
    return path._tracked_open(replace(ports, open_existing=opener), retained, stack, parent, name, optional=optional)


@contextmanager
def _runner_parent(ports, ops, candidate):
    inputs = _temp_inputs(ports, candidate)
    _, _, device, parts = inputs
    retained = {}
    with ExitStack() as stack:
        root = _opened(ports, ports.open_existing, retained, stack, None, device + "\\")
        value = path._inspect(ports, root)
        if value[1] or not path._root_agrees(ports, root, device):
            raise AssertionError("runner temporary volume was not proven")
        retained[root], parent = value, root
        for index, part in enumerate(parts[:-1]):
            open_now = ops.open_owner if index == len(parts) - 2 else ports.open_existing
            child = _opened(ports, open_now, retained, stack, parent, part)
            value = _check_child(ports, child, value, part)
            if value[3] in {item[3] for item in retained.values()}:
                raise AssertionError("runner temporary path reused a directory object")
            retained[child], parent = value, child

        def verify_parent():
            if (_temp_inputs(ports, candidate) != inputs or not path._root_agrees(ports, root, device)
                    or any(path._inspect(ports, handle) != prior for handle, prior in retained.items())):
                raise _Blocked(_Reason.TEMP_UNVERIFIED)
            if ops.same_user_owner(parent) is not True:
                raise _Blocked(_Reason.OWNER_UNVERIFIED)

        verify_parent()
        yield parent, retained, verify_parent
        verify_parent()


def _cleanup_owned(ports, ops, parent, retained, records, *, verify_location=None):
    # Reopen using the retained temp parent, verify each exact FileId, and
    # mark only our empty leaf through that same owned handle. No recursion,
    # contents traversal, pathname deletion, or cleanup of unverified names.
    for index in range(len(records) - 1, -1, -1):
        seen, current = dict(retained), parent
        with ExitStack() as ancestors:
            for name, identity in records[:index]:
                handle = _opened(ports, ports.open_existing, seen, ancestors, current, name)
                if _check_child(ports, handle, seen[current], name) != identity:
                    raise AssertionError("fixture ancestor identity changed before cleanup")
                seen[handle], current = identity, handle
            name, identity = records[index]
            with ExitStack() as leaf:
                handle = _opened(ports, ops.open_delete, seen, leaf, current, name)
                if _check_child(ports, handle, seen[current], name) != identity:
                    raise AssertionError("fixture leaf identity changed before cleanup")
                if verify_location is not None:
                    verify_location()
                if not ops.delete_empty(handle):
                    raise AssertionError("owned fixture directory not confirmed empty and removed")
            if _opened(ports, ports.open_existing, seen, ancestors, current, name, optional=True) is not None:
                raise AssertionError("owned fixture name did not disappear after handle close")


@contextmanager
def _verified_known_temp_parent(ports, ops, candidate):
    with ExitStack() as stack:
        try:
            proof = stack.enter_context(_runner_parent(ports, ops, candidate))
        except _Blocked:
            raise
        except (path._Rejected, path._InvalidDirectory, AssertionError, OSError, RuntimeError, ValueError):
            # The fixed parent must already exist with the exact plain, local
            # identity. A failed open is never permission to create Temp.
            raise _Blocked(_Reason.TEMP_UNVERIFIED) from None
        yield proof


def _default_local_app_data():
    def apis_with_default():
        apis = appdata._windows_apis()

        def find(folder, flags, current_user, output):
            # The existing wrapper requests no creation/verification, uses the
            # current user, bounds the spelling and frees the Shell allocation.
            return apis.find(folder, flags | _DEFAULT_INDEPENDENT_PATH, current_user, output)

        return replace(apis, find=find)

    return appdata.locate_local_app_data(api_factory=apis_with_default)


def _fixture_location(environ):
    try:
        return _FixtureLocation(environ.get(_LOCATION))
    except (TypeError, ValueError):
        return None


def _actual_inputs(ports):
    try:
        return path._inputs(ports)
    except path._Rejected:
        raise _Blocked(_Reason.ACTUAL_UNVERIFIED) from None


def _verify_at_location(ports, ops, location, nonce, environ, *, default_known=_default_local_app_data):
    if location is _FixtureLocation.RUNNER_TEMP:
        # Keep the original explicitly requested scenario and its failure
        # contract. A non-system RUNNER_TEMP is not reinterpreted as a pass.
        return _verify_fixture(ports, ops, environ.get("RUNNER_TEMP"), nonce)
    if location is not _FixtureLocation.KNOWN_FOLDER_TEMP:
        raise _Blocked(_Reason.TEMP_UNVERIFIED)

    actual = _actual_inputs(ports)
    candidate = actual[0] + "\\Temp"  # Fixed sibling of the real PowerPlanManager directory.

    def verify_location():
        if _actual_inputs(ports) != actual:
            raise _Blocked(_Reason.ACTUAL_UNVERIFIED)
        default = default_known()
        if type(default) is not LocalAppDataRead or default.status is not LocalAppDataStatus.CANDIDATE:
            raise _Blocked(_Reason.TEMP_UNVERIFIED)
        if default._candidate != actual[0]:
            raise _Blocked(_Reason.KNOWN_FOLDER_REDIRECTED)

    verify_location()
    _verify_fixture(ports, ops, candidate, nonce, verify_location=verify_location)
    verify_location()


def _verify_fixture(ports, ops, candidate, nonce, *, verify_location=None):
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise AssertionError("invalid randomized fixture identity")
    _, _, app_device, app_parts = path._inputs(ports)
    _, _, temp_device, temp_parts = _temp_inputs(ports, candidate, system_device=app_device)
    actual = tuple(part.translate(path._FOLD_ASCII) for part in app_parts)
    scratch = tuple(part.translate(path._FOLD_ASCII) for part in temp_parts[:-1])
    common = min(len(actual), len(scratch))
    if app_device == temp_device and actual[:common] == scratch[:common]:
        raise AssertionError("runner temporary directory overlaps the real application directory")
    parent_guard = _runner_parent if verify_location is None else _verified_known_temp_parent
    with parent_guard(ports, ops, candidate) as (parent, retained, check):
        records = []
        uncertain_close = False

        def check_location_before_mutation():
            check()
            verify_location()

        guard = check_location_before_mutation if verify_location is not None else None

        def close_setup(handle):
            nonlocal uncertain_close
            try:
                closed = ports.close(handle)
            except Exception:
                uncertain_close = True
                raise
            uncertain_close |= not bool(closed)
            return closed

        creator = replace(ports, close=close_setup)
        try:
            with ExitStack() as created:
                seen, current = dict(retained), parent
                for part in (nonce, "Local", "PowerPlanManager"):
                    if guard is not None:
                        guard()
                    handle = _opened(creator, ops.create, seen, created, current, part)
                    identity = _check_child(ports, handle, seen[current], part)
                    if identity[3] in {item[3] for item in seen.values()}:
                        raise AssertionError("exclusive fixture create reused an object identity")
                    records.append((part, identity))
                    seen[handle], current = identity, handle
            local = candidate + "\\" + nonce + "\\Local"
            if path.classify_supplied_system_path(_at_path(ports, local)).classification is not path.SystemPathStatus.OBSERVED_DIRECTORY:
                raise _Blocked(_Reason.FIXTURE_NOT_OBSERVED)
            check()
            if verify_location is not None:
                verify_location()
        finally:
            # A failed structural identity match isn't a cleanup license; only
            # recorded exact identities get considered even after a partial setup.
            if uncertain_close:
                raise _Blocked(_Reason.CLEANUP_UNKNOWN) from None
            if records:
                try:
                    check()
                    _cleanup_owned(ports, ops, parent, retained, records, verify_location=guard)
                except Exception:
                    raise _Blocked(_Reason.CLEANUP_UNKNOWN) from None


def _enabled(environ=os.environ):
    mapped = ChainMap({"PPM_CI_RULE_PROFILE_CHILD_READ": environ.get(_FLAG)}, environ)
    return (_fixture_location(environ) is not None
            and source.hosted._opted_in(mapped, sys.platform, C.sizeof(_HANDLE), source.sysconfig.get_platform()))


def _command():
    return [sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER]


def _evidence(status, location):
    return ("PPM_NATIVE_RULE_SYSTEM_DIRECTORY_FIXTURE_PASS scope=isolated_empty_fixture "
            f"location={location.value} status=observed_directory cleanup=confirmed real_app_data={status.value}\n")


def _failure_line(reason):
    return f"fixture_reason={reason.value}\n"


def _failed_worker_reason(result):
    if result.stdout == "" and result.returncode == 87 and result.stderr == "":
        return _Reason.NATIVE_PENDING
    if result.stdout == "" and result.returncode == 1:
        return next((reason for reason in _Reason if result.stderr == _failure_line(reason)), _Reason.OTHER)
    return _Reason.OTHER


def _blocked(reason):
    # Never relay paths, SIDs, arbitrary exception text, or a success marker.
    sys.stderr.write(_failure_line(reason))
    return 1


@unittest.skipUnless(_enabled(), "requires separate opt-in for an isolated hosted Windows directory fixture")
class WindowsExistingSystemDirectoryFixtureTests(unittest.TestCase):
    def test_isolated_complete_directory_and_actual_host_profile_separately(self):
        location = _fixture_location(os.environ)
        if location is None:
            self.fail(_failure_line(_Reason.TEMP_UNVERIFIED).strip())
        try:
            result = subprocess.run(_command(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                    timeout=25, close_fds=True, check=False)
        except subprocess.TimeoutExpired:
            raise self.failureException(_failure_line(_Reason.WORKER_TIMEOUT).strip()) from None
        except (OSError, UnicodeError):
            raise self.failureException(_failure_line(_Reason.OTHER).strip()) from None
        if result.returncode != 0 or result.stderr != "" or result.stdout not in {_evidence(status, location) for status in _STATES}:
            self.fail(_failure_line(_failed_worker_reason(result)).strip())
        sys.stdout.write(result.stdout)


def _worker():
    if __name__ != "__main__" or sys.argv[1:] != [_WORKER] or not _enabled():
        return 2
    try:
        pending_exit = lambda: os._exit(87)
        kernel = C.WinDLL("kernel32.dll", winmode=0x800)
        ntdll = C.WinDLL("ntdll.dll", winmode=0x800)
        advapi = C.WinDLL("advapi32.dll", winmode=0x800)
        ports = source._native_ports_from_libraries(kernel, ntdll, pending_exit)
        actual = path.classify_supplied_system_path(ports).classification
        if actual not in _STATES:
            return _blocked(_Reason.ACTUAL_UNVERIFIED)
        location = _fixture_location(os.environ)
        _verify_at_location(ports, _fixture_ops(kernel, ntdll, advapi, pending_exit), location,
                            "ppm-system-path-" + uuid4().hex, os.environ)
        if path.classify_supplied_system_path(ports).classification is not actual:
            return _blocked(_Reason.ACTUAL_UNVERIFIED)
    except _Blocked as failure:
        return _blocked(failure.reason)
    except (Exception, SystemExit):
        return _blocked(_Reason.OTHER)
    sys.stdout.write(_evidence(actual, location))
    return 0


class _MemoryVolume:
    """Contract fake: handle access is separate from path identity."""

    guid = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
    device = "\\Device\\HarddiskVolume3"
    temp = "C:\\runner\\scratch"
    known = "C:\\Users\\Runner\\AppData\\Local"

    def __init__(self):
        self.nodes = {(): 1, ("runner",): 2, ("runner", "scratch"): 3}
        self.handles = {}
        self.next_handle = 50
        self.next_id = 40
        self.created = []
        self.deleted = []
        self.remove_allowed = True
        self.ports = path._Ports(Mock(return_value=LocalAppDataRead(LocalAppDataStatus.CANDIDATE, self.known)),
                                 Mock(return_value=self.known + "\\PowerPlanManager"),
                                 Mock(return_value=self.device + "\\Windows\\System32\\kernel32.dll"),
                                 Mock(return_value=self.device), self.open, Mock(return_value=self.device + "\\"),
                                 Mock(return_value=True), self.inspect, self.close)
        self.ops = _FixtureOps(self.open, Mock(return_value=True), self.create, self.open_delete, self.delete)

    def _child(self, parent, name):
        if parent is None:
            if name != self.device.lower() + "\\":
                raise AssertionError("not the independent system device root")
            return ()
        return self.handles[parent][0] + (name,)

    def open(self, parent, name, can_delete=False):
        branch = self._child(parent, name)
        if branch not in self.nodes:
            return path._NAME_NOT_FOUND, None, False
        self.next_handle += 1
        self.handles[self.next_handle] = (branch, can_delete)
        return 0, self.next_handle, True

    def create(self, parent, name):
        branch = self._child(parent, name)
        self.created.append(branch)
        if branch in self.nodes:
            return 0xC0000035, None, False
        self.next_id += 1
        self.nodes[branch] = self.next_id
        return self.open(parent, name)

    def open_delete(self, parent, name):
        return self.open(parent, name, can_delete=True)

    def inspect(self, handle):
        branch = self.handles[handle][0]
        row = DirectoryIdentity(self.guid + "\\".join(branch), 21, self.nodes[branch].to_bytes(16, "little"), 16)
        return DirectoryRead(DirectoryReadStatus.OBSERVED, row)

    def close(self, handle):
        del self.handles[handle]
        return True

    def delete(self, handle):
        branch, can_delete = self.handles[handle]
        if not can_delete or any(other[:len(branch)] == branch and other != branch for other in self.nodes):
            raise AssertionError("test tried to delete non-empty or unowned data")
        self.deleted.append(branch)
        if not self.remove_allowed:
            return False
        del self.nodes[branch]
        return True


class SystemDirectoryFixtureContractTests(unittest.TestCase):
    nonce = "ppm-system-path-" + "e" * 32

    @staticmethod
    def _known_volume():
        v = _MemoryVolume()
        parts = tuple(v.known[3:].split("\\"))
        for depth in range(1, len(parts) + 1):
            v.nodes[parts[:depth]] = 8 + depth
        v.nodes[parts + ("Temp",)] = 19
        v.actual = parts + ("PowerPlanManager",)
        v.nodes[v.actual] = 21
        default = Mock(return_value=LocalAppDataRead(LocalAppDataStatus.CANDIDATE, v.known))
        return v, parts + ("Temp",), default

    def test_fixed_mode_ignores_environment_paths_and_cleans_only_its_three_owned_nodes(self):
        v, target, default = self._known_volume()
        original = v.nodes.copy()
        env = Mock()
        env.get.side_effect = AssertionError("fixed fixture must not inspect runner path variables")
        _verify_at_location(v.ports, v.ops, _FixtureLocation.KNOWN_FOLDER_TEMP, self.nonce,
                            env, default_known=default)
        own = target + (self.nonce,)
        self.assertEqual(v.created, [own, own + ("Local",), own + ("Local", "PowerPlanManager")])
        self.assertEqual(v.deleted, v.created[::-1])
        self.assertEqual(v.nodes, original)
        self.assertFalse(v.handles)
        env.get.assert_not_called()
        self.assertGreater(default.call_count, 2)

    def test_fixed_location_rejects_missing_reparse_owner_and_redirection_without_fallback(self):
        for condition, expected in (
            ("missing", _Reason.TEMP_UNVERIFIED),
            ("reparse", _Reason.TEMP_UNVERIFIED),
            ("owner_unknown", _Reason.OWNER_UNVERIFIED),
            ("owner_mismatch", _Reason.OWNER_MISMATCH),
            ("known_folder_redirected_same_drive", _Reason.KNOWN_FOLDER_REDIRECTED),
            ("known_folder_unavailable", _Reason.ACTUAL_UNVERIFIED),
            ("default_folder_unavailable", _Reason.TEMP_UNVERIFIED),
            ("configured_app_overlaps_candidate", _Reason.ACTUAL_UNVERIFIED),
        ):
            with self.subTest(condition=condition):
                v, target, default = self._known_volume()
                if condition == "missing":
                    del v.nodes[target]
                elif condition == "reparse":
                    def inspect(handle):
                        if v.handles[handle][0] == target:
                            return DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)
                        return v.inspect(handle)
                    v.ports = replace(v.ports, directory=inspect)
                elif condition == "owner_unknown":
                    v.ops.same_user_owner.return_value = False
                elif condition == "owner_mismatch":
                    v.ops.same_user_owner.side_effect = _Blocked(_Reason.OWNER_MISMATCH)
                elif condition == "known_folder_redirected_same_drive":
                    default.return_value = LocalAppDataRead(LocalAppDataStatus.CANDIDATE,
                                                            "C:\\Different\\LocalAppData")
                elif condition == "known_folder_unavailable":
                    v.ports.known.return_value = LocalAppDataRead(LocalAppDataStatus.UNAVAILABLE)
                elif condition == "default_folder_unavailable":
                    default.return_value = LocalAppDataRead(LocalAppDataStatus.UNAVAILABLE)
                elif condition == "configured_app_overlaps_candidate":
                    v.ports.configured.return_value = v.known + "\\Temp\\PowerPlanManager"
                before = v.nodes.copy()
                with self.assertRaises(_Blocked) as blocked:
                    _verify_at_location(v.ports, v.ops, _FixtureLocation.KNOWN_FOLDER_TEMP, self.nonce,
                                        {"RUNNER_TEMP": v.temp}, default_known=default)
                self.assertIs(blocked.exception.reason, expected)
                self.assertFalse(v.created or v.deleted or v.handles)
                self.assertEqual(v.nodes, before)

    def test_fixed_nonce_collision_and_actual_folder_retargeting_never_delete_unknown_nodes(self):
        v, target, default = self._known_volume()
        collision = target + (self.nonce,)
        v.nodes[collision] = 777
        before = v.nodes.copy()
        with self.assertRaises(path._Rejected):
            _verify_at_location(v.ports, v.ops, _FixtureLocation.KNOWN_FOLDER_TEMP, self.nonce, {},
                                default_known=default)
        self.assertEqual(v.nodes, before)
        self.assertFalse(v.deleted or v.handles)

        v, target, default = self._known_volume()
        def retarget_after_create(parent, name):
            handle = v.create(parent, name)
            v.ports.known.return_value = LocalAppDataRead(LocalAppDataStatus.UNAVAILABLE)
            return handle
        ops = replace(v.ops, create=retarget_after_create)
        with self.assertRaisesRegex(_Blocked, "^cleanup_unknown$"):
            _verify_at_location(v.ports, ops, _FixtureLocation.KNOWN_FOLDER_TEMP, self.nonce, {},
                                default_known=default)
        self.assertEqual(v.created, [target + (self.nonce,)])
        self.assertFalse(v.deleted or v.handles)
        self.assertEqual(v.nodes[v.actual], 21)

    def test_legacy_mode_still_refuses_off_system_runner_temp_even_if_fixed_temp_is_valid(self):
        v, _, default = self._known_volume()
        v.ports.dos_target.side_effect = lambda drive: v.device if drive == "C:" else "\\Device\\HarddiskVolume9"
        with self.assertRaisesRegex(_Blocked, "^not_system_volume$"):
            _verify_at_location(v.ports, v.ops, _FixtureLocation.RUNNER_TEMP, self.nonce,
                                {"RUNNER_TEMP": "D:\\runner\\scratch"}, default_known=default)
        self.assertFalse(v.created or v.deleted or v.handles)
        default.assert_not_called()

    def test_location_modes_never_accept_a_path_or_default_silently(self):
        self.assertIs(_fixture_location({_LOCATION: "known_folder_temp"}), _FixtureLocation.KNOWN_FOLDER_TEMP)
        self.assertIs(_fixture_location({_LOCATION: "runner_temp"}), _FixtureLocation.RUNNER_TEMP)
        for value in (None, "", "C:\\Users\\Runner\\AppData\\Local\\Temp", "KNOWN_FOLDER_TEMP", "auto"):
            self.assertIsNone(_fixture_location({_LOCATION: value}))

    def test_default_location_uses_shell_safe_flags_without_creation_or_alternate_user(self):
        units = (_UTF16 * 260)()
        raw = (_MemoryVolume.known + "\0").encode("utf-16-le")
        C.memmove(units, raw, len(raw))

        def shell(_folder, flags, user, output):
            self.assertEqual((flags, user), (0x4600, None))
            output._obj.value = C.addressof(units)
            return 0

        free = Mock()
        with patch.object(appdata, "_windows_apis", return_value=appdata._Apis(shell, free)):
            self.assertEqual(_default_local_app_data(),
                             LocalAppDataRead(LocalAppDataStatus.CANDIDATE, _MemoryVolume.known))
        free.assert_called_once()

    def test_existing_fixture_complete_and_only_three_new_empty_directories_removed(self):
        v = _MemoryVolume()
        before = v.nodes.copy()
        _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        own = ("runner", "scratch", self.nonce)
        self.assertEqual(v.created, [own, own + ("Local",), own + ("Local", "PowerPlanManager")])
        self.assertEqual(v.deleted, v.created[::-1])
        self.assertEqual(v.nodes, before)
        self.assertFalse(v.handles)

    def test_unknown_owner_wrong_volume_reparse_or_real_profile_overlay_means_no_create(self):
        for condition in ("owner", "drive", "tags", "overlap", "absent"):
            v = _MemoryVolume()
            candidate = v.temp
            if condition == "owner":
                v.ops.same_user_owner.return_value = False
            elif condition == "drive":
                v.ports.dos_target.side_effect = lambda drive: v.device if drive == "C:" else "\\Device\\HarddiskVolume9"
                candidate = "D:\\runner\\scratch"
            elif condition == "tags":
                v.ports = replace(v.ports, directory=Mock(return_value=DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)))
            elif condition == "overlap":
                candidate = v.known + "\\PowerPlanManager\\Temp"
            else:
                del v.nodes[("runner", "scratch")]
            with self.subTest(condition=condition), self.assertRaises((AssertionError, path._Rejected)):
                _verify_fixture(v.ports, v.ops, candidate, self.nonce)
            self.assertFalse(v.created or v.deleted or v.handles)

    def test_definite_other_volume_is_distinct_from_unknown_and_owner_mismatch(self):
        for alias, expected in (("\\Device\\HarddiskVolume9", _Reason.NOT_SYSTEM_VOLUME),
                                ("\\Device\\Mup\\outside\\share", _Reason.TEMP_UNVERIFIED),
                                (None, _Reason.TEMP_UNVERIFIED)):
            v = _MemoryVolume()
            v.ports.dos_target.side_effect = lambda drive: v.device if drive == "C:" else alias
            with self.assertRaises(_Blocked) as failure:
                _verify_fixture(v.ports, v.ops, "D:\\scratch", self.nonce)
            self.assertIs(failure.exception.reason, expected)
            self.assertFalse(v.created or v.deleted or v.handles)
        for outcome, expected in ((False, _Reason.OWNER_UNVERIFIED), (_Blocked(_Reason.OWNER_MISMATCH), _Reason.OWNER_MISMATCH)):
            v = _MemoryVolume()
            if isinstance(outcome, Exception):
                v.ops.same_user_owner.side_effect = outcome
            else:
                v.ops.same_user_owner.return_value = outcome
            with self.assertRaises(_Blocked) as failure:
                _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
            self.assertIs(failure.exception.reason, expected)
            self.assertFalse(v.created or v.deleted or v.handles)

    def test_collision_is_not_owned_and_changed_object_never_deleted(self):
        v = _MemoryVolume()
        colliding = ("runner", "scratch", self.nonce)
        v.nodes[colliding] = 444
        with self.assertRaises(path._Rejected):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(v.nodes[colliding], 444)
        self.assertEqual(v.deleted, [])
        self.assertFalse(v.handles)

        v = _MemoryVolume()

        def changed(parent, name):
            node = v._child(parent, name)
            v.nodes[node] += 100
            return v.open_delete(parent, name)

        v.ops = replace(v.ops, open_delete=changed)
        with self.assertRaisesRegex(_Blocked, "^cleanup_unknown$"):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(v.deleted, [])
        self.assertFalse(v.handles)

    def test_failed_disposition_never_attempts_parent_deletion(self):
        v = _MemoryVolume()
        v.remove_allowed = False
        with self.assertRaisesRegex(_Blocked, "^cleanup_unknown$"):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(v.deleted, [v.created[-1]])
        self.assertFalse(v.handles)

    def test_owner_change_before_cleanup_stops_without_disposing_anything(self):
        v = _MemoryVolume()
        v.ops.same_user_owner.side_effect = [True, False, False]
        with self.assertRaisesRegex(_Blocked, "^cleanup_unknown$"):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(len(v.created), 3)
        self.assertEqual(v.deleted, [])
        self.assertFalse(v.handles)

    def test_native_fixture_create_is_exclusive_and_only_relative(self):
        def native(out, access, attr, io, *rest):
            attrs = C.cast(attr, C.POINTER(source._ObjectAttributes)).contents
            self.assertEqual(attrs.parent, 61)
            self.assertEqual(attrs.flags, 0x1040)
            name = attrs.name.contents
            self.assertEqual(C.string_at(name.buffer, name.length).decode("utf-16-le"), self.nonce)
            self.assertEqual((access, rest), (0x00100080, (None, 0, 3, 2, 0x21, None, 0)))
            C.cast(out, C.POINTER(_HANDLE)).contents.value = 62
            block = C.cast(io, C.POINTER(source._IoBlock)).contents
            block.result.status, block.information = 0, 2
            return 0

        self.assertEqual(_nt_fixture_open(native, Mock(), "create", 61, self.nonce), (0, 62, True))
        for candidate in ("..", "C:\\tmp", "Local\\PowerPlanManager", "Share:stream", "Existing"):
            never = Mock()
            with self.assertRaises(AssertionError):
                _nt_fixture_open(never, Mock(), "create", 61, candidate)
            never.assert_not_called()

    def test_descriptor_sid_bytes_are_compared_canonically_not_disclosed(self):
        good = b"\x01\x02\0\0\0\0\0\x05" + (21).to_bytes(4, "little") + (1000).to_bytes(4, "little")
        self.assertEqual(_owner_sid(good), "S-1-5-21-1000")
        self.assertIsNone(_owner_sid(good[:-1]))
        self.assertIsNone(_owner_sid(b"\x02" + good[1:]))

    def test_worker_declines_real_subprocess_without_the_separate_opt_in(self):
        result = subprocess.run(_command(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                timeout=20, close_fds=True, check=False, env=dict(os.environ, **{_FLAG: "0"}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "", ""))

    @patch.dict(os.environ, {_LOCATION: _FixtureLocation.RUNNER_TEMP.value})
    def test_worker_reports_only_fixed_reason_for_known_and_unknown_exceptions(self):
        v = _MemoryVolume()
        actual = path.SuppliedPathSample(path.SystemPathStatus.PARENT_ONLY)
        for problem, expected in ((_Blocked(_Reason.NOT_SYSTEM_VOLUME), _Reason.NOT_SYSTEM_VOLUME),
                                  (_Blocked(_Reason.OWNER_MISMATCH), _Reason.OWNER_MISMATCH),
                                  (_Blocked(_Reason.CLEANUP_UNKNOWN), _Reason.CLEANUP_UNKNOWN),
                                  (RuntimeError("D:\\sensitive S-1-5-21-123\n" + _evidence(actual.classification, _FixtureLocation.RUNNER_TEMP)), _Reason.OTHER)):
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch(__name__ + "._enabled", return_value=True), patch.object(sys, "argv", [__file__, _WORKER]), patch.object(
                    C, "WinDLL", create=True, return_value=Mock()), patch.object(
                    source, "_native_ports_from_libraries", return_value=v.ports), patch.object(
                    path, "classify_supplied_system_path", return_value=actual), patch(
                    __name__ + "._fixture_ops", return_value=v.ops), patch(__name__ + "._verify_fixture", side_effect=problem), patch.dict(
                    globals(), {"__name__": "__main__"}), redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(_worker(), 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), _failure_line(expected))

    @patch.dict(os.environ, {_LOCATION: _FixtureLocation.RUNNER_TEMP.value})
    def test_parent_keeps_red_failure_and_never_relays_arbitrary_worker_output(self):
        test = WindowsExistingSystemDirectoryFixtureTests("test_isolated_complete_directory_and_actual_host_profile_separately")
        marker = _evidence(path.SystemPathStatus.PARENT_ONLY, _FixtureLocation.RUNNER_TEMP)
        for code, stdout, stderr, reason in (
                (1, "", _failure_line(_Reason.NOT_SYSTEM_VOLUME), _Reason.NOT_SYSTEM_VOLUME),
                (1, "", _failure_line(_Reason.OWNER_MISMATCH), _Reason.OWNER_MISMATCH),
                (1, "", _failure_line(_Reason.CLEANUP_UNKNOWN), _Reason.CLEANUP_UNKNOWN),
                (1, "", "D:\\private user-sid \n" + marker, _Reason.OTHER),
                (1, "", _failure_line(_Reason.NOT_SYSTEM_VOLUME) * 2, _Reason.OTHER),
                (1, marker, _failure_line(_Reason.OWNER_MISMATCH), _Reason.OTHER),
                (0, marker, _failure_line(_Reason.OWNER_MISMATCH), _Reason.OTHER),
                (87, "", "", _Reason.NATIVE_PENDING)):
            capture = io.StringIO()
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], code, stdout, stderr)), redirect_stdout(capture):
                with self.assertRaises(AssertionError) as failed:
                    test.test_isolated_complete_directory_and_actual_host_profile_separately()
            self.assertEqual(str(failed.exception), _failure_line(reason).strip())
            self.assertEqual(capture.getvalue(), "")
        capture = io.StringIO()
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, marker, "")), redirect_stdout(capture):
            test.test_isolated_complete_directory_and_actual_host_profile_separately()
        self.assertEqual(capture.getvalue(), marker)

    def test_parent_rejects_success_from_the_wrong_explicit_location(self):
        test = WindowsExistingSystemDirectoryFixtureTests("test_isolated_complete_directory_and_actual_host_profile_separately")
        legacy = _evidence(path.SystemPathStatus.PARENT_ONLY, _FixtureLocation.RUNNER_TEMP)
        fixed = _evidence(path.SystemPathStatus.PARENT_ONLY, _FixtureLocation.KNOWN_FOLDER_TEMP)
        with patch.dict(os.environ, {_LOCATION: _FixtureLocation.KNOWN_FOLDER_TEMP.value}), \
                patch.object(subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0, legacy, ""),
                                                           subprocess.CompletedProcess([], 0, fixed, "")]), \
                redirect_stdout(io.StringIO()) as capture:
            with self.assertRaisesRegex(AssertionError, "^fixture_reason=other$"):
                test.test_isolated_complete_directory_and_actual_host_profile_separately()
            test.test_isolated_complete_directory_and_actual_host_profile_separately()
        self.assertEqual(capture.getvalue(), fixed)

    @patch.dict(os.environ, {_LOCATION: _FixtureLocation.RUNNER_TEMP.value})
    def test_parent_timeout_and_launch_error_suppress_command_or_partial_evidence(self):
        test = WindowsExistingSystemDirectoryFixtureTests("test_isolated_complete_directory_and_actual_host_profile_separately")
        for error, reason in ((subprocess.TimeoutExpired("D:\\private-command", 25, output=b"private evidence"), _Reason.WORKER_TIMEOUT),
                              (OSError("private command or path"), _Reason.OTHER)):
            with patch.object(subprocess, "run", side_effect=error), self.assertRaises(AssertionError) as failed:
                test.test_isolated_complete_directory_and_actual_host_profile_separately()
            self.assertEqual(str(failed.exception), _failure_line(reason).strip())
            self.assertTrue(failed.exception.__suppress_context__)


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER]:
        raise SystemExit(_worker())
    unittest.main()
