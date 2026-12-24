"""CI-only native proof for one child this test owns; never a product writer."""

import ctypes
from ctypes import wintypes
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4


_NORMAL = 0x00000020
_BELOW_NORMAL = 0x00004000
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_JOB_LIST_ATTRIBUTE = 0x00020000 | 13  # WinBase.h input flag + ProcThreadAttributeJobList
_JOB_LIMIT_ACTIVE_PROCESS = 0x00000008
_ERROR_INSUFFICIENT_BUFFER = 122
_SHARING_ERRORS = (32, 33)  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x00000102
_WAIT_FAILED = 0xFFFFFFFF
_CLEANUP_WAIT_MS = 5_000
_FINAL_CLEANUP_WAIT_MS = 35_000

_DWORD = ctypes.c_uint32
_VOID = ctypes.c_void_p
_WIDE = ctypes.c_wchar_p


class _StartupInfo(ctypes.Structure):
    _fields_ = ([('cb', _DWORD)]
                + [(name, _WIDE) for name in ('lpReserved', 'lpDesktop', 'lpTitle')]
                + [(name, _DWORD) for name in ('dwX', 'dwY', 'dwXSize', 'dwYSize', 'dwXCountChars',
                                               'dwYCountChars', 'dwFillAttribute', 'dwFlags')]
                + [('wShowWindow', ctypes.c_uint16), ('cbReserved2', ctypes.c_uint16)]
                + [(name, _VOID) for name in ('lpReserved2', 'hStdInput', 'hStdOutput', 'hStdError')])


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [('StartupInfo', _StartupInfo), ('lpAttributeList', _VOID)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [('hProcess', _VOID), ('hThread', _VOID), ('dwProcessId', _DWORD), ('dwThreadId', _DWORD)]

# Atomic publication by the idle child prevents a partial marker from appearing
# as its ready message. Once ready, it does not make scheduling calls at all.
_CHILD = """
from pathlib import Path
import os
import sys
ready, nonce = Path(sys.argv[1]), sys.argv[2]
pending = ready.with_suffix('.pending')
pending.write_bytes(f'{nonce} {os.getpid()}\\n'.encode('ascii'))
pending.replace(ready)
"""


def _windows_ci(environ, platform, pointer_size):
    return (platform == "win32" and pointer_size == 8
            and environ.get("GITHUB_ACTIONS") == "true" and environ.get("CI") == "true"
            and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and environ.get("PPM_CI_OWNED_PRIORITY_TEST") == "1"
            and environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64")


def _wait_for_proof(pid, live, marker, nonce):
    until = time.monotonic() + 10
    expected = f"{nonce} {pid}\n".encode("ascii")
    while time.monotonic() < until:
        if not live():
            raise AssertionError("owned child exited before proving startup")
        try:
            proof = _read_proof(marker, len(expected) + 1)
        except FileNotFoundError:
            time.sleep(0.02)
            continue
        except OSError as error:
            if getattr(error, "winerror", None) not in _SHARING_ERRORS:
                raise
            time.sleep(0.02)
            continue
        if proof != expected:
            raise AssertionError("wrong owned child startup proof")
        return
    raise AssertionError("owned child startup proof timed out")


def _read_proof(marker, limit):
    if os.name != "nt":
        with marker.open("rb") as stream:
            return stream.read(limit)

    # The CRT's open() may reduce distinct Windows denial reasons to EACCES.
    # Read only the owned marker, sharing rename/delete, and preserve the
    # Win32 error so the caller retries only a sharing or byte-lock conflict.
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
    open_file = _bind(kernel, "CreateFileW", [_WIDE, _DWORD, _DWORD, _VOID, _DWORD, _DWORD, _VOID], _VOID)
    read_file = _bind(kernel, "ReadFile", [_VOID, _VOID, _DWORD, ctypes.POINTER(_DWORD), _VOID], wintypes.BOOL)
    close = _bind(kernel, "CloseHandle", [_VOID], wintypes.BOOL)
    handle = open_file(str(marker), 0x80000000, 0x7, None, 3, 0x80, None)
    _checked(handle not in (None, ctypes.c_void_p(-1).value), "CreateFileW(owned startup proof)")
    try:
        buffer = ctypes.create_string_buffer(limit)
        count = _DWORD()
        _checked(read_file(handle, buffer, limit, ctypes.byref(count), None), "ReadFile(owned startup proof)")
        if count.value > limit:
            raise AssertionError("invalid owned startup proof length")
        return buffer.raw[:count.value]
    finally:
        try:
            _checked(close(handle), "CloseHandle(owned startup proof)")
        except OSError as error:
            # A close failure is not proof that another open would be safe.
            # Preserve Win32 diagnostics without entering the read retry path.
            raise RuntimeError("owned startup proof handle close unconfirmed") from error


def _run_owned_round(test, observe, set_priority, expected_pid):
    # The held launch handle is stable, but read/set is NOT atomic against an
    # unrelated OS writer. This round is confined to our idle, disposable child.
    pid, created, initial = observe()
    test.assertEqual(pid, expected_pid)
    test.assertGreater(created, 0)
    test.assertEqual(initial, _NORMAL)
    for before, after in ((_NORMAL, _BELOW_NORMAL), (_BELOW_NORMAL, _NORMAL)):
        test.assertEqual(observe(), (pid, created, before))
        set_priority(after)
        test.assertEqual(observe(), (pid, created, after))


def _bind(kernel, name, args, result):
    fn = getattr(kernel, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def _checked(ok, operation):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error(), operation)


def _wait_on(kernel, process, timeout):
    wait = _bind(kernel, "WaitForSingleObject", [_VOID, _DWORD], _DWORD)
    status = wait(process, timeout)
    _checked(status != _WAIT_FAILED, "WaitForSingleObject")
    return status


def _dispose_owned(*, wait, terminate, close_job, close_process):
    try:
        if wait(0) == _WAIT_TIMEOUT:
            try:
                terminate()
            except OSError:
                # The process may already have exited, or TerminateProcess
                # may fail. An independently kill-on-close job owns it anyway.
                pass
    finally:
        try:
            close_job()
        finally:
            state = wait(_CLEANUP_WAIT_MS)
            if state == _WAIT_TIMEOUT:
                # Retain the same handle for a second bounded observation even
                # if job close failed. Python may never have reached its timer.
                state = wait(_FINAL_CLEANUP_WAIT_MS)
            if state != _WAIT_OBJECT_0:
                raise AssertionError("owned process exit not confirmed; handle not released")
            close_process()


def _create_in_job(kernel, job, child, argv):
    initialize = _bind(kernel, "InitializeProcThreadAttributeList",
                       [_VOID, _DWORD, _DWORD, ctypes.POINTER(ctypes.c_size_t)], wintypes.BOOL)
    update = _bind(kernel, "UpdateProcThreadAttribute",
                   [_VOID, _DWORD, ctypes.c_size_t, _VOID, ctypes.c_size_t, _VOID, _VOID], wintypes.BOOL)
    delete = _bind(kernel, "DeleteProcThreadAttributeList", [_VOID], None)
    create = _bind(kernel, "CreateProcessW", [_WIDE, _WIDE, _VOID, _VOID, wintypes.BOOL, _DWORD,
                                              _VOID, _WIDE, ctypes.POINTER(_StartupInfoEx),
                                              ctypes.POINTER(_ProcessInformation)], wintypes.BOOL)
    size = ctypes.c_size_t()
    if (initialize(None, 1, 0, ctypes.byref(size))
            or ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER or not 0 < size.value <= 65536):
        raise AssertionError("invalid process startup attribute buffer size")
    word = ctypes.sizeof(ctypes.c_size_t)
    buffer = (ctypes.c_size_t * ((size.value + word - 1) // word))()
    attrs = ctypes.cast(buffer, _VOID)
    _checked(initialize(attrs, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
    try:
        jobs = (_VOID * 1)(job)
        _checked(update(attrs, 0, _JOB_LIST_ATTRIBUTE, jobs, ctypes.sizeof(jobs), None, None),
                 "UpdateProcThreadAttribute(JOB_LIST)")
        info = _StartupInfoEx()
        info.StartupInfo.cb = ctypes.sizeof(info)
        info.lpAttributeList = attrs
        cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        _checked(create(sys.executable, cmdline, None, None, False,
                        _NORMAL | _CREATE_NO_WINDOW | _EXTENDED_STARTUPINFO_PRESENT,
                        None, None, ctypes.byref(info), ctypes.byref(child)),
                 "CreateProcessW in containment job")
    finally:
        delete(attrs)


def _native_calls(kernel, handle):

    ptr_time = ctypes.POINTER(wintypes.FILETIME)
    pid_for_handle = _bind(kernel, "GetProcessId", [_VOID], _DWORD)
    times = _bind(kernel, "GetProcessTimes", [_VOID, ptr_time, ptr_time, ptr_time, ptr_time], wintypes.BOOL)
    get_priority = _bind(kernel, "GetPriorityClass", [_VOID], _DWORD)
    set_priority = _bind(kernel, "SetPriorityClass", [_VOID, _DWORD], wintypes.BOOL)

    def observe():
        if _wait_on(kernel, handle, 0) != _WAIT_TIMEOUT:
            raise AssertionError("owned process handle no longer live")
        pid = pid_for_handle(handle)
        if not pid:
            raise ctypes.WinError(ctypes.get_last_error())
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not times(handle, *(ctypes.byref(value) for value in (created, exited, kernel_time, user_time))):
            raise ctypes.WinError(ctypes.get_last_error())
        priority = get_priority(handle)
        if not priority:
            raise ctypes.WinError(ctypes.get_last_error())
        return pid, (created.dwHighDateTime << 32) | created.dwLowDateTime, priority

    def write(priority):
        if priority not in (_NORMAL, _BELOW_NORMAL):
            raise AssertionError("priority outside the CI-only pair")
        if not set_priority(handle, priority):
            raise ctypes.WinError(ctypes.get_last_error())

    return observe, write


@unittest.skipUnless(_windows_ci(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p)),
                     "requires explicit opt-in on GitHub hosted Windows x64")
class NativeWindowsPriorityTests(unittest.TestCase):
    def test_owned_child_normal_below_normal_and_restored(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
        from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                                      _ExtendedLimitInformation)

        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        create_job = _bind(kernel, "CreateJobObjectW", [_VOID, _WIDE], _VOID)
        set_limits = _bind(kernel, "SetInformationJobObject", [_VOID, ctypes.c_int, _VOID, _DWORD], wintypes.BOOL)
        in_job = _bind(kernel, "IsProcessInJob", [_VOID, _VOID, ctypes.POINTER(wintypes.BOOL)], wintypes.BOOL)
        terminate = _bind(kernel, "TerminateProcess", [_VOID, _DWORD], wintypes.BOOL)
        close = _bind(kernel, "CloseHandle", [_VOID], wintypes.BOOL)
        with TemporaryDirectory(prefix="ppm-ci-priority-") as folder:
            marker = Path(folder) / "started"
            nonce = uuid4().hex
            child = _ProcessInformation()
            job = create_job(None, None)  # unnamed and non-inheritable
            _checked(job, "CreateJobObjectW")
            try:
                limits = _ExtendedLimitInformation()
                limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_LIMIT_ACTIVE_PROCESS
                limits.BasicLimitInformation.ActiveProcessLimit = 1
                _checked(set_limits(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                    ctypes.byref(limits), ctypes.sizeof(limits)), "SetInformationJobObject")
                _create_in_job(kernel, job, child,
                               [sys.executable, "-I", "-S", "-c", _CHILD + "import time\ntime.sleep(30)\n",
                                str(marker), nonce])
                membership = wintypes.BOOL()
                _checked(in_job(child.hProcess, job, ctypes.byref(membership)), "IsProcessInJob")
                self.assertTrue(membership.value, "owned process not contained by the dedicated job")
                _wait_for_proof(child.dwProcessId, lambda: _wait_on(kernel, child.hProcess, 0) == _WAIT_TIMEOUT,
                                marker, nonce)
                observe, write = _native_calls(kernel, child.hProcess)
                _run_owned_round(self, observe, write, child.dwProcessId)
            finally:
                # If readback or restoration failed, never blindly write again;
                # exit the disposable child even when it did not finish startup.
                try:
                    if child.hProcess:
                        _dispose_owned(wait=lambda ms: _wait_on(kernel, child.hProcess, ms),
                                       terminate=lambda: _checked(terminate(child.hProcess, 1), "TerminateProcess"),
                                       close_job=lambda: _checked(close(job), "CloseHandle(job)"),
                                       close_process=lambda: _checked(close(child.hProcess), "CloseHandle(process)"))
                    else:
                        _checked(close(job), "CloseHandle(empty job)")
                finally:
                    if child.hThread:
                        _checked(close(child.hThread), "CloseHandle(primary thread)")
            # Existing build discovery isn't verbose. Emit positive evidence
            # only after both native readbacks and verified process cleanup.
            print("PPM_NATIVE_PRIORITY_CI_PASS initial=normal changed=below_normal restored=normal child=closed",
                  flush=True)


class NativePriorityContractTests(unittest.TestCase):
    @staticmethod
    def windows_error(code):
        error = PermissionError(13, "simulated Win32 marker failure")
        error.winerror = code
        return error

    def test_owned_marker_transient_windows_lock_retries_then_accepts_exact_bytes(self):
        for code in (32, 33):
            with self.subTest(code=code):
                marker = Mock()
                marker.open.side_effect = [self.windows_error(code), BytesIO(b"nonce 42\n")]
                with patch.object(os, "name", "posix"), patch.object(time, "sleep") as sleep:
                    _wait_for_proof(42, lambda: True, marker, "nonce")
                self.assertEqual(marker.open.call_count, 2)
                sleep.assert_called_once_with(0.02)

    def test_owned_marker_access_denied_or_wrong_evidence_is_not_retried(self):
        for first, expected in ((PermissionError(13, "unspecified denial"), PermissionError),
                                (self.windows_error(5), PermissionError),
                                (BytesIO(b"stale_nonce 42\n"), AssertionError),
                                (BytesIO(b"nonce 43\n"), AssertionError)):
            with self.subTest(first=first):
                marker = Mock()
                marker.open.side_effect = [first, BytesIO(b"nonce 42\n")]
                with patch.object(os, "name", "posix"), patch.object(time, "sleep") as sleep:
                    with self.assertRaises(expected):
                        _wait_for_proof(42, lambda: True, marker, "nonce")
                marker.open.assert_called_once_with("rb")
                sleep.assert_not_called()

    def test_owned_marker_persistent_windows_lock_times_out_within_existing_budget(self):
        marker = Mock()
        marker.open.side_effect = self.windows_error(32)
        with (patch.object(os, "name", "posix"),
              patch.object(time, "monotonic", side_effect=[0, 0, 5, 10]),
              patch.object(time, "sleep") as sleep):
            with self.assertRaisesRegex(AssertionError, "startup proof timed out"):
                _wait_for_proof(42, lambda: True, marker, "nonce")
        self.assertEqual(marker.open.call_count, 2)
        self.assertEqual(sleep.call_count, 2)

    def test_windows_proof_reader_keeps_exact_os_errors_and_closes_only_opened_handle(self):
        io_calls = []
        last_error = 0
        outcome = "success"
        close_fails = False

        def open_file(path, access, sharing, security, disposition, attrs, template):
            nonlocal last_error
            io_calls.append("open")
            self.assertEqual((path, access, sharing, security, disposition, attrs, template),
                             ("owned-marker", 0x80000000, 0x7, None, 3, 0x80, None))
            if outcome == "open denied":
                last_error = 5
                return ctypes.c_void_p(-1).value
            return 123

        def read_file(handle, data, size, count, overlapped):
            nonlocal last_error
            io_calls.append("read")
            self.assertEqual((handle, size, overlapped), (123, 10, None))
            if outcome == "read locked":
                last_error = 33
                return 0
            ctypes.memmove(data, b"nonce 42\n", 9)
            ctypes.cast(count, ctypes.POINTER(_DWORD)).contents.value = 9
            return 1

        def close(handle):
            nonlocal last_error
            self.assertEqual(handle, 123)
            io_calls.append("close")
            last_error = 32 if close_fails else 0
            return int(not close_fails)

        lib = SimpleNamespace(CreateFileW=open_file, ReadFile=read_file, CloseHandle=close)
        with (patch.object(os, "name", "nt"),
              patch.object(ctypes, "WinDLL", return_value=lib, create=True) as load,
              patch.object(ctypes, "get_last_error", side_effect=lambda: last_error, create=True),
              patch.object(ctypes, "WinError", side_effect=lambda code, _: self.windows_error(code), create=True)):
            self.assertEqual(_read_proof("owned-marker", 10), b"nonce 42\n")
            self.assertEqual(io_calls, ["open", "read", "close"])
            load.assert_called_once_with("kernel32.dll", winmode=0x800, use_last_error=True)
            for outcome, expected_error, calls in (("open denied", 5, ["open"]),
                                                   ("read locked", 33, ["open", "read", "close"])):
                io_calls.clear()
                with self.assertRaises(PermissionError) as error:
                    _read_proof("owned-marker", 10)
                self.assertEqual(error.exception.winerror, expected_error)
                self.assertEqual(io_calls, calls)
            close_fails = True
            for outcome in ("success", "read locked"):
                io_calls.clear()
                with patch.object(time, "sleep") as sleep, self.assertRaisesRegex(
                        RuntimeError, "handle close unconfirmed") as error:
                    _wait_for_proof(42, lambda: True, "owned-marker", "nonce")
                sleep.assert_not_called()
                self.assertEqual(io_calls, ["open", "read", "close"])
                self.assertEqual(error.exception.__cause__.winerror, 32)
                if outcome == "read locked":
                    self.assertEqual(error.exception.__cause__.__context__.winerror, 33)

    def test_not_enabled_on_local_windows_linux_or_arm_ci(self):
        env = {"GITHUB_ACTIONS": "true", "CI": "true", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
               "RUNNER_ENVIRONMENT": "github-hosted", "PPM_CI_OWNED_PRIORITY_TEST": "1"}
        self.assertTrue(_windows_ci(env, "win32", 8))
        self.assertFalse(_windows_ci({}, "win32", 8))
        self.assertFalse(_windows_ci(env, "linux", 8))
        self.assertFalse(_windows_ci(env, "win32", 4))
        self.assertFalse(_windows_ci({**env, "RUNNER_ARCH": "ARM64"}, "win32", 8))
        self.assertFalse(_windows_ci({**env, "RUNNER_ENVIRONMENT": "self-hosted"}, "win32", 8))
        self.assertFalse(_windows_ci({**env, "PPM_CI_OWNED_PRIORITY_TEST": "true"}, "win32", 8))
        self.assertFalse(_windows_ci({k: v for k, v in env.items() if k != "PPM_CI_OWNED_PRIORITY_TEST"},
                                     "win32", 8))

    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "x64 structure layout")
    def test_x64_process_startup_packet_layout(self):
        self.assertEqual(ctypes.sizeof(_StartupInfo), 104)
        self.assertEqual(_StartupInfo.dwFlags.offset, 60)
        self.assertEqual(_StartupInfo.hStdError.offset, 96)
        self.assertEqual(ctypes.sizeof(_StartupInfoEx), 112)
        self.assertEqual(_StartupInfoEx.lpAttributeList.offset, 104)
        self.assertEqual(ctypes.sizeof(_ProcessInformation), 24)
        self.assertEqual(_ProcessInformation.dwProcessId.offset, 16)

    def test_create_packet_requires_job_list_and_no_inheritance_or_uncontained_fallback(self):
        events = []
        reject_attribute = False
        kernel = SimpleNamespace()

        def init(attrs, count, flags, size):
            self.assertEqual((count, flags), (1, 0))
            pointer = ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))
            if attrs is None:
                pointer.contents.value = 64
                return 0
            self.assertEqual(pointer.contents.value, 64)
            events.append("init")
            return 1

        def update(attrs, flags, kind, jobs, size, previous, returned):
            self.assertTrue(attrs.value)
            self.assertEqual((flags, kind, list(jobs), size, previous, returned),
                             (0, 0x0002000D, [1234], ctypes.sizeof(_VOID), None, None))
            events.append("update")
            return 0 if reject_attribute else 1

        def delete(attrs):
            self.assertTrue(attrs.value)
            events.append("delete")

        def create(exe, cmdline, pa, ta, inherit, flags, environ, cwd, startup, result):
            packet = ctypes.cast(startup, ctypes.POINTER(_StartupInfoEx)).contents
            self.assertEqual(packet.StartupInfo.cb, ctypes.sizeof(_StartupInfoEx))
            self.assertTrue(packet.lpAttributeList)
            self.assertEqual((exe, pa, ta, inherit, flags, environ, cwd),
                             (sys.executable, None, None, False, 0x08080020, None, None))
            self.assertIn("marker nonce", cmdline.value)
            ctypes.cast(result, ctypes.POINTER(_ProcessInformation)).contents.hProcess = 4321
            events.append("create")
            return 1

        kernel.InitializeProcThreadAttributeList, kernel.UpdateProcThreadAttribute = init, update
        kernel.DeleteProcThreadAttributeList, kernel.CreateProcessW = delete, create
        with (patch.object(ctypes, "get_last_error", return_value=122, create=True),
              patch.object(ctypes, "WinError", side_effect=lambda code, message: OSError(code, message), create=True)):
            child = _ProcessInformation()
            _create_in_job(kernel, 1234, child, [sys.executable, "marker", "nonce"])
            self.assertEqual((events, child.hProcess), (["init", "update", "create", "delete"], 4321))
            reject_attribute = True
            events.clear()
            child = _ProcessInformation()
            with self.assertRaisesRegex(OSError, "JOB_LIST"):
                _create_in_job(kernel, 1234, child, [sys.executable])
            self.assertEqual((events, child.hProcess), (["init", "update", "delete"], None))

    def test_disposal_closes_job_on_denied_terminate_and_holds_handle_past_timeout(self):
        calls = []
        states = iter([_WAIT_TIMEOUT, _WAIT_TIMEOUT, _WAIT_OBJECT_0])

        def wait(ms):
            calls.append(("wait", ms))
            return next(states)

        def denied():
            calls.append("terminate")
            raise PermissionError("simulated termination denial")

        _dispose_owned(wait=wait, terminate=denied, close_job=lambda: calls.append("close_job"),
                       close_process=lambda: calls.append("close_process"))
        self.assertEqual(calls, [("wait", 0), "terminate", "close_job", ("wait", 5_000),
                                 ("wait", 35_000), "close_process"])

    def test_already_signaled_process_needs_no_terminate(self):
        calls = []
        _dispose_owned(wait=lambda ms: _WAIT_OBJECT_0, terminate=lambda: self.fail("already exited"),
                       close_job=lambda: calls.append("close_job"),
                       close_process=lambda: calls.append("close_process"))
        self.assertEqual(calls, ["close_job", "close_process"])

    def test_cleanup_on_unexpected_terminate_error_never_releases_unsignaled_handle(self):
        calls = []
        states = iter([_WAIT_TIMEOUT, _WAIT_TIMEOUT, _WAIT_FAILED])

        def terminate():
            raise RuntimeError("simulated failed call")

        with self.assertRaisesRegex(AssertionError, "exit not confirmed"):
            _dispose_owned(wait=lambda _: next(states), terminate=terminate,
                           close_job=lambda: calls.append("close_job"),
                           close_process=lambda: self.fail("released unsignaled owned handle"))
        self.assertEqual(calls, ["close_job"])

    def test_persistent_timeout_fails_in_bounded_time_without_releasing_handle(self):
        calls = []

        def timeout(ms):
            calls.append(("wait", ms))
            return _WAIT_TIMEOUT

        with self.assertRaisesRegex(AssertionError, "exit not confirmed"):
            _dispose_owned(wait=timeout, terminate=lambda: calls.append("terminate"),
                           close_job=lambda: calls.append("close_job"),
                           close_process=lambda: self.fail("released unsignaled owned handle"))
        self.assertEqual(calls, [("wait", 0), "terminate", "close_job", ("wait", 5_000), ("wait", 35_000)])

    def test_failed_job_close_still_waits_before_releasing_signaled_handle(self):
        calls = []
        states = iter([_WAIT_TIMEOUT, _WAIT_TIMEOUT, _WAIT_OBJECT_0])

        def wait(ms):
            calls.append(("wait", ms))
            return next(states)

        def close_job():
            calls.append("close_job")
            raise OSError("simulated job close failure")

        with self.assertRaisesRegex(OSError, "job close failure"):
            _dispose_owned(wait=wait, terminate=lambda: calls.append("terminate"), close_job=close_job,
                           close_process=lambda: calls.append("close_process"))
        self.assertEqual(calls, [("wait", 0), "terminate", "close_job", ("wait", 5_000),
                                 ("wait", 35_000), "close_process"])

    def test_owned_startup_proof_binds_both_pid_and_per_launch_nonce(self):
        with TemporaryDirectory(prefix="ppm-priority-proof-") as folder:
            marker, nonce = Path(folder) / "started", uuid4().hex
            with subprocess.Popen([sys.executable, "-I", "-S", "-c", _CHILD + "sys.stdin.buffer.read()\n",
                                   str(marker), nonce],
                                  stdin=subprocess.PIPE) as child:
                try:
                    live = lambda: child.poll() is None
                    _wait_for_proof(child.pid, live, marker, nonce)
                    with self.assertRaisesRegex(AssertionError, "wrong owned child startup proof"):
                        _wait_for_proof(child.pid, live, marker, uuid4().hex)
                    wrong_pid_marker = marker.with_name("wrong-pid")
                    wrong_pid_marker.write_bytes(f"{nonce} {child.pid + 1}\n".encode("ascii"))
                    with self.assertRaisesRegex(AssertionError, "wrong owned child startup proof"):
                        _wait_for_proof(child.pid, live, wrong_pid_marker, nonce)
                finally:
                    child.communicate(timeout=10)
                self.assertEqual(child.returncode, 0)

    def test_no_blind_restore_after_unexpected_readback(self):
        for readbacks, writes_expected in (([_BELOW_NORMAL], []),
                                          ([_NORMAL, _NORMAL, _NORMAL], [_BELOW_NORMAL]),
                                          ([_NORMAL, _NORMAL, _BELOW_NORMAL, _NORMAL], [_BELOW_NORMAL])):
            with self.subTest(readbacks=readbacks):
                values = iter(readbacks)
                writes = []
                with self.assertRaises(AssertionError):
                    _run_owned_round(self, lambda: (42, 123, next(values)), writes.append, 42)
                self.assertEqual(writes, writes_expected)


if __name__ == "__main__":
    unittest.main()
