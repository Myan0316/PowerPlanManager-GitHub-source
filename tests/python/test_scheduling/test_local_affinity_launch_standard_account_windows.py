"""Standard Windows account acceptance for a held launch-path ACL observation.

An administrator (including the usual GitHub Windows image), split token,
synthetically restricted token, or unverifiable account is BLOCKED. Only an
explicitly approved isolated Windows VM may opt in. No permission is changed.
The positive reads the native system-volume winver.exe without executing it.
The negative creates and removes only a private empty fixture on the same
volume under the current standard account's verified LocalAppData Temp.
"""

from collections import ChainMap
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import ctypes as C
import io
from dataclasses import replace
import os
import re
import struct
import subprocess
import sys
import sysconfig
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from pathlib import Path

# Direct acceptance invocations use the same shared Python test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import support  # noqa: F401
from desktop.scheduling import local_affinity_launch_win_access as access
from desktop.rules import rule_profile_win_localappdata as local, rule_profile_win_system_path as binding, rule_profile_win_token as token
from test_rules import test_rule_profile_win_system_existing_fixture as fixture
from test_rules import test_rule_profile_win_system_path as system


_FLAG = "PPM_CI_AFFINITY_STANDARD_ACCOUNT_ACL_TEST"
_CONTROLLED = "PPM_APPROVED_ISOLATED_STANDARD_WINDOWS_VM"
_EXPECTED_SID = "PPM_EXPECTED_OWNED_STANDARD_ACCOUNT_SID"
_LOCAL_ACCOUNT = re.compile(r"S-1-5-21(?:-[0-9]{1,10}){4}")
_WORKER = "--ppm-owned-standard-account-acl-worker"
_PASS = ("PPM_NATIVE_AFFINITY_STANDARD_ACCOUNT_ACL_PASS "
         "scope=protected_system_exe_read_only writable_fixture=rejected cleaned=confirmed")
_PROTECTED = ("Windows", "System32", "winver.exe")
_DEVICE_SOURCE = re.compile(r"(\\Device\\HarddiskVolume[1-9][0-9]{0,9})\\Windows\\System32\\kernel32\.dll", re.I | re.ASCII)
_NONCE = re.compile(r"ppm-acl-[a-f0-9]{32}")
_U32, _BOOL, _H, _UTF16 = C.c_uint32, C.c_int32, C.c_void_p, C.c_uint16
_READ_CONTROL = 0x00020000
_TOKEN_DUPLICATE = 2
_SECURITY_IDENTIFICATION = 1  # Duplicate only for access queries; cannot impersonate.
_TOKEN_PRIVILEGES = 3
_TOKEN_ELEVATION_TYPE = 18
_TOKEN_IS_APP_CONTAINER = 29
_TOKEN_IMPERSONATION_LEVEL = 9
_BLOCKED = 3
_PENDING = 87
_BLOCK_REASONS = frozenset((
    'current_worker_identity_unavailable',
    'expected_owned_standard_account_sid_not_verified',
    'fixture_writability_not_independently_observed',
    'identification_token_unavailable',
    'invalid_owned_fixture_component',
    'invalid_token_privileges',
    'ordinary_standard_account_changed',
    'ordinary_standard_account_unavailable',
    'owned_empty_fixture_cleanup_unconfirmed',
    'owned_fixture_cleanup_unconfirmed',
    'owned_fixture_identity_unverified',
    'privilege_identity_unavailable',
    'privileged_token_not_supported',
    'protected_descriptor_release_unconfirmed',
    'protected_descriptor_unavailable',
    'protected_preinstalled_exe_access_not_verified',
    'relative_identity_unverified',
    'scratch_temp_not_on_protected_system_volume',
    'scratch_temp_owner_or_mapping_unverified',
    'scratch_temp_unavailable',
    'system_root_not_verified',
    'trusted_system32_mapping_unavailable',
    'unexpected_read_only_open',
    'unsupported_protected_descriptor',
    'unsupported_test_path',
    'ordinary_token_or_held_system_install_proof_unavailable',
))
_GENERIC_BLOCK = "BLOCKED: ordinary standard-account ACL test unavailable"
_HIGH_PRIVILEGES = ("SeRestorePrivilege", "SeTakeOwnershipPrivilege", "SeBackupPrivilege", "SeSecurityPrivilege",
                    "SeRelabelPrivilege", "SeDebugPrivilege", "SeTcbPrivilege", "SeLoadDriverPrivilege",
                    "SeCreateTokenPrivilege", "SeImpersonatePrivilege", "SeAssignPrimaryTokenPrivilege")


