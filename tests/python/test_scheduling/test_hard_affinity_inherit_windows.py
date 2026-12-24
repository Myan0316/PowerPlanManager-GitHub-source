"""Hosted evidence: initial hard affinity inherited by one self-created child.

Scope is the idle test interpreter on one processor group. No application
paths, PID open, production launch or affinity code, elevation, or scheduler
sampling. The launcher exits before the child; success does not imply a
persistent lock or support for programs that relaunch themselves.
"""
import ctypes as C
from ctypes import wintypes
from contextlib import ExitStack
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

# An explicit repository test script, not cwd/PYTHONPATH, for both -I workers.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import support  # noqa: E402,F401
from test_scheduling import test_process_priority_windows as owned  # noqa: E402


_FLAG = "PPM_CI_OWNED_HARD_AFFINITY_INHERIT_TEST"
_LAUNCHER = "--ppm-owned-inherit-launcher"
_CHILD = "--ppm-owned-inherit-child"
_INHERIT_PARENT_AFFINITY = 0x00010000
_QUERY_AND_WAIT = 0x101000
_WAIT_SECONDS = 12
_MARKER = "PPM_NATIVE_OWNED_HARD_AFFINITY_INHERIT_PASS scope=single_group_initial_mask launcher=exited child=normal_exit"
_NONCE = re.compile("[0-9a-f]{32}")
_PACKET = re.compile(rb"([0-9a-f]{32}) ([1-9][0-9]{0,19}(?: [1-9][0-9]{0,19}){0,6})\n")
_H, _DWORD, _BOOL, _USHORT, _MASK = C.c_void_p, C.c_uint32, wintypes.BOOL, C.c_uint16, C.c_size_t
_INVALID_HANDLE = _H(-1).value


def _hosted():
    return (sys.platform == "win32" and C.sizeof(_H) == 8 and sysconfig.get_platform() == "win-amd64"
            and all(os.environ.get(key) == value for key, value in {
                "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
                "GITHUB_ACTIONS": "true", "CI": "true", _FLAG: "1",
            }.items()))


def _kernel():
    if not _hosted():
        raise unittest.SkipTest("native capability unavailable outside the hosted test")
    return C.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)


def _bind(kernel, name, args, result):
    return owned._bind(kernel, name, args, result)


def _command(role, folder, nonce):
    return [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(Path(__file__).resolve()),
            role, str(folder), nonce]


def _valid_handle(value):
    return type(value) is int and 0 < value < _INVALID_HANDLE


def _current(kernel):
    handle = _bind(kernel, "GetCurrentProcess", [], _H)()
    if handle != _INVALID_HANDLE:
        raise AssertionError("current-process pseudo handle was not verified")
    return handle


def _identity(kernel, handle):
    pid = _bind(kernel, "GetProcessId", [_H], _DWORD)(handle)
    stamps = [wintypes.FILETIME() for _ in range(4)]
    get_times = _bind(kernel, "GetProcessTimes", [_H] + [C.POINTER(wintypes.FILETIME)] * 4, _BOOL)
    owned._checked(get_times(handle, *(C.byref(stamp) for stamp in stamps)), "GetProcessTimes")
    created = (stamps[0].dwHighDateTime << 32) | stamps[0].dwLowDateTime
    if not pid or not created:
        raise AssertionError("process creation identity unavailable")
    return pid, created


def _masks(kernel, handle):
    groups = _bind(kernel, "GetActiveProcessorGroupCount", [], _USHORT)
    get_groups = _bind(kernel, "GetProcessGroupAffinity", [_H, C.POINTER(_USHORT), C.POINTER(_USHORT)], _BOOL)
    get_masks = _bind(kernel, "GetProcessAffinityMask", [_H, C.POINTER(_MASK), C.POINTER(_MASK)], _BOOL)
    if groups() != 1:
        raise AssertionError("requires one active processor group")
    count, group = _USHORT(1), _USHORT(0xFFFF)
    owned._checked(get_groups(handle, C.byref(count), C.byref(group)), "GetProcessGroupAffinity")
    if (count.value, group.value) != (1, 0):
        raise AssertionError("process is not exclusively in group zero")
    process, system = _MASK(), _MASK()
    owned._checked(get_masks(handle, C.byref(process), C.byref(system)), "GetProcessAffinityMask")
    if groups() != 1 or not process.value or process.value & ~system.value:
        raise AssertionError("invalid or changed single-group mask")
    return process.value, system.value


def _close(kernel, handle):
    close = _bind(kernel, "CloseHandle", [_H], _BOOL)
    owned._checked(close(handle), "CloseHandle on owned test handle")


