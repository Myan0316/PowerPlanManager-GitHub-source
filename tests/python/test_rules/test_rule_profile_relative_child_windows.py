"""Hosted-only A1 probe: one known system child relative to an already-open root.

No user paths, enumeration or creation. This is not production directory
authority and cannot rule out an ABA change between observations.
"""

from collections import ChainMap
from contextlib import contextmanager, redirect_stdout
import ctypes
from dataclasses import dataclass, replace
import io
import os
import re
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

import support  # noqa: F401  test path bootstrap

from desktop.rules.rule_profile_binding import DirectoryIdentity
from desktop.rules.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus
from test_rules import test_rule_profile_volume_root_windows as fixture


_STATUS_PENDING = 0x103
_NAME_NOT_FOUND = 0xC0000034
_FILE_OPENED = 1
_CHILD = "Windows"
_ABSENT = re.compile(r"ppm-ci-absent-[a-f0-9]{32}")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_UTF16 = ctypes.c_uint16
_U32 = ctypes.c_uint32
_STATUS = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_WORKER_ENTRY = "--ppm-hosted-system-child-worker"
_WORKER_TIMEOUT = 20
_WORKER_PENDING_EXIT = 87
_PASS_MARKER = "PPM_NATIVE_RULE_PROFILE_CHILD_PASS scope=existing_system_child sibling=not_found writes=none"


def _opted_in(environ, platform, width, architecture):
    child_flag = {"PPM_CI_RULE_PROFILE_ROOT_READ": environ.get("PPM_CI_RULE_PROFILE_CHILD_READ")}
    return fixture._opted_in(ChainMap(child_flag, environ), platform, width, architecture)


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("max_length", ctypes.c_uint16), ("buffer", ctypes.POINTER(_UTF16))]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("length", _U32), ("root_directory", _HANDLE), ("object_name", ctypes.POINTER(_UnicodeString)),
                ("attributes", _U32), ("security_descriptor", ctypes.c_void_p), ("security_qos", ctypes.c_void_p)]


class _IoResult(ctypes.Union):
    _fields_ = [("status", _STATUS), ("reserved", ctypes.c_void_p)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("result", _IoResult), ("information", ctypes.c_size_t)]


@dataclass(frozen=True, repr=False)
class _OpenResult:
    status: int
    handle: int | None
    completion_status: int | None = None
    information: int | None = None


def _valid_handle(handle):
    return type(handle) is int and 0 < handle < fixture._INVALID_HANDLE


