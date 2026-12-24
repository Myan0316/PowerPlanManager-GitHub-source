"""Hosted-only readback of a hard process affinity mask on an owned CI child.

No arbitrary PID, thread setters, CPU Sets, production writer, execution
sampling, or CAS claim. Only this isolated job has a cooperating writer.
https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-getprocessaffinitymask
https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-setprocessaffinitymask
"""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import sysconfig
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import support
from test_scheduling import test_process_priority_windows as harness


def _opted_in(environ, platform, width, architecture):
    return (platform == "win32" and width == 8 and architecture == "win-amd64"
            and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64"
            and environ.get("GITHUB_ACTIONS") == "true" and environ.get("CI") == "true"
            and environ.get("PPM_CI_OWNED_HARD_AFFINITY_TEST") == "1")


def _roundtrip(identity, read_masks, set_mask):
    owned = identity()
    original, system = read_masks()
    if (not owned or any(type(mask) is not int or not 0 < mask <= 0xFFFFFFFFFFFFFFFF
                         for mask in (original, system))
            or original & ~system or original.bit_count() < 2):
        raise AssertionError("owned child's original allowed mask is not eligible")
    one = original & -original

    def expect(expected):
        current = read_masks() if identity() == owned else None
        if (type(current) is not tuple or any(type(mask) is not int for mask in current)
                or current != (expected, system) or identity() != owned):
            raise AssertionError("owned process identity or affinity snapshot changed")

    # Validate the same live handle immediately before each change; this is
    # not atomic. If a readback fails even after mutation, close the test
    # subject via its Job instead of attempting a blind restore.
    expect(original)
    set_mask(one)
    expect(one)
    expect(one)
    set_mask(original)
    expect(original)


def _ports(kernel, job, child):
    bind, checked = harness._bind, harness._checked
    handle, pid = child.hProcess, child.dwProcessId
    void, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, wintypes.BOOL
    ushort, wordptr = ctypes.c_uint16, ctypes.c_size_t  # x64 USHORT/WORD and DWORD_PTR.
    timeptr = ctypes.POINTER(wintypes.FILETIME)
    in_job = bind(kernel, "IsProcessInJob", [void, void, ctypes.POINTER(boolean)], boolean)
    get_id = bind(kernel, "GetProcessId", [void], dword)
    times = bind(kernel, "GetProcessTimes", [void, timeptr, timeptr, timeptr, timeptr], boolean)
    groups = bind(kernel, "GetActiveProcessorGroupCount", [], ushort)
    process_groups = bind(kernel, "GetProcessGroupAffinity",
                          [void, ctypes.POINTER(ushort), ctypes.POINTER(ushort)], boolean)
    get_mask = bind(kernel, "GetProcessAffinityMask",
                   [void, ctypes.POINTER(wordptr), ctypes.POINTER(wordptr)], boolean)
    set_mask = bind(kernel, "SetProcessAffinityMask", [void, wordptr], boolean)

    def identity():
        if harness._wait_on(kernel, handle, 0) != harness._WAIT_TIMEOUT:
            raise AssertionError("owned child is no longer live")
        member = boolean()
        checked(in_job(handle, job, ctypes.byref(member)), "IsProcessInJob(owned child)")
        if not member.value or not pid or get_id(handle) != pid:
            raise AssertionError("owned child PID or Job membership changed")
        stamps = [wintypes.FILETIME() for _ in range(4)]
        checked(times(handle, *(ctypes.byref(part) for part in stamps)), "GetProcessTimes(owned child)")
        created = (stamps[0].dwHighDateTime << 32) | stamps[0].dwLowDateTime
        if not created:
            raise AssertionError("owned child creation time was not verified")
        return pid, created

    def read_masks():
        if groups() != 1:
            raise AssertionError("hard affinity test requires exactly one active processor group")
        count, group = ushort(1), ushort(0xFFFF)
        checked(process_groups(handle, ctypes.byref(count), ctypes.byref(group)), "GetProcessGroupAffinity(owned child)")
        if count.value != 1 or group.value != 0:
            raise AssertionError("owned child does not have exactly group zero")
        process, system = wordptr(), wordptr()
        checked(get_mask(handle, ctypes.byref(process), ctypes.byref(system)), "GetProcessAffinityMask(owned child)")
        if groups() != 1:
            raise AssertionError("active processor group count changed")
        return process.value, system.value

    def write(mask):
        checked(set_mask(handle, mask), "SetProcessAffinityMask(owned child)")

    return identity, read_masks, write