def _assert_live(kernel, handle):
    if owned._wait_on(kernel, handle, 0) != owned._WAIT_TIMEOUT:
        raise AssertionError("held process is not live")


def _assert_job(kernel, job, handle):
    member = _BOOL()
    query = _bind(kernel, "IsProcessInJob", [_H, _H, C.POINTER(_BOOL)], _BOOL)
    owned._checked(query(handle, job, C.byref(member)), "IsProcessInJob")
    if not member.value:
        raise AssertionError("held process is not in the dedicated Job")


def _confirmed(kernel, job, handle, expected):
    _assert_live(kernel, handle)
    _assert_job(kernel, job, handle)
    identity = _identity(kernel, handle)
    masks = _masks(kernel, handle)
    _assert_live(kernel, handle)
    if _identity(kernel, handle) != identity or (identity, masks) != expected:
        raise AssertionError("held process identity or mask differs from its startup evidence")


def _normal_exit(kernel, handle):
    if owned._wait_on(kernel, handle, 5000) != owned._WAIT_OBJECT_0:
        raise AssertionError("owned process did not exit naturally within the bound")
    code = _DWORD(0xFFFFFFFF)
    get_exit = _bind(kernel, "GetExitCodeProcess", [_H, C.POINTER(_DWORD)], _BOOL)
    owned._checked(get_exit(handle, C.byref(code)), "GetExitCodeProcess")
    if code.value != 0:
        raise AssertionError("owned process exited with an unexpected status")


def _dispose_process(kernel, handle):
    # The outer ExitStack closes the Job first; retain any unsignalled handle
    # and fail rather than declare a cleanup that was never observed.
    state = owned._wait_on(kernel, handle, 5000)
    if state == owned._WAIT_TIMEOUT:
        state = owned._wait_on(kernel, handle, 15000)
    if state != owned._WAIT_OBJECT_0:
        raise AssertionError("owned test process exit unconfirmed")
    _close(kernel, handle)


def _duplicate_child(kernel, launcher, raw_child):
    if not _valid_handle(raw_child):
        raise AssertionError("invalid launcher-relative child handle")
    duplicate = _bind(kernel, "DuplicateHandle", [_H, _H, _H, C.POINTER(_H), _DWORD, _BOOL, _DWORD], _BOOL)
    output = _H()
    owned._checked(duplicate(launcher, raw_child, _current(kernel), C.byref(output), _QUERY_AND_WAIT, False, 0),
                   "DuplicateHandle of the test launcher's held child")
    if not _valid_handle(output.value) or output.value == launcher:
        raise AssertionError("unverified duplicate process handle")
    return output.value


def _spawn_child(kernel, argv):
    executable = sys.executable
    if (not os.path.isabs(executable) or type(argv) is not list or len(argv) != 10
            or argv != _command(_CHILD, Path(argv[-2]), argv[-1])):
        raise AssertionError("only the fixed self-test child may be started")
    create = _bind(kernel, "CreateProcessW", [C.c_wchar_p, C.c_wchar_p, _H, _H, _BOOL, _DWORD, _H,
                                             C.c_wchar_p, C.POINTER(owned._StartupInfo),
                                             C.POINTER(owned._ProcessInformation)], _BOOL)
    startup = owned._StartupInfo()
    startup.cb = C.sizeof(startup)
    info = owned._ProcessInformation()
    command = C.create_unicode_buffer(subprocess.list2cmdline(argv))
    owned._checked(create(executable, command, None, None, False,
                          _INHERIT_PARENT_AFFINITY | owned._CREATE_NO_WINDOW, None, None,
                          C.byref(startup), C.byref(info)), "CreateProcessW own normally started child")
    return info


def _select_own_mask(read, apply):
    original, system = read()
    if (type(original) is not int or type(system) is not int or not 0 < original <= system <= 0xFFFF_FFFF_FFFF_FFFF
            or original & ~system or original.bit_count() < 2 or read() != (original, system)):
        raise AssertionError("launcher does not have two stable eligible processors")
    bit = original & -original
    apply(bit)
    if read() != (bit, system):
        raise AssertionError("launcher mask was not confirmed")
    return bit, system


def _publish(folder, kind, nonce, *values):
    target = folder / kind
    pending = folder / (kind + ".pending")
    body = f"{nonce} {' '.join(map(str, values))}\n".encode("ascii")
    with pending.open("xb") as stream:
        stream.write(body)
    pending.rename(target)