def _invoke_open(create_file, parent, name, on_pending):
    if parent is None:
        if type(name) is not str or not name.endswith("\\") or not fixture._LOCAL_TARGET.fullmatch(name[:-1]):
            raise AssertionError("only the verified direct NT device root may be opened")
    elif not _valid_handle(parent) or type(name) is not str or (name != _CHILD and not _ABSENT.fullmatch(name)):
        raise AssertionError("only the fixed synthetic single components may be opened")

    encoded = name.encode("utf-16-le")
    if len(encoded) + 2 > 0xFFFF:
        raise AssertionError("native name length exceeds the bounded representation")
    buffer = (_UTF16 * (len(encoded) // 2 + 1))()
    ctypes.memmove(buffer, encoded, len(encoded))
    object_name = _UnicodeString(len(encoded), ctypes.sizeof(buffer), buffer)
    attrs = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent, ctypes.pointer(object_name),
                              0x40, None, None)  # OBJ_CASE_INSENSITIVE only; no inheritable handle.
    output, io = _HANDLE(), _IoStatusBlock(_IoResult(-1), ctypes.c_size_t(-1).value)
    # FILE_READ_ATTRIBUTES | SYNCHRONIZE. FILE_OPEN, never create. Share
    # read/write only. OPEN_REPARSE_POINT | SYNCHRONOUS_IO_NONALERT; the
    # FILE_DIRECTORY_FILE combination is not documented, so check type after.
    raw = create_file(ctypes.byref(output), 0x00100080, ctypes.byref(attrs), ctypes.byref(io),
                      None, 0, 3, 1, 0x00200020, None, 0)
    if type(raw) is not int or not -(2 ** 31) <= raw < 2 ** 31:
        raise AssertionError("invalid NTSTATUS width or type")
    status = raw & 0xffffffff
    if status == _STATUS_PENDING:
        # A pending result is not expected from this synchronous operation.
        # Abort this dedicated native test process while its buffers are live;
        # do not unwind and free an IOSB that a device could still fill in.
        on_pending()
        raise AssertionError("unexpected pending NT open")
    if status != 0:
        # On immediate failure trust the call's status, not the IOSB, and do
        # not treat an anomalous output value as ownership of a live handle.
        return _OpenResult(status, output.value)
    return _OpenResult(status, output.value, io.result.status, io.information)


@contextmanager
def _owned_nt_open(open_nt, close, parent, name, reserved):
    result = open_nt(parent, name)
    if result.status != 0 or not _valid_handle(result.handle) or result.handle in reserved:
        raise AssertionError(f"read-only NT directory open not verified (status 0x{result.status:08x})")
    try:
        if result.completion_status != 0 or result.information != _FILE_OPENED:
            raise AssertionError("NT open completion did not confirm exactly FILE_OPENED")
        yield result.handle
    finally:
        if not close(result.handle):
            raise AssertionError("closing the owned NT directory handle was not confirmed")


def _identity(ports, handle, path):
    observed = ports.inspect_root(handle)
    if observed.status is not DirectoryReadStatus.OBSERVED or observed._identity is None:
        raise AssertionError(f"directory metadata was not verified: {observed.status.value}")
    item = observed._identity
    if item.path.translate(_ASCII_LOWER) != path.translate(_ASCII_LOWER):
        raise AssertionError("open handle did not name the expected exact directory")
    return item


def _prove_relative_child(ports, open_nt, drive, absent):
    if type(drive) is not str or not fixture._DOS_DRIVE.fullmatch(drive) or type(absent) is not str or not _ABSENT.fullmatch(absent):
        raise AssertionError("invalid hosted test selector")
    guid, device = fixture._binding(ports, drive)
    win_root = ports.open_root(guid)
    if not _valid_handle(win_root):
        raise AssertionError("Win32 reference root handle unavailable")
    try:
        baseline = _identity(ports, win_root, guid)
        if ports.filesystem(win_root) != "NTFS":
            raise AssertionError("Win32 reference root was not NTFS")
        # NtCreateFile documents its own previously acquired directory handle
        # as RootDirectory. Match this independent root to the Win32 root.
        with _owned_nt_open(open_nt, ports.close, None, device + "\\", (win_root,)) as nt_root:
            if _identity(ports, nt_root, guid) != baseline or ports.filesystem(nt_root) != "NTFS":
                raise AssertionError("the native root did not match the Win32 reference root")
            with _owned_nt_open(open_nt, ports.close, nt_root, _CHILD, (win_root, nt_root)) as child:
                leaf = _identity(ports, child, guid + _CHILD)
                if leaf.volume_serial != baseline.volume_serial or leaf.file_id == baseline.file_id:
                    raise AssertionError("the child was not a distinct object on the same volume")

                missing = open_nt(nt_root, absent)
                if missing.status == 0 and _valid_handle(missing.handle) and missing.handle not in (win_root, nt_root, child):
                    # A collision does not establish absence. Close this known
                    # successful open without inspecting or claiming its type.
                    if not ports.close(missing.handle):
                        raise AssertionError("closing the unexpected owned collision handle failed")
                if missing.status != _NAME_NOT_FOUND or missing.handle is not None:
                    raise AssertionError(f"single-component absence not verified (status 0x{missing.status:08x})")

                again, again_device = fixture._binding(ports, drive)
                if again.lower() != guid.lower() or again_device != device:
                    raise AssertionError("root mapping changed during the hosted observation")
                if (_identity(ports, win_root, guid) != baseline
                        or _identity(ports, nt_root, guid) != baseline
                        or _identity(ports, child, guid + _CHILD) != leaf):
                    raise AssertionError("the retained directory observations changed")
    finally:
        if not ports.close(win_root):
            raise AssertionError("closing the Win32 reference root was not confirmed")


@unittest.skipUnless(_opted_in(os.environ, sys.platform, ctypes.sizeof(_HANDLE), sysconfig.get_platform()),
                     "requires separately opted-in hosted Windows x64 read-only child test")
class WindowsRelativeDirectoryChildTests(unittest.TestCase):
    def test_existing_system_child_and_uncreated_sibling(self):
        _run_hosted_child_worker()


def _worker_command():
    return [sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER_ENTRY]


def _run_hosted_child_worker():
    # subprocess.run kills and waits for this explicitly-owned child on its
    # communication timeout. The worker doesn't launch any descendants.
    try:
        result = subprocess.run(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=_WORKER_TIMEOUT, close_fds=True, check=False)
    except subprocess.TimeoutExpired:
        raise AssertionError("the dedicated native worker timed out") from None
    except (OSError, UnicodeError):
        raise AssertionError("could not obtain the dedicated native worker result") from None
    if result.returncode == _WORKER_PENDING_EXIT:
        raise AssertionError("the dedicated native worker stopped on unexpected pending I/O")
    if result.returncode != 0 or result.stderr != "" or result.stdout != _PASS_MARKER + "\n":
        raise AssertionError("the dedicated native worker did not return exact successful evidence")
    # Do not synthesize, or forward partial output from a failed worker.
    sys.stdout.write(result.stdout)


def _native_worker():
    # This mode is only entered by the standalone script in a new interpreter;
    # calling a test method directly or importing this module cannot enter it.
    if (__name__ != "__main__" or sys.argv[1:] != [_WORKER_ENTRY]
            or not _opted_in(os.environ, sys.platform, ctypes.sizeof(_HANDLE), sysconfig.get_platform())):
        return 2

    def on_pending():
        # Native buffers must remain live until the dedicated worker exits.
        # The unittest runner lives in a different process and observes this exit.
        os._exit(_WORKER_PENDING_EXIT)

    nt = ctypes.WinDLL("ntdll.dll", winmode=0x800)
    create_file = nt.NtCreateFile
    create_file.restype = _STATUS
    create_file.argtypes = [ctypes.POINTER(_HANDLE), _U32, ctypes.POINTER(_ObjectAttributes),
                            ctypes.POINTER(_IoStatusBlock), ctypes.c_void_p, _U32, _U32,
                            _U32, _U32, ctypes.c_void_p, _U32]
    _prove_relative_child(fixture._native_ports(),
                          lambda parent, name: _invoke_open(create_file, parent, name, on_pending),
                          os.environ.get("SystemDrive"),
                          "ppm-ci-absent-" + uuid4().hex)
    print(_PASS_MARKER, flush=True)
    return 0


class RelativeDirectoryChildContractTests(unittest.TestCase):
    guid = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
    device = "\\Device\\HarddiskVolume3"
    absent = "ppm-ci-absent-" + "a" * 32
    root = DirectoryIdentity(guid, 9, bytes(range(16)), 0x10)
    child = DirectoryIdentity(guid + _CHILD, 9, bytes(range(1, 17)), 0x10)

    def fixture(self):
        reads = {11: self.root, 20: self.root, 30: self.child}
        ports = fixture._Ports(Mock(return_value=self.device), Mock(return_value=self.guid), Mock(return_value=3),
                              Mock(return_value=11), Mock(return_value="NTFS"),
                              Mock(side_effect=lambda handle: DirectoryRead(DirectoryReadStatus.OBSERVED, reads[handle])),
                              Mock(return_value=1))
        opens = [_OpenResult(0, 20, 0, 1), _OpenResult(0, 30, 0, 1), _OpenResult(_NAME_NOT_FOUND, None)]
        return ports, reads, opens

    def run_proof(self, ports, opens):
        opener = Mock(side_effect=opens)
        _prove_relative_child(ports, opener, "C:", self.absent)
        return [call.args for call in opener.call_args_list]

    def test_only_fixed_child_and_never_created_sibling_under_same_held_parent(self):
        ports, _, opens = self.fixture()
        self.assertEqual(self.run_proof(ports, opens), [(None, self.device.lower() + "\\"),
                                                       (20, _CHILD), (20, self.absent)])
        self.assertEqual([call.args for call in ports.inspect_root.call_args_list], [(11,), (20,), (30,)] * 2)
        self.assertEqual([call.args for call in ports.close.call_args_list], [(30,), (20,), (11,)])

    def test_wrong_type_reparse_id_or_name_fail_without_trying_the_sibling(self):
        for alternative in (None, replace(self.child, path=self.guid + "other"),
                            replace(self.child, file_id=self.root.file_id), replace(self.child, volume_serial=10)):
            ports, reads, opens = self.fixture()
            if alternative is None:
                ports = replace(ports, inspect_root=Mock(side_effect=[DirectoryRead(DirectoryReadStatus.OBSERVED, self.root)] * 2
                                       + [DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)]))
            else:
                reads[30] = alternative
            opener = Mock(side_effect=opens)
            with self.assertRaises(AssertionError):
                _prove_relative_child(ports, opener, "C:", self.absent)
            self.assertEqual(opener.call_count, 2)
            self.assertEqual([call.args for call in ports.close.call_args_list], [(30,), (20,), (11,)])

    def test_absence_is_only_exact_name_not_found_with_no_output(self):
        for wrong in (_OpenResult(0xC000003A, None), _OpenResult(0xC0000022, None), _OpenResult(0xC0000043, None),
                      _OpenResult(0xC000050B, None), _OpenResult(0xC0000056, None), _OpenResult(_NAME_NOT_FOUND, 77)):
            ports, _, opens = self.fixture()
            opens[-1] = wrong
            with self.assertRaisesRegex(AssertionError, "absence not verified"):
                self.run_proof(ports, opens)
            self.assertEqual([call.args for call in ports.close.call_args_list], [(30,), (20,), (11,)])
        ports, _, opens = self.fixture()
        opens[-1] = _OpenResult(0, 77, 0, 1)
        with self.assertRaisesRegex(AssertionError, "absence not verified"):
            self.run_proof(ports, opens)
        self.assertEqual([call.args for call in ports.close.call_args_list], [(77,), (30,), (20,), (11,)])

    def test_wrong_completion_reused_handle_root_drift_or_failed_close_prevent_pass(self):
        for changed, closes in ((_OpenResult(0, 30, -1, 1), [(30,), (20,), (11,)]),
                                (_OpenResult(0, 30, 0, 2), [(30,), (20,), (11,)]),
                                (_OpenResult(0, 20, 0, 1), [(20,), (11,)])):
            ports, _, opens = self.fixture()
            opens[1] = changed
            with self.assertRaises(AssertionError):
                self.run_proof(ports, opens)
            self.assertEqual([call.args for call in ports.close.call_args_list], closes)
        ports, _, opens = self.fixture()
        ports.inspect_root.side_effect = [DirectoryRead(DirectoryReadStatus.OBSERVED, item)
                                         for item in (self.root, self.root, self.child, replace(self.root, volume_serial=10))]
        with self.assertRaisesRegex(AssertionError, "observations changed"):
            self.run_proof(ports, opens)
        ports, _, opens = self.fixture()
        ports.close.side_effect = [0, 1, 1]
        with self.assertRaisesRegex(AssertionError, "closing the owned NT"):
            self.run_proof(ports, opens)
        self.assertEqual([call.args for call in ports.close.call_args_list], [(30,), (20,), (11,)])

    def test_invoke_exact_native_abi_and_does_not_use_stale_iosb_on_failure(self):
        def raw(out, access, attrs_pointer, io_pointer, *rest):
            attrs = ctypes.cast(attrs_pointer, ctypes.POINTER(_ObjectAttributes)).contents
            name = attrs.object_name.contents
            self.assertEqual((attrs.length, attrs.root_directory, attrs.attributes), (ctypes.sizeof(attrs), 20, 0x40))
            self.assertIsNone(attrs.security_descriptor)
            self.assertIsNone(attrs.security_qos)
            self.assertEqual((name.length, name.max_length), (14, 16))
            self.assertEqual(ctypes.string_at(name.buffer, name.length).decode("utf-16-le"), "Windows")
            self.assertEqual((access, rest), (0x00100080, (None, 0, 3, 1, 0x00200020, None, 0)))
            io = ctypes.cast(io_pointer, ctypes.POINTER(_IoStatusBlock)).contents
            io.result.status, io.information = 0, 1
            ctypes.cast(out, ctypes.POINTER(_HANDLE)).contents.value = 30
            return 0

        if ctypes.sizeof(_HANDLE) == 8:
            self.assertEqual((ctypes.sizeof(_UnicodeString), ctypes.sizeof(_ObjectAttributes), ctypes.sizeof(_IoStatusBlock)),
                             (16, 48, 16))
            self.assertEqual((_UnicodeString.buffer.offset, _ObjectAttributes.root_directory.offset,
                              _ObjectAttributes.object_name.offset, _ObjectAttributes.attributes.offset,
                              _IoStatusBlock.information.offset), (8, 8, 16, 24, 8))
        self.assertEqual(_invoke_open(raw, 20, _CHILD, Mock()), _OpenResult(0, 30, 0, 1))
        missing = _invoke_open(Mock(return_value=_STATUS(_NAME_NOT_FOUND).value), 20, self.absent, Mock())
        self.assertEqual(missing, _OpenResult(_NAME_NOT_FOUND, None))

    def test_unsafe_spelling_and_pending_are_not_ordinary_opens(self):
        raw = Mock(return_value=_STATUS_PENDING)
        for parent, name in ((None, "\\??\\C:\\"), (None, self.device + "\\Windows"),
                             (20, ".."), (20, "Windows\\System32"), (20, "\\\\server\\share"),
                             (20, "Windows:stream"), (None, "\\Device\\Mup\\server\\share")):
            with self.assertRaises(AssertionError):
                _invoke_open(raw, parent, name, Mock())
        raw.assert_not_called()
        abort = Mock()
        with self.assertRaisesRegex(AssertionError, "unexpected pending"):
            _invoke_open(raw, 20, _CHILD, abort)
        abort.assert_called_once_with()

    def test_existing_root_opt_in_does_not_implicitly_enable_child(self):
        env = {"RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
               "GITHUB_ACTIONS": "true", "CI": "true", "PPM_CI_RULE_PROFILE_ROOT_READ": "1"}
        self.assertFalse(_opted_in(env, "win32", 8, "win-amd64"))
        env["PPM_CI_RULE_PROFILE_CHILD_READ"] = "1"
        self.assertTrue(_opted_in(env, "win32", 8, "win-amd64"))
        self.assertFalse(_opted_in({**env, "RUNNER_ENVIRONMENT": "self-hosted"}, "win32", 8, "win-amd64"))

    def test_direct_method_uses_only_one_isolated_subprocess_and_forwards_original_marker(self):
        stdout = io.StringIO()
        worker_result = subprocess.CompletedProcess([], 0, _PASS_MARKER + "\n", "")
        test = WindowsRelativeDirectoryChildTests("test_existing_system_child_and_uncreated_sibling")
        with patch.object(subprocess, "run", return_value=worker_result) as spawn, patch.object(
                fixture, "_native_ports", side_effect=AssertionError("parent loaded Win32")) as native, redirect_stdout(stdout):
            test.test_existing_system_child_and_uncreated_sibling()
        spawn.assert_called_once_with([sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER_ENTRY],
                                      stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=20,
                                      close_fds=True, check=False)
        native.assert_not_called()
        self.assertEqual(stdout.getvalue(), worker_result.stdout)

    def test_worker_failure_pending_timeout_or_bad_marker_never_affect_parent_or_forward_evidence(self):
        emitted = _PASS_MARKER + "\n"
        for code, output, stderr, message in (
                (_WORKER_PENDING_EXIT, emitted, "", "unexpected pending"),
                (1, emitted, "an unapproved worker trace", "did not return"),
                (0, "", "", "did not return"),
                (0, emitted * 2, "", "did not return"),
                (0, emitted, "extra worker diagnostics", "did not return")):
            with self.subTest(code=code, message=message):
                forwarded = io.StringIO()
                with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], code, output, stderr)), redirect_stdout(forwarded):
                    with self.assertRaisesRegex(AssertionError, message):
                        _run_hosted_child_worker()
                self.assertEqual(forwarded.getvalue(), "")
        for fail, message in ((subprocess.TimeoutExpired("mock", 20, output=emitted.encode()), "timed out"),
                              (OSError("private launch details"), "could not obtain")):
            forwarded = io.StringIO()
            with patch.object(subprocess, "run", side_effect=fail), redirect_stdout(forwarded):
                with self.assertRaisesRegex(AssertionError, message):
                    _run_hosted_child_worker()
            self.assertEqual(forwarded.getvalue(), "")

    def test_imported_worker_entry_cannot_invoke_native_even_if_flag_and_argv_are_set(self):
        with patch.object(sys, "argv", [__file__, _WORKER_ENTRY]), patch(
                __name__ + "._opted_in", return_value=True), patch.object(
                ctypes, "WinDLL", create=True, side_effect=AssertionError("native DLL load from imported entry")) as native:
            self.assertEqual(_native_worker(), 2)
        native.assert_not_called()

    def test_actual_worker_command_refuses_without_hosted_opt_in(self):
        # Exercises script dispatch in a real second process, with a negative
        # flag so it never loads Windows APIs, even on an opted-in CI runner.
        env = dict(os.environ, PPM_CI_RULE_PROFILE_CHILD_READ="0")
        result = subprocess.run(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=20, close_fds=True, env=env, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "", ""))


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER_ENTRY]:
        raise SystemExit(_native_worker())
    unittest.main()