@unittest.skipUnless(_opted_in(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p), sysconfig.get_platform()),
                     "requires separately opted-in hosted Windows x64 hard affinity acceptance")
class OwnedHardAffinityWindowsAcceptance(unittest.TestCase):
    def test_owned_child_hard_mask_roundtrip(self):
        # unittest's class skip does not protect direct invocation of a test
        # method. Recheck before binding even the first native export.
        if not _opted_in(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p), sysconfig.get_platform()):
            self.skipTest("requires separately opted-in hosted Windows x64 hard affinity acceptance")

        from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                                      _ExtendedLimitInformation)

        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        bind, checked = harness._bind, harness._checked
        void, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, wintypes.BOOL
        create_job = bind(kernel, "CreateJobObjectW", [void, ctypes.c_wchar_p], void)
        set_limits = bind(kernel, "SetInformationJobObject", [void, ctypes.c_int, void, dword], boolean)
        terminate = bind(kernel, "TerminateProcess", [void, dword], boolean)
        close = bind(kernel, "CloseHandle", [void], boolean)
        with TemporaryDirectory(prefix="ppm-ci-hard-affinity-") as folder:
            marker, nonce = Path(folder) / "started", uuid4().hex
            child = harness._ProcessInformation()
            job = create_job(None, None)
            checked(job, "CreateJobObjectW")
            try:
                limits = _ExtendedLimitInformation()
                limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | harness._JOB_LIMIT_ACTIVE_PROCESS
                limits.BasicLimitInformation.ActiveProcessLimit = 1
                checked(set_limits(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                   ctypes.byref(limits), ctypes.sizeof(limits)), "SetInformationJobObject")
                harness._create_in_job(kernel, job, child,
                                       [sys.executable, "-I", "-S", "-c", harness._CHILD + "import time\ntime.sleep(30)\n",
                                        str(marker), nonce])
                harness._wait_for_proof(child.dwProcessId,
                                        lambda: harness._wait_on(kernel, child.hProcess, 0) == harness._WAIT_TIMEOUT,
                                        marker, nonce)
                # Duplicate only QUERY_LIMITED_INFORMATION | SYNCHRONIZE for
                # the product reader, preserving the exact child object rather
                # than re-opening by a possibly recycled PID. The existing CI
                # control handle remains the only writer.
                from core.scheduling.process_hard_affinity import observe_hard_affinity

                duplicate = bind(kernel, "DuplicateHandle",
                                 [void, void, void, ctypes.POINTER(void), dword, boolean, dword], boolean)
                caller = bind(kernel, "GetCurrentProcess", [], void)()
                limited = void()
                checked(duplicate(caller, child.hProcess, caller, ctypes.byref(limited), 0x101000, False, 0)
                        and limited.value, "DuplicateHandle(query-only owned child)")
                try:
                    identity, read_masks, write = _ports(kernel, job, child)

                    def read_both():
                        expected = read_masks()
                        mask, system = expected
                        product = observe_hard_affinity(limited)
                        if product != {"status": "available", "scope": "single_group_process_mask", "group_id": 0,
                                       "active_logical_processor_count": system.bit_count(),
                                       "allowed_logical_processors": [n for n in range(64) if mask & (1 << n)]}:
                            raise AssertionError("product query-only snapshot does not match the independent owned child mask")
                        return expected

                    _roundtrip(identity, read_both, write)
                finally:
                    checked(close(limited), "CloseHandle(query-only child)")
            finally:
                try:
                    if child.hProcess:
                        harness._dispose_owned(wait=lambda ms: harness._wait_on(kernel, child.hProcess, ms),
                                               terminate=lambda: checked(terminate(child.hProcess, 1), "TerminateProcess"),
                                               close_job=lambda: checked(close(job), "CloseHandle(job)"),
                                               close_process=lambda: checked(close(child.hProcess), "CloseHandle(process)"))
                    else:
                        checked(close(job), "CloseHandle(empty job)")
                finally:
                    if child.hThread:
                        checked(close(child.hThread), "CloseHandle(primary thread)")
        print("PPM_NATIVE_OWNED_HARD_AFFINITY_PASS scope=single_group_process_mask assigned=one restored=original child=closed product_reader=query_limited",
              flush=True)


