"""Opt-in human-operated workbench acceptance; independent owned-child observer.

Not a CI job, not a packaged component, and never flips a release gate.
The product UI (not this script) performs all optional scheduling writes.
No arbitrary PID argument or scheduling setter is provided here. Do not
run on a personal/production desktop. Use an explicitly approved isolated
ordinary-account Windows VM with the separately reviewed native admission.
"""
from contextlib import contextmanager, ExitStack
import ctypes as C
from ctypes import wintypes
from dataclasses import dataclass, replace
import os
from pathlib import Path
import struct
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
COMMAND = "--owned-exact-group-review"
OPT_IN = "PPM_ORDINARY_EXACT_GROUP_ACCEPTANCE"
ISOLATED = "PPM_APPROVED_ISOLATED_STANDARD_WINDOWS_VM"
MARKER = "PPM_ORDINARY_EXACT_GROUP_OWNED_READBACK"
_MAX_CHILD_SECONDS = 600


class Blocked(Exception):
    pass


class NotVerified(Exception):
    pass


def opted_in(argv, environ, platform, width, arch):
    return (argv == [COMMAND] and platform == "win32" and width == 8 and arch == "win-amd64"
            and environ.get(OPT_IN) == environ.get(ISOLATED) == "1"
            and environ.get("GITHUB_ACTIONS") != "true" and environ.get("CI") != "true"
            and environ.get("RUNNER_ENVIRONMENT") != "github-hosted")


def require(condition, reason):
    if not condition:
        raise NotVerified(reason)


@dataclass(frozen=True)
class Readback:
    pid: int
    created: int
    mask: int
    system: int
    ids: tuple
    priority: int


def _observed_ordinary_scope():
    from desktop.rules.rule_path_binding import ordinary_caller
    from desktop.rules.rule_profile_win_token import _windows_apis
    caller = ordinary_caller(_windows_apis())
    if caller is None or caller.elevation_type != 1:
        raise Blocked("ordinary_standard_interactive_authority_unavailable")

    # The real application must already hold the independently admitted
    # machine-wide lease. Observing this event is necessary, not ownership
    # proof; the actual workbench provider checks its own lease again.
    from desktop.rules.rule_runtime_ports import _MACHINE_LEASE_NAME
    kernel = C.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
    opened = kernel.OpenEventW
    opened.argtypes = [C.c_uint32, wintypes.BOOL, C.c_wchar_p]
    opened.restype = C.c_void_p
    handle = opened(0x100000, False, _MACHINE_LEASE_NAME)
    if not handle:
        raise Blocked("machine_writer_lease_not_observed")
    close = kernel.CloseHandle
    close.argtypes = [C.c_void_p]
    close.restype = wintypes.BOOL
    if close(handle) != 1:
        raise Blocked("lease_observation_cleanup_unconfirmed")
    return caller


def _authorized_preflight():
    # The false release fences in the development candidate deliberately
    # stop here. Never monkeypatch these flags to manufacture acceptance.
    from desktop.scheduling.process_instance_transaction import _released
    if not (_released("affinity") and _released("cpu_sets")):
        raise Blocked("native_release_not_admitted")

    caller = _observed_ordinary_scope()
    try:
        source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=normal"],
                                        cwd=ROOT, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        raise Blocked("source_revision_unverified") from None
    if dirty:
        raise Blocked("source_worktree_modified")
    print("Reviewed source:", source, flush=True)
    print("Confirm the running app is this exact reviewed source, ordinary-user/no elevation, "
          "and both workbench write capabilities are available. Do not modify release flags.", flush=True)
    if input("Type READY only when those conditions are confirmed: ").strip() != "READY":
        raise Blocked("product_admission_not_confirmed")
    return caller