def _decode(raw, nonce, count):
    match = _PACKET.fullmatch(raw)
    if match is None or match[1] != nonce.encode("ascii"):
        raise AssertionError("invalid owned test handshake")
    data = tuple(int(v) for v in match[2].split(b" "))
    if len(data) != count or any(not 0 < item <= 0xFFFF_FFFF_FFFF_FFFF for item in data):
        raise AssertionError("invalid owned test handshake fields")
    return data


def _await(folder, kind, nonce, count, *, live=lambda: None):
    deadline = monotonic() + _WAIT_SECONDS
    while monotonic() < deadline:
        live()
        try:
            raw = owned._read_proof(folder / kind, 193)
        except FileNotFoundError:
            sleep(0.025)
            continue
        except OSError as error:
            if getattr(error, "winerror", None) not in owned._SHARING_ERRORS:
                raise
            sleep(0.025)
            continue
        return _decode(raw, nonce, count)
    raise AssertionError("owned test handshake timed out")


def _launcher(kernel, folder, nonce):
    current = _current(kernel)
    identity = _identity(kernel, current)
    set_mask = _bind(kernel, "SetProcessAffinityMask", [_H, _MASK], _BOOL)
    bit, system = _select_own_mask(lambda: _masks(kernel, current),
                                  lambda mask: owned._checked(set_mask(current, mask), "SetProcessAffinityMask own launcher"))
    child = _spawn_child(kernel, _command(_CHILD, folder, nonce))
    with ExitStack() as owned_handles:
        if _valid_handle(child.hThread):
            owned_handles.callback(_close, kernel, child.hThread)
        if _valid_handle(child.hProcess):
            owned_handles.callback(_close, kernel, child.hProcess)
        if not _valid_handle(child.hThread) or not _valid_handle(child.hProcess):
            raise AssertionError("invalid created test child handles")
        _assert_live(kernel, child.hProcess)
        pid, created = _identity(kernel, child.hProcess)
        if pid != child.dwProcessId or _masks(kernel, current) != (bit, system):
            raise AssertionError("creation identity or launcher affinity changed")
        _publish(folder, "launcher-ready", nonce, *identity, child.hProcess, pid, created, bit, system)
        if _await(folder, "launcher-exit", nonce, 1) != (pid,):
            raise AssertionError("launcher exit did not reference its child")


def _child(kernel, folder, nonce):
    current = _current(kernel)
    identity = _identity(kernel, current)
    mask, system = _masks(kernel, current)
    if mask.bit_count() != 1:
        raise AssertionError("initial child mask was not one bit")
    _publish(folder, "child-first", nonce, *identity, mask, system)
    if _await(folder, "child-exit", nonce, 1) != (identity[0],):
        raise AssertionError("child exit did not reference itself")
    if _masks(kernel, current) != (mask, system) or _identity(kernel, current) != identity:
        raise AssertionError("child no longer showed the observed inherited mask")
    _publish(folder, "child-final", nonce, *identity, mask, system)


def _check(folder, nonce, kernel, job, launcher):
    _assert_live(kernel, launcher.hProcess)
    _assert_job(kernel, job, launcher.hProcess)
    launch_identity = _identity(kernel, launcher.hProcess)
    if launch_identity[0] != launcher.dwProcessId:
        raise AssertionError("retained launcher PID mismatch")
    la_pid, la_stamp, raw, pid, stamp, bit, system = _await(
        folder, "launcher-ready", nonce, 7, live=lambda: _assert_live(kernel, launcher.hProcess))
    if (la_pid, la_stamp) != launch_identity or pid == la_pid or bit.bit_count() != 1 or bit & ~system:
        raise AssertionError("launcher handshake did not describe a distinct allowed child")
    _confirmed(kernel, job, launcher.hProcess, (launch_identity, (bit, system)))
    return _duplicate_child(kernel, launcher.hProcess, raw), (pid, stamp, bit, system)


def _observe_until_exit(folder, nonce, kernel, job, launcher_handle, child_handle, record):
    pid, stamp, bit, system = record
    if _await(folder, "child-first", nonce, 4, live=lambda: _assert_live(kernel, child_handle)) != record:
        raise AssertionError("child's independent initial observation did not agree")
    expected = ((pid, stamp), (bit, system))
    _confirmed(kernel, job, child_handle, expected)
    _publish(folder, "launcher-exit", nonce, pid)
    _normal_exit(kernel, launcher_handle)
    _confirmed(kernel, job, child_handle, expected)  # same held object after launcher exit
    _publish(folder, "child-exit", nonce, pid)
    _normal_exit(kernel, child_handle)
    if _await(folder, "child-final", nonce, 4) != record:
        raise AssertionError("child's independent final observation did not agree")


