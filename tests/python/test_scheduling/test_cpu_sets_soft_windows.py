"""Hosted Windows owned-child test: default configuration, not execution affinity."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import struct
import sys
import sysconfig
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

import support
from test_scheduling import test_process_priority_windows as harness
from core.scheduling import cpu_set_map, cpu_topology


def _opted_in(environ, platform, width, architecture):
    return (platform == "win32" and width == 8 and architecture == "win-amd64"
            and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64"
            and environ.get("GITHUB_ACTIONS") == "true" and environ.get("CI") == "true"
            and environ.get("PPM_CI_OWNED_CPU_SET_TEST") == "1")


def _eligible(raw, mapped, group, allowed):
    # Validate sizes, known records, and uniqueness before consuming AllFlags.
    if cpu_set_map._parse_records(raw) != mapped:
        raise AssertionError("owned-process and system CPU Set mappings disagree")
    good = []
    offset = 0
    while offset < len(raw):
        size, kind = struct.unpack_from("<II", raw, offset)
        if kind == 0:
            set_id, home_group, number = struct.unpack_from("<IHB", raw, offset + 8)
            # AllFlags=0 excludes parked, allocated (including allocated to
            # this child), realtime, and future unrecognized flag meanings.
            if home_group == group and allowed & (1 << number) and raw[offset + 19] == 0:
                good.append((number, set_id))
        offset += size
    if not good:
        raise AssertionError("no verified eligible CPU Set for the owned child")
    return min(good)


def _roundtrip(identity, candidate, read, write):
    initial_identity = identity()
    chosen = candidate()
    target = (chosen[-1],)

    def expect(default):
        if identity() != initial_identity or read() != default or identity() != initial_identity:
            raise AssertionError("owned child identity or current CPU Set defaults differ")

    def authorize(default):
        if candidate() != chosen:
            raise AssertionError("CPU Set eligibility changed before mutation")
        expect(default)

    # Only a fresh, unconfigured child is in scope. No CAS is assumed: this
    # is an isolated experiment with a single cooperating writer, not a safe
    # protocol for an unrelated application or concurrent external writers.
    authorize(())
    write(target)
    expect(target)
    authorize(target)
    write(())
    expect(())


class _GroupAffinity(ctypes.Structure):
    _fields_ = [("mask", ctypes.c_size_t), ("group", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3)]


def _ports(kernel, job, child):
    bind, checked = harness._bind, harness._checked
    handle, thread, pid = child.hProcess, child.hThread, child.dwProcessId
    void, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, wintypes.BOOL
    u32ptr = ctypes.POINTER(dword)
    timeptr = ctypes.POINTER(wintypes.FILETIME)
    sizeptr = ctypes.POINTER(ctypes.c_size_t)
    in_job = bind(kernel, "IsProcessInJob", [void, void, ctypes.POINTER(boolean)], boolean)
    get_id = bind(kernel, "GetProcessId", [void], dword)
    get_times = bind(kernel, "GetProcessTimes", [void, timeptr, timeptr, timeptr, timeptr], boolean)
    get_sets = bind(kernel, "GetProcessDefaultCpuSets", [void, u32ptr, dword, u32ptr], boolean)
    from desktop.scheduling.local_manual_cpu_sets import _Native
    product = _Native()  # Reuse the product setter on this held, disposable child only.
    process_mask = bind(kernel, "GetProcessAffinityMask", [void, sizeptr, sizeptr], boolean)
    thread_mask = bind(kernel, "GetThreadGroupAffinity", [void, ctypes.POINTER(_GroupAffinity)], boolean)
    system_sets = bind(kernel, "GetSystemCpuSetInformation", [void, dword, u32ptr, void, dword], boolean)

    def identity():
        if harness._wait_on(kernel, handle, 0) != harness._WAIT_TIMEOUT:
            raise AssertionError("owned child is no longer live")
        member = boolean()
        checked(in_job(handle, job, ctypes.byref(member)), "IsProcessInJob(owned child)")
        if not member.value or not pid or get_id(handle) != pid:
            raise AssertionError("owned child PID or Job membership changed")
        times = [wintypes.FILETIME() for _ in range(4)]
        checked(get_times(handle, *(ctypes.byref(part) for part in times)), "GetProcessTimes(owned child)")
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        if not created:
            raise AssertionError("owned process creation time was not verified")
        return pid, created

    def read():
        # Explicit x64 one-group experiment, with a fixed upper bound; excess
        # assignments are not truncated into an apparently eligible baseline.
        buffer, count = (dword * 64)(), dword()
        checked(get_sets(handle, buffer, len(buffer), ctypes.byref(count)), "GetProcessDefaultCpuSets(owned child)")
        if count.value > len(buffer):
            raise AssertionError("owned child default CPU Set list exceeds bound")
        return tuple(buffer[:count.value])

    def write(selection):
        if (type(selection) is not tuple or len(selection) > 1
                or (selection and (type(selection[0]) is not int or not 0 <= selection[0] <= 0xffffffff))):
            raise AssertionError("only an empty or one-ID default is permitted in this test")
        checked(product.write(handle, selection), "SetProcessDefaultCpuSets(owned child/product)")

    def query(buffer):
        capacity = len(buffer) if buffer is not None else 0
        data = (ctypes.c_ubyte * capacity).from_buffer(buffer) if capacity else None
        size = dword()
        ok = system_sets(data, capacity, ctypes.byref(size), handle, 0)
        return bool(ok), 0 if ok else ctypes.get_last_error(), size.value

    def candidate():
        before = identity()
        topo = cpu_topology.get_cpu_topology()
        if topo["status"] != "available" or len(topo["groups"]) != 1:
            raise AssertionError("CPU Set test requires one verified active processor group")
        group = topo["groups"][0]["group_id"]
        projected = cpu_set_map.get_cpu_set_map()
        if projected["status"] != "available":
            raise AssertionError("system CPU Set home mapping is unavailable")
        mapped = {(row["group_id"], row["processor_number"]): row["cpu_set_id"] for row in projected["rows"]}
        expected = {(group, n) for n in topo["groups"][0]["processor_numbers"]}
        if mapped.keys() != expected:
            raise AssertionError("CPU Set map no longer matches the single active group")
        parent, system, primary = ctypes.c_size_t(), ctypes.c_size_t(), _GroupAffinity()
        checked(process_mask(handle, ctypes.byref(parent), ctypes.byref(system)), "GetProcessAffinityMask(owned child)")
        checked(thread_mask(thread, ctypes.byref(primary)), "GetThreadGroupAffinity(owned thread)")
        if primary.group != group or not parent.value or not system.value or not primary.mask:
            raise AssertionError("owned child allowed mask/group was not verified")
        allowed = parent.value & system.value & primary.mask
        number, set_id = _eligible(cpu_set_map._collect_records(query), mapped, group, allowed)
        if cpu_topology.get_cpu_topology() != topo or identity() != before:
            raise AssertionError("owned child or topology changed during candidate verification")
        return group, number, allowed, set_id

    return identity, candidate, read, write


@unittest.skipUnless(_opted_in(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p), sysconfig.get_platform()),
                     "requires separately opted-in hosted Windows x64 CPU Set configuration test")
class WindowsOwnedCpuSetDefaultTests(unittest.TestCase):
    def test_owned_child_default_cpu_set_roundtrip(self):
        from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                                      _ExtendedLimitInformation)

        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        bind, checked = harness._bind, harness._checked
        void, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, wintypes.BOOL
        create_job = bind(kernel, "CreateJobObjectW", [void, ctypes.c_wchar_p], void)
        set_limits = bind(kernel, "SetInformationJobObject", [void, ctypes.c_int, void, dword], boolean)
        terminate = bind(kernel, "TerminateProcess", [void, dword], boolean)
        close = bind(kernel, "CloseHandle", [void], boolean)
        with TemporaryDirectory(prefix="ppm-ci-cpu-sets-") as folder:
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
                _roundtrip(*_ports(kernel, job, child))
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
        print("PPM_NATIVE_OWNED_CPU_SET_PASS scope=process_default_configuration initial=empty assigned=one restored=empty child=closed",
              flush=True)


class OwnedCpuSetContractTests(unittest.TestCase):
    def test_roundtrip_reads_both_transitions_and_restores_only_empty_default(self):
        target = (0xffffffff,)
        write = Mock()
        read = Mock(side_effect=[(), target, target, ()])
        _roundtrip(lambda: (8, 51), lambda: (0, 2, 7, target[0]), read, write)
        self.assertEqual([call.args for call in write.call_args_list], [(target,), ((),)])
        self.assertEqual(read.call_count, 4)

    def test_fails_closed_before_write_or_before_restore_on_unverified_state(self):
        stable = (0, 2, 7, 500)
        for reads, options, ids, writes in (
            ([(99,)], [stable, stable], [(8, 51)] * 8, []),
            ([(), (500,)], [stable, (0, 3, 7, 600)], [(8, 51)] * 8, []),
            ([(), (500,)], [stable, stable, (0, 3, 7, 600)], [(8, 51)] * 8, [(500,)]),
            ([(), (999,)], [stable, stable], [(8, 51)] * 8, [(500,)]),
            ([(), (500,), (999,)], [stable] * 3, [(8, 51)] * 8, [(500,)]),
            ([(), (500,)], [stable] * 3, [(8, 51)] * 3 + [(8, 52)], [(500,)]),
        ):
            with self.subTest(reads=reads, options=options, ids=ids):
                write = Mock()
                with self.assertRaises(AssertionError):
                    _roundtrip(Mock(side_effect=ids), Mock(side_effect=options), Mock(side_effect=reads), write)
                self.assertEqual([call.args[0] for call in write.call_args_list], writes)

    def test_candidate_excludes_flags_checks_mask_and_never_guesses_ids(self):
        def row(number, set_id, flags):
            return struct.pack("<IIIHB", 32, 0, set_id, 0, number) + bytes(4) + bytes([flags]) + bytes(12)

        raw = row(0, 401, 1) + row(1, 7, 2) + row(2, 385, 8) + row(3, 2001, 0) + row(4, 1001, 0)
        mapping = {(0, n): value for n, value in enumerate((401, 7, 385, 2001, 1001))}
        self.assertEqual(_eligible(raw, mapping, 0, 0b10111), (4, 1001))
        with self.assertRaisesRegex(AssertionError, "no verified eligible"):
            _eligible(raw, mapping, 0, 0b00111)
        with self.assertRaisesRegex(AssertionError, "mappings disagree"):
            _eligible(raw, {**mapping, (0, 0): 9876}, 0, 0b11111)

    def test_native_gate_is_independent_of_priority_gate(self):
        env = {"RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
               "GITHUB_ACTIONS": "true", "CI": "true", "PPM_CI_OWNED_CPU_SET_TEST": "1"}
        self.assertTrue(_opted_in(env, "win32", 8, "win-amd64"))
        self.assertFalse(_opted_in({**env, "PPM_CI_OWNED_CPU_SET_TEST": "0", "PPM_CI_OWNED_PRIORITY_TEST": "1"},
                                   "win32", 8, "win-amd64"))
        self.assertFalse(_opted_in({**env, "RUNNER_ENVIRONMENT": "self-hosted"}, "win32", 8, "win-amd64"))