@contextmanager
def _owned_child(kernel, folder, label):
    from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, _ExtendedLimitInformation)
    from test_scheduling import test_process_priority_windows as owned
    bind, checked = owned._bind, owned._checked
    void, dword, boolean = C.c_void_p, C.c_uint32, wintypes.BOOL
    create_job = bind(kernel, "CreateJobObjectW", [void, C.c_wchar_p], void)
    limits_port = bind(kernel, "SetInformationJobObject", [void, C.c_int, void, dword], boolean)
    terminate = bind(kernel, "TerminateProcess", [void, dword], boolean)
    close = bind(kernel, "CloseHandle", [void], boolean)
    duplicate = bind(kernel, "DuplicateHandle",
                     [void, void, void, C.POINTER(void), dword, boolean, dword], boolean)
    current = bind(kernel, "GetCurrentProcess", [], void)()
    in_job = bind(kernel, "IsProcessInJob", [void, void, C.POINTER(boolean)], boolean)
    child, limited = owned._ProcessInformation(), void()
    job = create_job(None, None)
    checked(job, "CreateJobObjectW")
    try:
        limits = _ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | owned._JOB_LIMIT_ACTIVE_PROCESS
        limits.BasicLimitInformation.ActiveProcessLimit = 1
        checked(limits_port(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                            C.byref(limits), C.sizeof(limits)), "SetInformationJobObject")
        marker, nonce = folder / label, uuid4().hex
        owned._create_in_job(kernel, job, child, [sys.executable, "-I", "-S", "-c",
            owned._CHILD + f"import time\ntime.sleep({_MAX_CHILD_SECONDS})\n", str(marker), nonce])
        owned._wait_for_proof(child.dwProcessId,
            lambda: owned._wait_on(kernel, child.hProcess, 0) == owned._WAIT_TIMEOUT, marker, nonce)
        member = boolean()
        checked(in_job(child.hProcess, job, C.byref(member)) and member.value, "owned job containment")
        # All observations borrow only this exact query/synchronize duplicate,
        # not a PID reopened from the UI or an unrelated process.
        checked(duplicate(current, child.hProcess, current, C.byref(limited), 0x101000, False, 0)
                and limited.value, "DuplicateHandle(query-only)")
        yield child.dwProcessId, limited.value
    finally:
        try:
            if limited.value:
                checked(close(limited), "CloseHandle(query-only)")
        finally:
            try:
                if child.hProcess:
                    owned._dispose_owned(
                        wait=lambda ms: owned._wait_on(kernel, child.hProcess, ms),
                        terminate=lambda: checked(terminate(child.hProcess, 1), "TerminateProcess(owned child)"),
                        close_job=lambda: checked(close(job), "CloseHandle(owned job)"),
                        close_process=lambda: checked(close(child.hProcess), "CloseHandle(owned process)"))
                else:
                    checked(close(job), "CloseHandle(empty job)")
            finally:
                if child.hThread:
                    checked(close(child.hThread), "CloseHandle(owned primary thread)")


