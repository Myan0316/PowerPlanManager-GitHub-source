"""GitHub-hosted-only directory mutation of a proven, owned scratch fixture.

No real PowerPlanManager directory is created or changed. No file contents,
user records or anchors are read. The production classifier has no writer.
"""

from collections import ChainMap
from contextlib import ExitStack, contextmanager
import ctypes as C
from dataclasses import dataclass, replace
import os
import re
import subprocess
import sys
import unittest
from unittest.mock import Mock
from uuid import uuid4

import support  # noqa: F401
from desktop import rule_profile_win_system_path as path, rule_profile_win_token as token
from desktop.rule_profile_binding import DirectoryIdentity
from desktop.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus
from desktop.rule_profile_win_localappdata import LocalAppDataRead, LocalAppDataStatus, _supported_spelling
import test_rule_profile_win_system_path as source


_U32, _HANDLE, _UTF16 = C.c_uint32, C.c_void_p, C.c_uint16
_WORKER = "--ppm-hosted-existing-directory-fixture-worker"
_NONCE = re.compile(r"ppm-system-path-[a-f0-9]{32}")
_FLAG = "PPM_CI_RULE_SYSTEM_EXISTING_FIXTURE"
_STATES = (path.SystemPathStatus.PARENT_ONLY, path.SystemPathStatus.OBSERVED_DIRECTORY)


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
            return _owner_sid(C.string_at(owner, nbytes)) == sid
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


def _check_child(ports, handle, previous, name):
    value = path._inspect(ports, handle)
    if value[:3] != (previous[0], previous[1] + (name,), previous[2]) or value[3] == previous[3]:
        raise AssertionError("fixture directory identity did not match its retained parent")
    return value


def _opened(ports, opener, retained, stack, parent, name, optional=False):
    return path._tracked_open(replace(ports, open_existing=opener), retained, stack, parent, name, optional=optional)


@contextmanager
def _runner_parent(ports, ops, candidate):
    inputs = path._inputs(_at_path(ports, candidate))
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
            if (path._inputs(_at_path(ports, candidate)) != inputs or not path._root_agrees(ports, root, device)
                    or any(path._inspect(ports, handle) != prior for handle, prior in retained.items())
                    or not ops.same_user_owner(parent)):
                raise AssertionError("runner temporary parent ownership or identity not verified")

        verify_parent()
        yield parent, retained, verify_parent
        verify_parent()


def _cleanup_owned(ports, ops, parent, retained, records):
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
                if not ops.delete_empty(handle):
                    raise AssertionError("owned fixture directory not confirmed empty and removed")
            if _opened(ports, ports.open_existing, seen, ancestors, current, name, optional=True) is not None:
                raise AssertionError("owned fixture name did not disappear after handle close")


def _verify_fixture(ports, ops, candidate, nonce):
    if type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise AssertionError("invalid randomized fixture identity")
    _, _, app_device, app_parts = path._inputs(ports)
    _, _, temp_device, temp_parts = path._inputs(_at_path(ports, candidate))
    actual = tuple(part.translate(path._FOLD_ASCII) for part in app_parts)
    scratch = tuple(part.translate(path._FOLD_ASCII) for part in temp_parts[:-1])
    common = min(len(actual), len(scratch))
    if app_device == temp_device and actual[:common] == scratch[:common]:
        raise AssertionError("runner temporary directory overlaps the real application directory")
    with _runner_parent(ports, ops, candidate) as (parent, retained, check):
        records = []
        uncertain_close = False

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
                    handle = _opened(creator, ops.create, seen, created, current, part)
                    identity = _check_child(ports, handle, seen[current], part)
                    if identity[3] in {item[3] for item in seen.values()}:
                        raise AssertionError("exclusive fixture create reused an object identity")
                    records.append((part, identity))
                    seen[handle], current = identity, handle
            local = candidate + "\\" + nonce + "\\Local"
            if path.classify_supplied_system_path(_at_path(ports, local)).classification is not path.SystemPathStatus.OBSERVED_DIRECTORY:
                raise AssertionError("the directory classifier did not observe the complete fixture")
            check()
        finally:
            # A failed structural identity match isn't a cleanup license; only
            # recorded exact identities get considered even after a partial setup.
            if records and not uncertain_close:
                check()
                _cleanup_owned(ports, ops, parent, retained, records)


def _enabled(environ=os.environ):
    mapped = ChainMap({"PPM_CI_RULE_PROFILE_CHILD_READ": environ.get(_FLAG)}, environ)
    return source.hosted._opted_in(mapped, sys.platform, C.sizeof(_HANDLE), source.sysconfig.get_platform())


def _command():
    return [sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER]


def _evidence(status):
    return ("PPM_NATIVE_RULE_SYSTEM_DIRECTORY_FIXTURE_PASS scope=isolated_empty_fixture "
            f"status=observed_directory cleanup=confirmed real_app_data={status.value}\n")


@unittest.skipUnless(_enabled(), "requires separate opt-in for an isolated hosted Windows directory fixture")
class WindowsExistingSystemDirectoryFixtureTests(unittest.TestCase):
    def test_isolated_complete_directory_and_actual_host_profile_separately(self):
        result = subprocess.run(_command(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                timeout=25, close_fds=True, check=False)
        self.assertEqual(result.returncode, 0, "isolated directory fixture was blocked or not verified")
        self.assertFalse(result.stderr, "isolated directory worker wrote to stderr")
        self.assertTrue(result.stdout in {_evidence(status) for status in _STATES}, "no exact fixture evidence")
        sys.stdout.write(result.stdout)


def _worker():
    if __name__ != "__main__" or sys.argv[1:] != [_WORKER] or not _enabled():
        return 2
    pending_exit = lambda: os._exit(87)
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    ntdll = C.WinDLL("ntdll.dll", winmode=0x800)
    advapi = C.WinDLL("advapi32.dll", winmode=0x800)
    ports = source._native_ports_from_libraries(kernel, ntdll, pending_exit)
    actual = path.classify_supplied_system_path(ports).classification
    if actual not in _STATES:
        return 1
    _verify_fixture(ports, _fixture_ops(kernel, ntdll, advapi, pending_exit), os.environ.get("RUNNER_TEMP"),
                    "ppm-system-path-" + uuid4().hex)
    if path.classify_supplied_system_path(ports).classification is not actual:
        return 1
    sys.stdout.write(_evidence(actual))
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
        with self.assertRaisesRegex(AssertionError, "identity changed"):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(v.deleted, [])
        self.assertFalse(v.handles)

    def test_failed_disposition_never_attempts_parent_deletion(self):
        v = _MemoryVolume()
        v.remove_allowed = False
        with self.assertRaisesRegex(AssertionError, "not confirmed empty and removed"):
            _verify_fixture(v.ports, v.ops, v.temp, self.nonce)
        self.assertEqual(v.deleted, [v.created[-1]])
        self.assertFalse(v.handles)

    def test_owner_change_before_cleanup_stops_without_disposing_anything(self):
        v = _MemoryVolume()
        v.ops.same_user_owner.side_effect = [True, False, False]
        with self.assertRaisesRegex(AssertionError, "ownership or identity"):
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


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER]:
        raise SystemExit(_worker())
    unittest.main()