class _Blocked(Exception):
    pass


class _Luid(C.Structure):
    _fields_ = [("low", _U32), ("high", C.c_int32)]


def _enabled(environ=os.environ, platform=sys.platform, width=C.sizeof(_H), architecture=None):
    architecture = sysconfig.get_platform() if architecture is None else architecture
    if (platform, width, architecture, environ.get(_FLAG)) != ("win32", 8, "win-amd64", "1"):
        return False
    hosted_flag = ChainMap({"PPM_CI_RULE_PROFILE_CHILD_READ": "1"}, environ)
    return (system.hosted._opted_in(hosted_flag, platform, width, architecture)
            or (environ.get("GITHUB_ACTIONS") != "true" and environ.get(_CONTROLLED) == "1"))


def _command():
    return [sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype, function.argtypes = result, arguments
    return function


def _privileges(raw):
    if len(raw) < 4:
        raise _Blocked("invalid_token_privileges")
    count, = struct.unpack_from("<I", raw)
    if count > 64 or len(raw) != 4 + 12 * count:
        raise _Blocked("invalid_token_privileges")
    entries = {(lo, hi) for lo, hi, _ in struct.iter_unpack("<IiI", raw[4:])}
    if len(entries) != count:
        raise _Blocked("invalid_token_privileges")
    return entries  # Reject privilege presence, even when disabled.


def _ordinary_primary(t, held, process, thread, pid, lookup, restricted):
    token._require_no_thread_token(t, thread, (process, thread, held.value))
    sid = token._read_sid(t, held, token._TOKEN_USER)
    selected = {category: token._read_dword(t, held, category) for category in (
        token._TOKEN_TYPE, token._TOKEN_ELEVATION, _TOKEN_ELEVATION_TYPE, _TOKEN_IS_APP_CONTAINER, token._TOKEN_SESSION)}
    session = _U32(0xFFFFFFFF)
    if (t.kernel.ProcessIdToSessionId(pid, C.byref(session)) != 1 or session.value == 0xFFFFFFFF
            or selected != {token._TOKEN_TYPE: 1, token._TOKEN_ELEVATION: 0, _TOKEN_ELEVATION_TYPE: 1,
                            _TOKEN_IS_APP_CONTAINER: 0, token._TOKEN_SESSION: session.value}
            or sid in {"S-1-5-18", "S-1-5-19", "S-1-5-20"}
            or token._read_sid(t, held, token._TOKEN_INTEGRITY) != "S-1-16-8192"
            or restricted(held) != 0):
        raise _Blocked("ordinary_standard_account_unavailable")
    provisioned = os.environ.get(_EXPECTED_SID)
    if ((os.environ.get("GITHUB_ACTIONS") == "true" and not provisioned)
            or (provisioned is not None and (not _LOCAL_ACCOUNT.fullmatch(provisioned) or sid != provisioned))):
        raise _Blocked("expected_owned_standard_account_sid_not_verified")
    data, length = token._information(t, held, _TOKEN_PRIVILEGES, 772)
    got = _privileges(data.raw[:length])
    for name in _HIGH_PRIVILEGES:
        luid = _Luid()
        if lookup(None, name, C.byref(luid)) != 1:
            raise _Blocked("privilege_identity_unavailable")
        if (luid.low, luid.high) in got:
            raise _Blocked("privileged_token_not_supported")
    return sid, session.value


@contextmanager
def _verified_standard_query_token():
    # Same retained primary is independently checked before and after. No
    # privilege adjust, thread impersonation, restricted substitution or UAC.
    t = token._windows_apis()
    k, a = t.kernel, t.advapi
    lookup = _bind(a, "LookupPrivilegeValueW", _BOOL, C.c_wchar_p, C.c_wchar_p, C.POINTER(_Luid))
    duplicate = _bind(a, "DuplicateToken", _BOOL, _H, C.c_int32, C.POINTER(_H))
    has_group = _bind(a, "CheckTokenMembership", _BOOL, _H, _H, C.POINTER(_BOOL))
    restricted = _bind(a, "IsTokenRestricted", _BOOL, _H)
    process, thread, pid = k.GetCurrentProcess(), k.GetCurrentThread(), k.GetCurrentProcessId()
    if not process or not thread or not pid:
        raise _Blocked("current_worker_identity_unavailable")
    borrowed = (process, thread)
    token._require_no_thread_token(t, thread, borrowed)
    with ExitStack() as stack:
        primary, query = _H(), _H()
        if k.GetCurrentProcessId() != pid or a.OpenProcessToken(process, token._TOKEN_QUERY | _TOKEN_DUPLICATE,
                                                                C.byref(primary)) != 1:
            raise _Blocked("ordinary_standard_account_unavailable")
        token._owned(primary, borrowed)
        stack.callback(token._close, t, primary)
        expected = _ordinary_primary(t, primary, process, thread, pid, lookup, restricted)
        if duplicate(primary, _SECURITY_IDENTIFICATION, C.byref(query)) != 1:
            raise _Blocked("identification_token_unavailable")
        token._owned(query, borrowed + (primary.value,))
        stack.callback(token._close, t, query)
        # Synthetic SID *constant for a known group*, not a synthetic user or token.
        admins = C.create_string_buffer(bytes((1, 2, 0, 0, 0, 0, 0, 5)) + struct.pack("<II", 32, 544))
        member = _BOOL(-1)
        if (has_group(query, admins, C.byref(member)) != 1 or member.value != 0
                or token._read_dword(t, query, token._TOKEN_TYPE) != 2
                or token._read_dword(t, query, _TOKEN_IMPERSONATION_LEVEL) != _SECURITY_IDENTIFICATION
                or token._read_sid(t, query, token._TOKEN_USER) != expected[0]
                or token._read_dword(t, query, token._TOKEN_SESSION) != expected[1]):
            raise _Blocked("ordinary_standard_account_unavailable")
        yield query.value
        if _ordinary_primary(t, primary, process, thread, pid, lookup, restricted) != expected:
            raise _Blocked("ordinary_standard_account_changed")


def _device_port(ports):
    path = ports.mapped_system_dll()
    matched = _DEVICE_SOURCE.fullmatch(path) if type(path) is str else None
    if matched is None:
        raise _Blocked("trusted_system32_mapping_unavailable")
    return matched[1].lower()


def _open_read_control(nt_create, on_pending, parent, name):
    def readonly(out, request, attrs, io, alloc, attributes, share, disposition, options, ea, ea_length):
        if (request, share, disposition, options) != (0x00100080, 3, 1, 0x00200020):
            raise _Blocked("unexpected_read_only_open")
        return nt_create(out, request | _READ_CONTROL, attrs, io, alloc, attributes, 1,
                         disposition, options, ea, ea_length)

    return system._nt_open(readonly, on_pending, parent, name)


def _name_components(expected):
    return ((isinstance(expected, tuple)) and 1 <= len(expected) <= 23
            and all(type(part) is str and "\\" not in part and local._supported_spelling("C:\\" + part)
                    for part in expected))


@contextmanager
def _pinned(ports, native, nt_create, on_pending, device, parts, executable):
    if not _name_components(parts) or (executable and parts != _PROTECTED):
        raise _Blocked("unsupported_test_path")
    retained, parent, baseline, ids = {}, None, None, set()
    with ExitStack() as cleanup:
        opener = replace(ports, open_existing=lambda p, n: _open_read_control(nt_create, on_pending, p, n))
        for depth, name in enumerate((device + "\\", *parts)):
            handle = binding._tracked_open(opener, retained, cleanup, parent, name)
            folder = not executable or depth < len(parts)
            value = access._entry(native, handle, folder)
            if depth == 0:
                if value.parts or access._root_type(native, handle, value.volume_guid) != device + "\\":
                    raise _Blocked("system_root_not_verified")
                baseline = value
            if (value.parts != parts[:depth] or value.volume_guid != baseline.volume_guid
                    or value.serial != baseline.serial or value.id in ids):
                raise _Blocked("relative_identity_unverified")
            ids.add(value.id)
            retained[handle], parent = value, handle
        yield retained


def _temp_parts(ports, device):
    # On an admitted disposable standard-user VM only, ask the Shell for its
    # LocalAppData spelling. No caller paths, alternatives, paths from env,
    # or mkdir on the actual AppData path. Temp must already exist and be owned.
    seen = local.locate_local_app_data()
    if seen.status is not local.LocalAppDataStatus.CANDIDATE:
        raise _Blocked("scratch_temp_unavailable")
    path = seen._candidate
    if type(path) is not str or len(path) >= 4096 or not local._supported_spelling(path):
        raise _Blocked("scratch_temp_unavailable")
    mapped = ports.dos_target(path[:2])
    if type(mapped) is not str or mapped.lower() != device:
        raise _Blocked("scratch_temp_not_on_protected_system_volume")
    result = tuple(path[3:].split("\\")) + ("Temp",)
    if not _name_components(result) or len(result) > 21 or result[0].lower() in {"windows", "program files", "program files (x86)"}:
        raise _Blocked("scratch_temp_unavailable")
    return result


def _fixture_create(nt_create, on_pending, parent, name, directory):
    if (not binding._handle_valid(parent) or type(directory) is not bool
            or (directory and not _NONCE.fullmatch(name)) or (not directory and name != "Probe.exe")):
        raise _Blocked("invalid_owned_fixture_component")
    encoded = name.encode("utf-16-le")
    wire = (_UTF16 * (len(encoded) // 2 + 1))()
    C.memmove(wire, encoded, len(encoded))
    view = system._UnicodeString(len(encoded), C.sizeof(wire), wire)
    attrs = system._ObjectAttributes(C.sizeof(system._ObjectAttributes), parent, C.pointer(view), 0x1040, None, None)
    out, iosb = _H(), system._io_block()
    raw = nt_create(C.byref(out), 0x00130080, C.byref(attrs), C.byref(iosb),
                    None, 0, 1, 2, 0x20 | (1 if directory else 0x40), None, 0)
    status = system._completed(raw, on_pending, out, iosb, attrs, view, wire)
    return status, out.value, status == 0 and iosb.result.status == 0 and iosb.information == 2


def _delete_owned(ops, native, handle, value, directory):
    if access._entry(native, handle, directory) != value or not ops.delete_empty(handle):
        raise _Blocked("owned_empty_fixture_cleanup_unconfirmed")


def _writable_fixture(ports, ops, native, nt_create, on_pending, device, query):
    temp = _temp_parts(ports, device)
    with _pinned(ports, native, nt_create, on_pending, device, temp, False) as parent_chain:
        temp_handle = next(reversed(parent_chain))
        if not ops.same_user_owner(temp_handle) or _temp_parts(ports, device) != temp:
            raise _Blocked("scratch_temp_owner_or_mapping_unverified")
        name = "ppm-acl-" + uuid4().hex
        known = dict(parent_chain)
        with ExitStack() as singular_fixture:
            for directory, part in ((True, name), (False, "Probe.exe")):
                previous = next(reversed(known))
                opener = replace(ports, open_existing=lambda p, n: _fixture_create(nt_create, on_pending, p, n, directory))
                handle = binding._tracked_open(opener, known, singular_fixture, previous, part)
                value, parent_value = access._entry(native, handle, directory), known[previous]
                if (value.parts != parent_value.parts + (part,) or value.serial != parent_value.serial
                        or value.volume_guid != parent_value.volume_guid or any(item.id == value.id for item in known.values())):
                    raise _Blocked("owned_fixture_identity_unverified")
                singular_fixture.callback(_delete_owned, ops, native, handle, value, directory)
                known[handle] = value
            owned_dir = tuple(known)[-2]
            status, _ = access._descriptor_observation(native, owned_dir, query, access.DiskObjectRole.PROTECTED_INSTALL_DIRECTORY)
            overall = access.observe_held_install_chain(tuple(known), len(known) - 2, query, apis_factory=lambda: native)
            if status is not access.AccessObservation.MUTATION_ALLOWED or overall is not status:
                raise _Blocked("fixture_writability_not_independently_observed")
        # Observe exact absence relative to the original held parent after the
        # deletion handles closed; never delete through a name.
        opener = replace(ports, open_existing=lambda p, n: _open_read_control(nt_create, on_pending, p, n))
        with ExitStack() as closing:
            if binding._tracked_open(opener, parent_chain, closing, temp_handle, name, optional=True) is not None:
                raise _Blocked("owned_fixture_cleanup_unconfirmed")


def _require_simple_descriptors(native, handles):
    # Accept only classic allow/deny ACE shapes in this test. Conditional,
    # callback, object-specific or unbounded DACLs are not positive evidence.
    for handle in handles:
        descriptor = _H()
        status = native.get_security(handle, 1, 7, None, None, None, None, C.byref(descriptor))
        if type(status) is not int or status != 0 or not descriptor.value:
            raise _Blocked("protected_descriptor_unavailable")
        try:
            total = native.descriptor_length(descriptor)
            present, acl, defaulted = _BOOL(-1), _H(), _BOOL(-1)
            if (native.valid_descriptor(descriptor) != 1 or not 20 <= total < 65536
                    or native.get_dacl(descriptor, C.byref(present), C.byref(acl), C.byref(defaulted)) != 1
                    or present.value != 1 or not acl.value):
                raise _Blocked("unsupported_protected_descriptor")
            offset = acl.value - descriptor.value
            if not 20 <= offset <= total - 8:
                raise _Blocked("unsupported_protected_descriptor")
            revision, _, size, count, _ = struct.unpack("<BBHHH", C.string_at(acl, 8))
            if revision not in (2, 4) or not 8 <= size <= total - offset or not 0 < count <= 128:
                raise _Blocked("unsupported_protected_descriptor")
            ace = 8
            for _ in range(count):
                if ace > size - 4:
                    raise _Blocked("unsupported_protected_descriptor")
                kind, _, nbytes = struct.unpack("<BBH", C.string_at(acl.value + ace, 4))
                # ACCESS_ALLOWED_ACE_TYPE or ACCESS_DENIED_ACE_TYPE only.
                if kind not in (0, 1) or not 16 <= nbytes <= size - ace:
                    raise _Blocked("unsupported_protected_descriptor")
                ace += nbytes
        finally:
            if native.local_free(descriptor) is not None:
                raise _Blocked("protected_descriptor_release_unconfirmed")


def _exercise(query):
    pending_exit = lambda: os._exit(_PENDING)
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    ntdll = C.WinDLL("ntdll.dll", winmode=0x800)
    advapi = C.WinDLL("advapi32.dll", winmode=0x800)
    ports = system._native_ports_from_libraries(kernel, ntdll, pending_exit)
    native = access._windows_apis()
    device = _device_port(ports)
    with _pinned(ports, native, ntdll.NtCreateFile, pending_exit, device, _PROTECTED, True) as held:
        _require_simple_descriptors(native, tuple(held))
        if (access.observe_held_install_chain(tuple(held), 1, query, apis_factory=lambda: native)
                is not access.AccessObservation.NO_MUTATION_RIGHT_OBSERVED or _device_port(ports) != device):
            raise _Blocked("protected_preinstalled_exe_access_not_verified")
        _require_simple_descriptors(native, tuple(held))
    _writable_fixture(ports, fixture._fixture_ops(kernel, ntdll, advapi, pending_exit),
                      native, ntdll.NtCreateFile, pending_exit, device, query)


def _worker():
    if __name__ != "__main__" or sys.argv[1:] != [_WORKER] or not _enabled():
        return 2
    try:
        with _verified_standard_query_token() as query:
            _exercise(query)
    except _Blocked as error:
        print("BLOCKED: " + str(error), file=sys.stderr)
        return _BLOCKED
    except Exception:
        print("BLOCKED: ordinary_token_or_held_system_install_proof_unavailable", file=sys.stderr)
        return _BLOCKED
    print(_PASS, flush=True)
    return 0


@unittest.skipUnless(_enabled(), "requires separate opt-in on an authorized isolated Windows standard-account VM")
class StandardAccountHeldLaunchAclWindowsTests(unittest.TestCase):
    def test_protected_installed_exe_read_only_and_private_writable_fixture_rejected(self):
        if not _enabled():
            self.skipTest("requires separate opt-in on an authorized isolated Windows standard-account VM")
        try:
            result = subprocess.run(_command(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                    timeout=25, close_fds=True, check=False)
        except subprocess.TimeoutExpired:
            raise self.failureException("BLOCKED: isolated ACL worker timed out") from None
        except (OSError, UnicodeError):
            raise self.failureException(_GENERIC_BLOCK) from None
        if result.returncode == 0 and result.stdout == _PASS + "\n" and result.stderr == "":
            sys.stdout.write(result.stdout)
            return
        if result.returncode == _BLOCKED and result.stdout == "":
            for reason in _BLOCK_REASONS:
                if result.stderr == "BLOCKED: " + reason + "\n":
                    self.fail("BLOCKED: " + reason)
        if result.returncode == _PENDING and result.stdout == "" and result.stderr == "":
            self.fail("BLOCKED: unexpected pending native file open")
        self.fail(_GENERIC_BLOCK)


class StandardAccountHeldLaunchAclContractTests(unittest.TestCase):
    def test_account_gate_requires_explicit_controlled_vm_or_correct_hosted_windows(self):
        env = {_FLAG: "1", _CONTROLLED: "1"}
        self.assertTrue(_enabled(env, "win32", 8, "win-amd64"))
        self.assertFalse(_enabled(env, "linux", 8, "linux-x86_64"))
        self.assertFalse(_enabled({_FLAG: "1"}, "win32", 8, "win-amd64"))
        self.assertFalse(_enabled({**env, "GITHUB_ACTIONS": "true"}, "win32", 8, "win-amd64"))

    def test_privilege_parser_retains_disabled_privilege_ids_and_rejects_bad_lengths(self):
        one = struct.pack("<I", 1) + struct.pack("<IiI", 17, 0, 0)
        self.assertEqual(_privileges(one), {(17, 0)})
        for raw in (one[:-1], one + b"\0", b"", struct.pack("<I", 2) + one[4:] * 2):
            with self.assertRaises(_Blocked):
                _privileges(raw)


    def test_real_primary_must_be_ordinary_and_privilege_presence_not_just_enablement(self):
        t, handle = Mock(), _H(30)
        t.kernel.ProcessIdToSessionId.side_effect = lambda pid, out: C.cast(out, C.POINTER(_U32)).__setitem__(0, 0) or 1
        wanted = {token._TOKEN_TYPE: 1, token._TOKEN_ELEVATION: 0, _TOKEN_ELEVATION_TYPE: 1,
                  _TOKEN_IS_APP_CONTAINER: 0, token._TOKEN_SESSION: 0}
        sid = "S-1-5-21-1-2-3-1234"
        def lookup(machine, name, out):
            C.cast(out, C.POINTER(_Luid)).contents.low = 11
            return 1
        empty = C.create_string_buffer(struct.pack("<I", 0))
        absent = Mock(return_value=0)
        with patch.dict(os.environ, {_EXPECTED_SID: sid}), patch.object(token, "_require_no_thread_token"), patch.object(
                token, "_read_dword", side_effect=lambda api, val, field: wanted[field]), patch.object(
                token, "_read_sid", side_effect=lambda api, val, field: sid if field == token._TOKEN_USER else "S-1-16-8192"), patch.object(
                token, "_information", return_value=(empty, 4)) as privileges:
            self.assertEqual(_ordinary_primary(t, handle, 1, 2, 3, lookup, absent), (sid, 0))
            raw = C.create_string_buffer(struct.pack("<I", 1) + struct.pack("<IiI", 11, 0, 0))
            privileges.return_value = raw, 16
            with self.assertRaisesRegex(_Blocked, "privileged_token"):
                _ordinary_primary(t, handle, 1, 2, 3, lookup, absent)
            wanted[token._TOKEN_ELEVATION] = 1
            privileges.reset_mock()
            with self.assertRaisesRegex(_Blocked, "ordinary_standard_account"):
                _ordinary_primary(t, handle, 1, 2, 3, lookup, absent)
            privileges.assert_not_called()

    def test_conditional_ace_blocks_and_releases_security_buffer(self):
        descriptor = C.create_string_buffer(64)
        address, acl = C.addressof(descriptor), C.addressof(descriptor) + 24
        struct.pack_into("<BBHHH", descriptor, 24, 2, 0, 24, 1, 0)
        struct.pack_into("<BBH", descriptor, 32, 9, 0, 16)
        def get_security(*args):
            C.cast(args[-1], C.POINTER(_H)).contents.value = address
            return 0
        def dacl(ptr, present, acl_out, defaulted):
            C.cast(present, C.POINTER(_BOOL)).contents.value = 1
            C.cast(acl_out, C.POINTER(_H)).contents.value = acl
            return 1
        native = Mock(get_security=Mock(side_effect=get_security), get_dacl=Mock(side_effect=dacl),
                      valid_descriptor=Mock(return_value=1), descriptor_length=Mock(return_value=64),
                      local_free=Mock(return_value=None))
        with self.assertRaisesRegex(_Blocked, "unsupported_protected_descriptor"):
            _require_simple_descriptors(native, (3,))
        native.local_free.assert_called_once()

    def test_read_control_packet_only_existing_and_no_write_or_delete_sharing(self):
        def raw(output, request, attrs, iosb, alloc, flags, share, disposition, options, ea, ea_length):
            self.assertEqual((request, alloc, flags, share, disposition, options, ea, ea_length),
                             (0x00120080, None, 0, 1, 1, 0x00200020, None, 0))
            value = C.cast(attrs, C.POINTER(system._ObjectAttributes)).contents
            self.assertEqual((value.parent, value.flags), (20, 0x40))
            C.cast(output, C.POINTER(_H)).contents.value = 21
            result = C.cast(iosb, C.POINTER(system._IoBlock)).contents
            result.result.status, result.information = 0, 1
            return 0

        self.assertEqual(_open_read_control(raw, Mock(), 20, "winver.exe"), (0, 21, True))

    def test_worker_command_without_optin_really_refuses_before_discovery(self):
        result = subprocess.run(_command(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                env=dict(os.environ, **{_FLAG: "0"}), timeout=10, close_fds=True, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "", ""))


    def test_worker_result_redacts_paths_sids_and_candidate_marker_on_every_failure(self):
        case = StandardAccountHeldLaunchAclWindowsTests(
            "test_protected_installed_exe_read_only_and_private_writable_fixture_rejected")
        private = r"C:\private\lab" + " S-1-5-21-1-2-3-1943 " + _PASS + "\n"
        attempts = (
            subprocess.CompletedProcess([], 0, _PASS + "\n", private),
            subprocess.CompletedProcess([], 0, private, ""),
            subprocess.CompletedProcess([], 3, "", "BLOCKED: invented_reason_that_might_contain_sensitive_data\n"),
            subprocess.CompletedProcess([], 3, private, "BLOCKED: ordinary_standard_account_unavailable\n"),
            subprocess.CompletedProcess([], 3, "", "BLOCKED: ordinary_standard_account_unavailable\n"),
            subprocess.CompletedProcess([], 87, private, private),
            subprocess.TimeoutExpired(private, 25, output=private, stderr=private),
            OSError(private),
            UnicodeError(private),
        )
        for item in attempts:
            sent, received = io.StringIO(), io.StringIO()
            with patch(f"{__name__}._enabled", return_value=True), patch.object(
                    subprocess, "run", **({"side_effect": item} if isinstance(item, Exception) else {"return_value": item})), redirect_stdout(sent), redirect_stderr(received):
                with self.assertRaises(AssertionError) as failure:
                    case.test_protected_installed_exe_read_only_and_private_writable_fixture_rejected()
            self.assertEqual((sent.getvalue(), received.getvalue()), ("", ""))
            for forbidden in (r"C:\private", "S-1-5-21", _PASS, "invented_reason"):
                self.assertNotIn(forbidden, str(failure.exception))
        genuine = _PASS + "\n"
        output = io.StringIO()
        with patch(f"{__name__}._enabled", return_value=True), patch.object(
                subprocess, "run", return_value=subprocess.CompletedProcess([], 0, genuine, "")), redirect_stdout(output):
            case.test_protected_installed_exe_read_only_and_private_writable_fixture_rejected()
        self.assertEqual(output.getvalue(), genuine)

    def test_protected_mapping_is_own_system32_spelling_not_other_devices(self):
        ports = Mock()
        ports.mapped_system_dll.return_value = "\\Device\\HarddiskVolume3\\Windows\\System32\\kernel32.dll"
        self.assertEqual(_device_port(ports), "\\device\\harddiskvolume3")
        for candidate in ("C:\\Windows\\System32\\kernel32.dll", "\\Device\\Mup\\server\\Windows\\System32\\kernel32.dll",
                          "\\Device\\HarddiskVolume3\\OtherWindows\\System32\\kernel32.dll"):
            ports.mapped_system_dll.return_value = candidate
            with self.assertRaises(_Blocked):
                _device_port(ports)


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER]:
        raise SystemExit(_worker())
    unittest.main()