class Reader:
    """Read both restrictions and priority from one retained query-only handle."""

    def __init__(self, kernel, child, caller):
        from test_scheduling import test_process_priority_windows as owned
        self.kernel = kernel
        self.pid, self.handle = child
        self.caller = caller
        self.owned = owned
        b, h, u, w = owned._bind, C.c_void_p, C.c_uint32, C.c_uint16
        boolean, wordptr = wintypes.BOOL, C.c_size_t
        self.get_pid = b(kernel, "GetProcessId", [h], u)
        timeptr = C.POINTER(wintypes.FILETIME)
        self.times = b(kernel, "GetProcessTimes", [h] + [timeptr] * 4, boolean)
        self.groups = b(kernel, "GetActiveProcessorGroupCount", [], w)
        self.process_groups = b(kernel, "GetProcessGroupAffinity", [h, C.POINTER(w), C.POINTER(w)], boolean)
        self.get_mask = b(kernel, "GetProcessAffinityMask", [h, C.POINTER(wordptr), C.POINTER(wordptr)], boolean)
        self.get_sets = b(kernel, "GetProcessDefaultCpuSets", [h, C.POINTER(u), u, C.POINTER(u)], boolean)
        self.priority = b(kernel, "GetPriorityClass", [h], u)
        self.query_sets = b(kernel, "GetSystemCpuSetInformation", [h, u, C.POINTER(u), h, u], boolean)
        self.creation = self.identity()
        # Use the real read-only ordinary process eligibility path as an
        # extra admission sanity check; do not derive any authority from it.
        from desktop.scheduling.process_instance_observation import ProcessInstanceObserver
        observer = ProcessInstanceObserver()
        evidence = observer.target(self.handle, self.pid, Path(sys.executable).name)
        require(observer.valid() and evidence is not None, "owned_child_not_ordinary_exact_target")

    def identity(self):
        h = self.handle
        require(self.owned._wait_on(self.kernel, h, 0) == self.owned._WAIT_TIMEOUT and self.get_pid(h) == self.pid,
                "owned_child_identity_lost")
        parts = [wintypes.FILETIME() for _ in range(4)]
        self.owned._checked(self.times(h, *(C.byref(v) for v in parts)), "GetProcessTimes")
        created = (int(parts[0].dwHighDateTime) << 32) | int(parts[0].dwLowDateTime)
        require(created > 0, "owned_child_creation_unavailable")
        return created

    def read(self):
        require(_observed_ordinary_scope() == self.caller, "ordinary_scope_changed")
        h = self.handle
        require(self.identity() == self.creation and self.groups() == 1, "owned_child_or_topology_changed")
        count, group = C.c_uint16(1), C.c_uint16(0xffff)
        checked = self.owned._checked
        checked(self.process_groups(h, C.byref(count), C.byref(group)), "GetProcessGroupAffinity")
        require((count.value, group.value) == (1, 0), "unsupported_processor_group")
        mask, system = C.c_size_t(), C.c_size_t()
        checked(self.get_mask(h, C.byref(mask), C.byref(system)), "GetProcessAffinityMask")
        ids, actual = (C.c_uint32 * 64)(), C.c_uint32()
        checked(self.get_sets(h, ids, len(ids), C.byref(actual)), "GetProcessDefaultCpuSets")
        priority = self.priority(h)
        require(0 < mask.value <= system.value and not mask.value & ~system.value
                and actual.value <= len(ids) and priority != 0 and self.identity() == self.creation
                and self.groups() == 1, "current_owned_settings_unverified")
        return Readback(self.pid, self.creation, mask.value, system.value,
                        tuple(sorted(int(n) for n in ids[:actual.value])), priority)

    def candidates(self, system):
        from core.scheduling.cpu_set_map import _collect_records, _parse_records
        def query(buffer):
            size = C.c_uint32()
            cap = len(buffer) if buffer is not None else 0
            target = (C.c_ubyte * cap).from_buffer(buffer) if cap else None
            ok = self.query_sets(target, cap, C.byref(size), self.handle, 0)
            return bool(ok), 0 if ok else C.get_last_error(), size.value
        raw = _collect_records(query)
        mapped = _parse_records(raw)
        require(set(mapped) == {(0, n) for n in range(64) if system & (1 << n)}, "cpu_set_mapping_incomplete")
        eligible = {}
        offset = 0
        while offset < len(raw):
            size, kind = struct.unpack_from("<II", raw, offset)
            if kind == 0 and raw[offset + 19] == 0:
                set_id, group, number = struct.unpack_from("<IHB", raw, offset + 8)
                require(group == 0 and mapped[(group, number)] == set_id, "cpu_set_mapping_changed")
                eligible[number] = set_id
            offset += size
        require(self.identity() == self.creation, "owned_child_identity_lost")
        return eligible


def _action(description, first, second, expected_first, expected_second):
    print("\n" + description, flush=True)
    if input("Type CHECK only after completing this step in the real app (anything else stops): ").strip() != "CHECK":
        raise Blocked("operator_stopped")
    actual_first, actual_second = first.read(), second.read()
    require(actual_first == expected_first and actual_second == expected_second,
            "owned_child_independent_readback_mismatch")
    print("Independent readback matched both exact children; hard masks, CPU Set IDs and priority:", flush=True)
    print(f"A mask=0x{actual_first.mask:x} ids={actual_first.ids} priority=0x{actual_first.priority:x}; "
          f"B mask=0x{actual_second.mask:x} ids={actual_second.ids} priority=0x{actual_second.priority:x}", flush=True)