class HardAffinityContractTests(unittest.TestCase):
    def test_direct_method_call_still_refuses_before_binding_native(self):
        native = OwnedHardAffinityWindowsAcceptance("test_owned_child_hard_mask_roundtrip")
        with patch(f"{__name__}._opted_in", return_value=False) as scope, patch.object(
                ctypes, "WinDLL", create=True) as binding:
            with self.assertRaises(unittest.SkipTest):
                native.test_owned_child_hard_mask_roundtrip()
        scope.assert_called_once()
        binding.assert_not_called()

    def test_roundtrip_uses_one_existing_bit_preserves_upper_word_and_restores_original(self):
        one, original, system = 1 << 62, (1 << 62) | (1 << 63), (1 << 64) - 1
        read = Mock(side_effect=[(original, system), (original, system), (one, system),
                                 (one, system), (original, system)])
        write = Mock()
        _roundtrip(lambda: (9, 123), read, write)
        self.assertEqual([call.args for call in write.call_args_list], [(one,), (original,)])
        self.assertEqual(read.call_count, 5)

    def test_unknown_identity_or_affinity_never_blindly_applies_or_restores(self):
        for reads, identities, calls in (
                ([(0, 7)], [(9, 123)] * 10, []),
                ([(1, 7)], [(9, 123)] * 10, []),
                ([(3, 1)], [(9, 123)] * 10, []),
                ([(3, 7), (7, 7)], [(9, 123)] * 10, []),
                ([(3, 7), (3, 7)], [(9, 123)] * 2 + [(9, 124)], []),
                ([(3, 7), (3, 7), (1, 15)], [(9, 123)] * 10, [1]),
                ([(3, 7), (3, 7), (1, 7), (3, 7)], [(9, 123)] * 10, [1]),
                ([(3, 7), (3, 7), (1, 7)], [(9, 123)] * 5 + [(9, 124)], [1]),
                ([(3, 7), (3, 7), (1, 7), (1, 7), (7, 7)], [(9, 123)] * 10, [1, 3])):
            with self.subTest(reads=reads, calls=calls):
                write = Mock()
                with self.assertRaises(AssertionError):
                    _roundtrip(Mock(side_effect=identities), Mock(side_effect=reads), write)
                self.assertEqual([call.args[0] for call in write.call_args_list], calls)

    def test_denied_write_or_read_never_retries(self):
        for reads, write_failure in (([(3, 7), (3, 7)], PermissionError()),
                                     ([(3, 7), (3, 7), PermissionError()], None)):
            write = Mock(side_effect=write_failure)
            with self.assertRaises(PermissionError):
                _roundtrip(lambda: (9, 123), Mock(side_effect=reads), write)
            write.assert_called_once_with(1)

    def test_independent_opt_in_requires_host_labels_and_native_x64(self):
        env = {"RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
               "GITHUB_ACTIONS": "true", "CI": "true", "PPM_CI_OWNED_HARD_AFFINITY_TEST": "1"}
        self.assertTrue(_opted_in(env, "win32", 8, "win-amd64"))
        for key in env:
            self.assertFalse(_opted_in({**env, key: "", "PPM_CI_OWNED_CPU_SET_TEST": "1"}, "win32", 8, "win-amd64"))
        self.assertFalse(_opted_in(env, "linux", 8, "linux-x86_64"))
        self.assertFalse(_opted_in(env, "win32", 4, "win32"))
        self.assertFalse(_opted_in(env, "win32", 8, "win-arm64"))