def _native():
    from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                                  _ExtendedLimitInformation)
    kernel = _kernel()
    create_job = _bind(kernel, "CreateJobObjectW", [_H, C.c_wchar_p], _H)
    set_limits = _bind(kernel, "SetInformationJobObject", [_H, C.c_int, _H, _DWORD], _BOOL)
    with TemporaryDirectory(prefix="ppm-ci-affinity-inherit-") as directory:
        folder, nonce = Path(directory), uuid4().hex
        launcher, child_handle = owned._ProcessInformation(), None
        job = create_job(None, None)
        owned._checked(job, "CreateJobObjectW")
        try:
            limits = _ExtendedLimitInformation()
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | owned._JOB_LIMIT_ACTIVE_PROCESS
            limits.BasicLimitInformation.ActiveProcessLimit = 2
            owned._checked(set_limits(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                      C.byref(limits), C.sizeof(limits)), "SetInformationJobObject")
            owned._create_in_job(kernel, job, launcher, _command(_LAUNCHER, folder, nonce))
            child_handle, record = _check(folder, nonce, kernel, job, launcher)
            _observe_until_exit(folder, nonce, kernel, job, launcher.hProcess, child_handle, record)
        finally:
            # First close the one parent-owned Job before waiting other handles
            # even on failures. Never terminate a process outside the Job.
            with ExitStack() as cleanup:
                if _valid_handle(launcher.hThread):
                    cleanup.callback(_close, kernel, launcher.hThread)
                if _valid_handle(launcher.hProcess):
                    cleanup.callback(_dispose_process, kernel, launcher.hProcess)
                if _valid_handle(child_handle):
                    cleanup.callback(_dispose_process, kernel, child_handle)
                cleanup.callback(_close, kernel, job)
    print(_MARKER, flush=True)


@unittest.skipUnless(_hosted(), "requires separately opted-in GitHub-hosted Windows x64 inheritance acceptance")
class OwnedHardAffinityInheritanceWindowsAcceptance(unittest.TestCase):
    def test_only_own_child_initial_mask_survives_launcher_exit(self):
        if not _hosted():
            self.skipTest("requires separately opted-in GitHub-hosted Windows x64 inheritance acceptance")
        _native()