def _steps(first, second):
    a, b = first.read(), second.read()
    require(a.pid != b.pid and a.mask == b.mask == a.system == b.system
            and a.mask.bit_count() >= 2 and not a.ids and not b.ids, "fresh_owned_baseline_unavailable")
    hard_number = min(n for n in range(64) if a.mask & (1 << n))
    choices = first.candidates(a.system)
    soft_choice = next(((n, key) for n, key in sorted(choices.items()) if n != hard_number), None)
    if soft_choice is None:
        raise Blocked("distinct_eligible_soft_set_unavailable")
    soft_number, soft_id = soft_choice
    mask = 1 << hard_number
    hard_a, hard_b = replace(a, mask=mask), replace(b, mask=mask)
    soft_a = replace(a, ids=(soft_id,))
    print(f"Owned A PID={a.pid} creation={a.created}; B PID={b.pid} creation={b.created}.", flush=True)
    print(f"Both use {Path(sys.executable).name}; never select observer PID {os.getpid()} or any other process.", flush=True)
    _action(f"A only: hard binding logical processor {hard_number}, cancel the native confirmation.", first, second, a, b)
    _action(f"A only: hard binding logical processor {hard_number}, confirm and verify displayed result.", first, second, hard_a, b)
    _action("A only: read original restoration candidate, confirm restore; verify original mask.", first, second, a, b)
    require(first.candidates(a.system).get(soft_number) == soft_id, "soft_eligibility_changed")
    _action(f"A only: soft preference logical processor {soft_number} (not hard binding), confirm and verify.", first, second, soft_a, b)
    _action("A only: confirm restoration to the originally empty default CPU Set.", first, second, a, b)
    _action(f"Create a disposable group with ONLY A and B; whole-group hard logical {hard_number}; "
            "confirm both native prompts and verify both target results.", first, second, hard_a, hard_b)
    _action("Restore A alone via its original candidate; leave B unchanged.", first, second, a, hard_b)
    _action("Restore B alone; verify original. Delete only the disposable test group.", first, second, a, b)


def main():
    if not opted_in(sys.argv[1:], os.environ, sys.platform, C.sizeof(C.c_void_p), sysconfig.get_platform()):
        print(f"{MARKER} BLOCKED reason=isolated_manual_opt_in_required", flush=True)
        return 3
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests" / "python")]
    try:
        caller = _authorized_preflight()
        kernel = C.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        with TemporaryDirectory(prefix="ppm-owned-exact-group-") as folder:
            with ExitStack() as stack:
                a = stack.enter_context(_owned_child(kernel, Path(folder), "A"))
                b = stack.enter_context(_owned_child(kernel, Path(folder), "B"))
                _steps(Reader(kernel, a, caller), Reader(kernel, b, caller))
        # Only report pass after the exact owned subjects and handles drained.
        # Operator-operated confirmation is not automated dialog proof, and
        # unknown-native-result behavior remains mocked, not fabricated.
        print(f"{MARKER} PASS ordinary_standard_scope=observed prompts=operator_operated "
              "same_name_isolated=yes hard_readback=yes soft_default_readback=yes restore=yes "
              "group_readback=yes cancel_readback_unchanged=yes children=closed unknown_result_native=not_tested", flush=True)
        return 0
    except Blocked as error:
        print(f"{MARKER} BLOCKED reason={error}", flush=True)
        return 3
    except (Exception, KeyboardInterrupt):
        # No paths, arbitrary process identities or exception traces are
        # copied into the evidence marker.
        print(f"{MARKER} NOT_VERIFIED reason=preflight_readback_or_cleanup_failed", flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