class InheritanceContractTests(unittest.TestCase):
    def test_group_mask_selection_only_changes_one_allowed_bit_after_two_reads(self):
        read = Mock(side_effect=[(12, 15), (12, 15), (4, 15)])
        apply = Mock()
        self.assertEqual(_select_own_mask(read, apply), (4, 15))
        apply.assert_called_once_with(4)
        for states in ([(1, 7)], [(9, 7)], [(3, 7), (3, 15)], [(3, 7), (7, 7)]):
            apply = Mock()
            with self.assertRaises(AssertionError):
                _select_own_mask(Mock(side_effect=states), apply)
            apply.assert_not_called()

    def test_unknown_launcher_readback_never_retries_or_restores(self):
        apply = Mock()
        with self.assertRaises(AssertionError):
            _select_own_mask(Mock(side_effect=[(3, 7), (3, 7), (2, 7)]), apply)
        apply.assert_called_once_with(1)

    def test_packet_binds_nonce_and_exact_bounded_positive_fields(self):
        nonce = "a" * 32
        self.assertEqual(_decode(f"{nonce} 31 52\n".encode(), nonce, 2), (31, 52))
        for tail in ("31 52 \n", "0 52\n", "31 52 extra\n", "31 52\n\n", "31 18446744073709551616\n"):
            with self.assertRaises(AssertionError):
                _decode((nonce + " " + tail).encode(), nonce, 2)
        with self.assertRaises(AssertionError):
            _decode((nonce + " 31 52\n").encode(), "b" * 32, 2)

    def test_create_packet_explicit_own_image_normal_no_shell_or_handle_inheritance(self):
        def create(image, command, security, thread, inherit, flags, environment, cwd, startup, out):
            self.assertEqual(image, sys.executable)
            self.assertIn(_CHILD, command.value)
            self.assertFalse(inherit)
            self.assertEqual(flags, owned._CREATE_NO_WINDOW | _INHERIT_PARENT_AFFINITY)
            self.assertEqual((security, thread, environment, cwd), (None, None, None, None))
            result = C.cast(out, C.POINTER(owned._ProcessInformation)).contents
            result.hProcess, result.hThread, result.dwProcessId = 21, 22, 34
            return 1

        export = Mock(side_effect=create)
        kernel = SimpleNamespace(CreateProcessW=export)
        folder, nonce = Path("a spaced directory"), "a" * 32
        self.assertEqual(_spawn_child(kernel, _command(_CHILD, folder, nonce)).dwProcessId, 34)
        with self.assertRaises(AssertionError):
            _spawn_child(kernel, _command(_LAUNCHER, folder, nonce))
        export.assert_called_once()

    def test_duplicate_same_contained_launcher_source_and_query_wait_only(self):
        def duplicate(source, foreign_handle, target, out, access, inherited, options):
            self.assertEqual((source, foreign_handle, target, access, inherited, options),
                             (11, 13, _INVALID_HANDLE, _QUERY_AND_WAIT, False, 0))
            C.cast(out, C.POINTER(_H)).contents.value = 17
            return 1

        export = Mock(side_effect=duplicate)
        kernel = SimpleNamespace(GetCurrentProcess=Mock(return_value=_INVALID_HANDLE), DuplicateHandle=export)
        self.assertEqual(_duplicate_child(kernel, 11, 13), 17)
        for invalid in (0, _INVALID_HANDLE, True, -1):
            with self.assertRaises(AssertionError):
                _duplicate_child(kernel, 11, invalid)
        export.assert_called_once()

    def test_direct_invocation_cannot_bind_native(self):
        name = "test_only_own_child_initial_mask_survives_launcher_exit"
        with patch(f"{__name__}._hosted", return_value=False), patch(f"{__name__}._kernel") as kernel:
            with self.assertRaises(unittest.SkipTest):
                getattr(OwnedHardAffinityInheritanceWindowsAcceptance(name), name)()
        kernel.assert_not_called()


    def test_outer_readback_uses_same_handle_before_and_after_launcher_exits(self):
        phases, record = Mock(), (13, 12345, 8, 15)
        phases.awaited.return_value = record
        with patch.multiple(__name__, _await=phases.awaited, _confirmed=phases.confirmed,
                            _publish=phases.publish, _normal_exit=phases.exited):
            _observe_until_exit("folder", "nonce", "kernel", 18, 20, 22, record)
        calls = [call[0] for call in phases.mock_calls]
        self.assertEqual(calls, ["awaited", "confirmed", "publish", "exited", "confirmed", "publish", "exited", "awaited"])
        self.assertEqual([call.args for call in phases.confirmed.call_args_list],
                         [("kernel", 18, 22, ((13, 12345), (8, 15)))] * 2)
        self.assertEqual([call.args for call in phases.exited.call_args_list], [("kernel", 20), ("kernel", 22)])

    def test_failed_after_launcher_readback_does_not_request_child_exit_or_retry(self):
        record = (13, 12345, 8, 15)
        phases = Mock()
        phases.awaited.return_value = record
        phases.confirmed.side_effect = [None, AssertionError("unknown retained child")]
        with patch.multiple(__name__, _await=phases.awaited, _confirmed=phases.confirmed,
                            _publish=phases.publish, _normal_exit=phases.exited):
            with self.assertRaisesRegex(AssertionError, "unknown retained child"):
                _observe_until_exit("folder", "nonce", "kernel", 18, 20, 22, record)
        phases.publish.assert_called_once_with("folder", "launcher-exit", "nonce", 13)
        phases.exited.assert_called_once_with("kernel", 20)
        phases.awaited.assert_called_once()

    def test_real_worker_dispatch_cannot_claim_evidence_without_opt_in(self):
        for role in (_LAUNCHER, _CHILD):
            env = dict(os.environ, **{_FLAG: "0"})
            folder = Path.cwd() / "ppm-ci-affinity-inherit-refusal"
            result = subprocess.run(_command(role, folder, "a" * 32), stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=20, env=env, close_fds=True, check=False)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b"", b""))

    def test_imported_dispatch_cannot_bind_native(self):
        with patch(f"{__name__}._hosted", return_value=True), patch(f"{__name__}._kernel") as kernel:
            self.assertEqual(_worker([_LAUNCHER, "test", "a" * 32]), 2)
        kernel.assert_not_called()


def _worker(args):
    if (__name__ != "__main__" or len(args) != 3 or args[0] not in (_LAUNCHER, _CHILD)
            or not _hosted() or not _NONCE.fullmatch(args[2])):
        return 2
    folder = Path(args[1])
    if not folder.is_absolute() or not folder.name.startswith("ppm-ci-affinity-inherit-"):
        return 2
    (_launcher if args[0] == _LAUNCHER else _child)(_kernel(), folder, args[2])
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] in ([_LAUNCHER], [_CHILD]):
        raise SystemExit(_worker(sys.argv[1:]))
    unittest.main()
