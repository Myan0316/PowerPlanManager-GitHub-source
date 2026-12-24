"""Collect a real, continuous Windows resource soak of the final portable EXE.

An already elevated controller and an explicit disposable-write flag are
required. Only two registered copies of the original active plan are used; the
application itself runs with the verified same-account Medium token. Settings
are changed through UI Automation, never by invoking product internals.

The default is eight awake hours with a 30-second heartbeat and 900-second
resource samples. Sleep, a long heartbeat gap, an exited/replaced instance, or
an unresponsive window prevents completion. A shorter probe is INCOMPLETE.
Even a completed collection is REVIEW_REQUIRED: measured trends and unobserved
hardware/scan behavior require review, and no invented resource threshold is
used to claim P1-02 passed. Exit 2 includes these honest non-pass outcomes.

Share only resource-soak.json, resource-samples.csv and resource-timeline.jsonl.
The per-run private directory contains recovery backups and an isolated profile.
No desktop screenshots, arbitrary titles, or private paths are collected.
"""

import argparse
import csv
import ctypes as C
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native
from desktop_cases.desktop_acceptance import DesktopUI, TestPlans, prepare_token, wait_for
from power_cases.power_acceptance import hidden_attributes


ROOT = Path(__file__).resolve().parents[3]
REQUIRED_SECONDS = 8 * 60 * 60
HEARTBEAT_SECONDS = 30
MAX_HEARTBEAT_GAP = 90
SLEEP_TOLERANCE_SECONDS = 2
STATES = ("foreground", "minimized", "tray", "restored_foreground")
DWORD, BOOL, HANDLE = C.c_uint32, C.c_int32, C.c_void_p
WAIT_TIMEOUT, WAIT_OBJECT_0 = 258, 0
PROCESS_ACCESS = 0x1000 | 0x00100000  # QUERY_LIMITED_INFORMATION | SYNCHRONIZE

# Declarations checked against the Microsoft Win32 reference, not host-sized
# c_long (which is 64-bit on some non-Windows Python build hosts).
API_REFERENCES = [
    "https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo",
    "https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex",
    "https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes",
    "https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesshandlecount",
    "https://learn.microsoft.com/en-us/windows/win32/api/tlhelp32/ns-tlhelp32-threadentry32",
    "https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information",
    "https://learn.microsoft.com/en-us/windows/win32/api/realtimeapiset/nf-realtimeapiset-queryunbiasedinterrupttime",
    "https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-gettickcount64",
    "https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendmessagetimeoutw",
    "https://learn.microsoft.com/en-us/windows/win32/api/jobapi/nf-jobapi-isprocessinjob",
]


class Incomplete(RuntimeError):
    pass


class FILETIME(C.Structure):
    _fields_ = [("Low", DWORD), ("High", DWORD)]

    @property
    def value(self):
        return (self.High << 32) | self.Low


class PROCESS_MEMORY_COUNTERS_EX(C.Structure):
    _fields_ = [("cb", DWORD), ("PageFaultCount", DWORD)] + [
        (name, C.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
            "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]


class THREADENTRY32(C.Structure):
    _fields_ = [("dwSize", DWORD), ("cntUsage", DWORD), ("th32ThreadID", DWORD),
                ("th32OwnerProcessID", DWORD), ("tpBasePri", C.c_int32),
                ("tpDeltaPri", C.c_int32), ("dwFlags", DWORD)]


class JOB_ACCOUNTING(C.Structure):
    _fields_ = [(name, C.c_int64) for name in (
        "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime",
        "ThisPeriodTotalKernelTime")] + [(name, DWORD) for name in (
            "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses",
            "TotalTerminatedProcesses")]


def error_details(error):
    """Exception classes/codes are evidence; exception strings can contain PII."""
    result = {"exception_type": type(error).__name__}
    if isinstance(error, (AssertionError, native.Blocked, Incomplete)):
        result["message"] = str(error)
    if isinstance(error, OSError):
        result["winerror"] = getattr(error, "winerror", None) or error.errno
    return result


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


class Journal:
    def __init__(self, path):
        self.file = path.open("w", encoding="utf-8", newline="\n")
        self.lock = threading.Lock()
        self.started = time.monotonic()

    def write(self, event, **values):
        record = {"event": event, "utc": datetime.now(timezone.utc).isoformat(),
                  "controller_seconds": round(time.monotonic() - self.started, 3), **values}
        with self.lock:
            self.file.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            self.file.flush()

    def close(self):
        with self.lock:
            self.file.close()


class RecoverablePlans(TestPlans):
    """Keep TestPlans' exact ownership rules, plus a private crash-recovery ledger."""

    def command(self, *arguments):
        if arguments and arguments[0] in ("/duplicatescheme", "/changename", "/setactive", "/delete"):
            self.checkpoint()
        return super().command(*arguments)

    def checkpoint(self):
        target = self.directory / "recovery-ledger.private.json"
        pending = target.with_suffix(".pending")
        pending.write_text(json.dumps({"original_active": self.original_active,
                                      "original_plan_hashes": self.original,
                                      "owned_guids": self.owned,
                                      "backup": "original-active.pow"}, indent=2), encoding="utf-8")
        pending.replace(target)

    def restore(self):
        super().restore()
        expected = self.record.get("original_backup_sha256")
        if expected:
            backup = self.directory / "original-active.pow"
            if not backup.is_file() or hashlib.sha256(backup.read_bytes()).hexdigest() != expected:
                raise AssertionError("The original active-plan recovery backup changed or disappeared.")
            self.record["original_backup_unchanged"] = True


class ResourceAPI:
    def __init__(self):
        system = Path(os.environ["SystemRoot"]) / "System32"
        self.kernel = C.WinDLL(str(system / "kernel32.dll"), use_last_error=True)
        self.psapi = C.WinDLL(str(system / "psapi.dll"), use_last_error=True)
        self.user = C.WinDLL(str(system / "user32.dll"), use_last_error=True)
        ft = C.POINTER(FILETIME)
        bindings = [
            (self.kernel, "OpenProcess", [DWORD, BOOL, DWORD], HANDLE),
            (self.kernel, "CloseHandle", [HANDLE], BOOL),
            (self.kernel, "WaitForSingleObject", [HANDLE, DWORD], DWORD),
            (self.kernel, "IsProcessInJob", [HANDLE, HANDLE, C.POINTER(BOOL)], BOOL),
            (self.kernel, "GetProcessTimes", [HANDLE, ft, ft, ft, ft], BOOL),
            (self.kernel, "GetProcessHandleCount", [HANDLE, C.POINTER(DWORD)], BOOL),
            (self.kernel, "QueryFullProcessImageNameW", [HANDLE, DWORD, C.c_wchar_p, C.POINTER(DWORD)], BOOL),
            (self.kernel, "QueryInformationJobObject", [HANDLE, C.c_int, C.c_void_p, DWORD, C.POINTER(DWORD)], BOOL),
            (self.kernel, "QueryUnbiasedInterruptTime", [C.POINTER(C.c_uint64)], BOOL),
            (self.kernel, "GetTickCount64", [], C.c_uint64),
            (self.kernel, "GetActiveProcessorCount", [C.c_uint16], DWORD),
            (self.kernel, "CreateToolhelp32Snapshot", [DWORD, DWORD], HANDLE),
            (self.kernel, "Thread32First", [HANDLE, C.POINTER(THREADENTRY32)], BOOL),
            (self.kernel, "Thread32Next", [HANDLE, C.POINTER(THREADENTRY32)], BOOL),
            (self.psapi, "GetProcessMemoryInfo", [HANDLE, C.POINTER(PROCESS_MEMORY_COUNTERS_EX), DWORD], BOOL),
            (self.user, "IsWindow", [HANDLE], BOOL),
            (self.user, "IsWindowVisible", [HANDLE], BOOL),
            (self.user, "IsIconic", [HANDLE], BOOL),
            (self.user, "GetForegroundWindow", [], HANDLE),
            (self.user, "GetWindowThreadProcessId", [HANDLE, C.POINTER(DWORD)], DWORD),
            (self.user, "SendMessageTimeoutW", [HANDLE, DWORD, C.c_size_t, C.c_ssize_t,
                                               DWORD, DWORD, C.POINTER(C.c_size_t)], C.c_ssize_t),
        ]
        for dll, name, arguments, result in bindings:
            function = getattr(dll, name)
            function.argtypes, function.restype = arguments, result
        if (C.sizeof(FILETIME), C.sizeof(PROCESS_MEMORY_COUNTERS_EX),
                C.sizeof(THREADENTRY32), C.sizeof(JOB_ACCOUNTING)) != (8, 80, 28, 48):
            raise native.Blocked("Resource structures do not match the Windows x64 ABI.")
        self.processors = int(self.kernel.GetActiveProcessorCount(0xffff))
        if not self.processors:
            raise native.Blocked("The logical processor count could not be read.")

    @staticmethod
    def check(value, operation):
        if not value:
            raise OSError(C.get_last_error(), operation)
        return value

    def alive(self, handle):
        result = self.kernel.WaitForSingleObject(handle, 0)
        if result not in (WAIT_TIMEOUT, WAIT_OBJECT_0):
            self.check(False, "WaitForSingleObject")
        return result == WAIT_TIMEOUT

    def times(self, handle):
        values = [FILETIME() for _ in range(4)]
        self.check(self.kernel.GetProcessTimes(handle, *(C.byref(value) for value in values)),
                   "GetProcessTimes")
        return {"creation_filetime": values[0].value, "kernel_100ns": values[2].value,
                "user_100ns": values[3].value}

    def clock(self):
        before = self.kernel.GetTickCount64()
        awake = C.c_uint64()
        self.check(self.kernel.QueryUnbiasedInterruptTime(C.byref(awake)), "QueryUnbiasedInterruptTime")
        after = self.kernel.GetTickCount64()
        if after - before > 250:
            raise Incomplete("Clock acquisition was suspended; continuity is unconfirmed.")
        return {"awake_100ns": awake.value, "tick_ms": (before + after) / 2}

    def thread_counts(self, pids):
        snapshot = self.kernel.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if snapshot in (None, C.c_void_p(-1).value):
            self.check(False, "CreateToolhelp32Snapshot(threads)")
        result = {pid: 0 for pid in pids}
        try:
            entry = THREADENTRY32()
            entry.dwSize = C.sizeof(entry)
            ok = self.kernel.Thread32First(snapshot, C.byref(entry))
            while ok:
                if entry.dwSize < THREADENTRY32.th32OwnerProcessID.offset + C.sizeof(DWORD):
                    raise native.Blocked("Toolhelp returned an incomplete thread entry.")
                if entry.th32OwnerProcessID in result:
                    result[entry.th32OwnerProcessID] += 1
                entry.dwSize = C.sizeof(entry)
                ok = self.kernel.Thread32Next(snapshot, C.byref(entry))
            if C.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                self.check(False, "Thread32First/Next")
            return result
        finally:
            self.kernel.CloseHandle(snapshot)

    def responsive(self, hwnd, expected_pid):
        if not self.user.IsWindow(hwnd):
            raise AssertionError("The original application window was destroyed during the soak.")
        owner = DWORD()
        self.check(self.user.GetWindowThreadProcessId(hwnd, C.byref(owner)), "GetWindowThreadProcessId")
        if owner.value != expected_pid:
            raise AssertionError("The application window handle was reused by another process.")
        answer = C.c_size_t()
        C.set_last_error(0)
        start = time.perf_counter()
        ok = self.user.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002 | 0x0020, 2000, C.byref(answer))
        if not ok:
            raise AssertionError("The owned window did not answer WM_NULL within two seconds; error "
                                 + str(C.get_last_error()))
        return round((time.perf_counter() - start) * 1000, 3)


class ResourceSampler:
    """Retain handles while live and identify every process by PID + creation time."""

    def __init__(self, api, child, journal):
        self.api, self.child, self.journal = api, child, journal
        self.lock = threading.RLock()
        self.live, self.history, self.previous = {}, {}, {}
        self.job_previous = None
        self.errors = []
        self.main_identity = (child.pid, child.record["created"])

    def observe(self):
        with self.lock:
            for pid, item in list(self.live.items()):
                if not self.api.alive(item["handle"]):
                    self.journal.write("process_exit", **item["public"])
                    self.api.kernel.CloseHandle(item["handle"])
                    del self.live[pid]
            for pid in self.child.pids():
                if pid in self.live:
                    continue
                handle = self.api.kernel.OpenProcess(PROCESS_ACCESS, False, pid)
                if not handle:
                    code = C.get_last_error()
                    if pid not in self.child.pids():
                        self.journal.write("short_lived_process_not_pinned", pid=pid)
                        continue
                    problem = {"api": "OpenProcess", "pid": pid, "winerror": code}
                    self.errors.append(problem)
                    self.journal.write("measurement_error", **problem)
                    continue
                identity_read_started = False
                try:
                    belongs = BOOL()
                    self.api.check(self.api.kernel.IsProcessInJob(handle, self.child.job, C.byref(belongs)),
                                   "IsProcessInJob")
                    if not belongs.value or not self.api.alive(handle):
                        continue  # A stale PID can never grant sampling/cleanup authority.
                    identity_read_started = True
                    timing = self.api.times(handle)
                    length, name = DWORD(32768), C.create_unicode_buffer(32768)
                    self.api.check(self.api.kernel.QueryFullProcessImageNameW(
                        handle, 0, name, C.byref(length)), "QueryFullProcessImageNameW")
                    basename = Path(name.value).name.lower()
                    label = basename if basename in {
                        "powerplanmanager.exe", "msedgewebview2.exe", "powercfg.exe"} else (
                            "owned-image-" + hashlib.sha256(basename.encode()).hexdigest()[:12])
                    public = {"pid": pid, "creation_filetime": timing["creation_filetime"],
                              "image": label, "role": "main" if pid == self.child.pid else "child"}
                    key = (pid, timing["creation_filetime"])
                    self.live[pid] = {"handle": handle, "public": public, "key": key}
                    self.history[key] = public
                    handle = None
                    self.journal.write("process_observed", **public)
                except OSError as error:
                    # Identity queries can fail while a verified Job member is
                    # exiting, just before its retained handle becomes signaled.
                    # Only that same handle's exit can explain the read failure.
                    exit_state = (self.api.kernel.WaitForSingleObject(handle, 1000)
                                  if handle and identity_read_started else None)
                    if exit_state == WAIT_OBJECT_0:
                        self.journal.write("short_lived_process_not_pinned", pid=pid)
                    else:
                        problem = {"api": "pin process identity", "pid": pid, **error_details(error)}
                        if exit_state is not None:
                            problem["identity_exit_wait_result"] = int(exit_state)
                        self.errors.append(problem)
                        self.journal.write("measurement_error", **problem)
                finally:
                    if handle:
                        self.api.kernel.CloseHandle(handle)
            main = self.live.get(self.child.pid)
            if main is None or main["key"] != self.main_identity:
                if self.child.exited():
                    raise AssertionError("The original main process exited before the soak finished.")
                raise native.Blocked("The original main-process identity could not be pinned.")
            if self.api.times(main["handle"])["creation_filetime"] != self.main_identity[1]:
                raise AssertionError("The original process identity changed.")
            return {pid: item["public"].copy() for pid, item in self.live.items()}

    def sample(self, clock, elapsed, mode, auto, index):
        with self.lock:
            self.observe()
            errors = []
            try:
                threads = self.api.thread_counts(self.live)
            except Exception as error:
                threads = {}
                errors.append({"api": "Toolhelp thread count", **error_details(error)})
            rows = []
            for pid, item in self.live.items():
                row = {**item["public"], "private_bytes": None, "working_set_bytes": None,
                       "handle_count": None, "thread_count": None, "cpu_one_core_percent": None,
                       "cpu_machine_percent": None, "cpu_interval_seconds": None,
                       "state": "live", "errors": []}
                if not self.api.alive(item["handle"]):
                    row["state"] = "exited_during_sample"
                    row["errors"].append({"api": "process exited during sample"})
                    rows.append(row)
                    continue
                for metric in ("times", "memory", "handles"):
                    try:
                        if metric == "times":
                            timing = self.api.times(item["handle"])
                            if timing["creation_filetime"] != item["key"][1]:
                                raise AssertionError("A sampled process identity changed.")
                            row.update(timing)
                            total = timing["kernel_100ns"] + timing["user_100ns"]
                            previous = self.previous.get(item["key"])
                            if previous:
                                interval = (clock["awake_100ns"] - previous[0]) / 1e7
                                if interval <= 0 or total < previous[1]:
                                    raise Incomplete("Process CPU counters moved backwards.")
                                percent = (total - previous[1]) / 1e7 / interval * 100
                                row.update(cpu_one_core_percent=percent,
                                           cpu_machine_percent=percent / self.api.processors,
                                           cpu_interval_seconds=interval)
                            self.previous[item["key"]] = (clock["awake_100ns"], total)
                        elif metric == "memory":
                            memory = PROCESS_MEMORY_COUNTERS_EX()
                            memory.cb = C.sizeof(memory)
                            self.api.check(self.api.psapi.GetProcessMemoryInfo(
                                item["handle"], C.byref(memory), memory.cb), "GetProcessMemoryInfo")
                            row.update(private_bytes=memory.PrivateUsage, working_set_bytes=memory.WorkingSetSize)
                        else:
                            count = DWORD()
                            self.api.check(self.api.kernel.GetProcessHandleCount(
                                item["handle"], C.byref(count)), "GetProcessHandleCount")
                            row["handle_count"] = count.value
                    except (AssertionError, Incomplete):
                        raise
                    except Exception as error:
                        row["errors"].append({"api": metric, **error_details(error)})
                if not self.api.alive(item["handle"]):
                    row["state"] = "exited_during_sample"
                    row["errors"].append({"api": "process exited during sample"})
                elif pid in threads and threads[pid] > 0:
                    row["thread_count"] = threads[pid]
                else:
                    row["errors"].append({"api": "thread snapshot incomplete or process exited"})
                rows.append(row)
            accounting = JOB_ACCOUNTING()
            self.api.check(self.api.kernel.QueryInformationJobObject(
                self.child.job, 1, C.byref(accounting), C.sizeof(accounting), None),
                "QueryInformationJobObject(accounting)")
            total = accounting.TotalKernelTime + accounting.TotalUserTime
            aggregate = {"role": "job", "kernel_100ns": accounting.TotalKernelTime,
                         "user_100ns": accounting.TotalUserTime, "cpu_one_core_percent": None,
                         "cpu_machine_percent": None, "cpu_interval_seconds": None,
                         "active_processes": accounting.ActiveProcesses,
                         "total_processes_including_exited": accounting.TotalProcesses}
            if self.job_previous:
                interval = (clock["awake_100ns"] - self.job_previous[0]) / 1e7
                if interval <= 0 or total < self.job_previous[1]:
                    raise Incomplete("Job accounting counters moved backwards.")
                percent = (total - self.job_previous[1]) / 1e7 / interval * 100
                aggregate.update(cpu_one_core_percent=percent, cpu_machine_percent=percent / self.api.processors,
                                 cpu_interval_seconds=interval)
            self.job_previous = (clock["awake_100ns"], total)
            surviving = [row for row in rows if row["state"] == "live"]
            for metric in ("private_bytes", "working_set_bytes", "handle_count", "thread_count"):
                aggregate[metric] = (sum(row[metric] for row in surviving)
                                     if surviving and all(row[metric] is not None for row in surviving) else None)
            if not any(row["role"] == "main" for row in surviving):
                raise AssertionError("The original main process exited during a resource sample.")
            aggregate["sampled_live_processes"] = len(surviving)
            aggregate["errors"] = [*errors, *(problem for row in surviving for problem in row["errors"])]
            complete = not errors and all(not row["errors"] for row in surviving)
            result = {"index": index, "elapsed_awake_seconds": elapsed, **clock, "mode": mode,
                      "auto_enabled": auto, "complete": complete, "errors": errors,
                      "snapshot_is_atomic": False,
                      "exited_during_sample": sum(row["state"] != "live" for row in rows),
                      "processes": rows, "job": aggregate}
            self.journal.write("resource_sample", **result)
            return result

    def close(self, wait_for_exit=False):
        with self.lock:
            pending = []
            deadline = time.monotonic() + 10
            for item in self.live.values():
                timeout = max(0, int((deadline - time.monotonic()) * 1000))
                if wait_for_exit and self.api.kernel.WaitForSingleObject(item["handle"], timeout) != WAIT_OBJECT_0:
                    pending.append(item["public"])
                self.api.kernel.CloseHandle(item["handle"])
            self.live.clear()
            return pending


class Continuity:
    """The independent heartbeat keeps measuring while a UIA call is in progress."""

    def __init__(self, api, sampler, hwnd, journal):
        self.api, self.sampler, self.hwnd, self.journal = api, sampler, hwnd, journal
        owner = DWORD()
        api.check(api.user.GetWindowThreadProcessId(hwnd, C.byref(owner)), "GetWindowThreadProcessId")
        self.owner = owner.value
        identities = sampler.observe()
        if self.owner not in identities:
            raise native.Blocked("The application window is not owned by this job.")
        self.owner_creation = identities[self.owner]["creation_filetime"]
        self.start = self.previous = api.clock()
        self.last = self.start
        self.stopped = threading.Event()
        self.fault = None
        self.count = 0
        self.thread = threading.Thread(target=self.loop, name="acceptance-heartbeat", daemon=True)

    def beat(self):
        reading = self.api.clock()
        awake_delta = (reading["awake_100ns"] - self.previous["awake_100ns"]) / 1e7
        tick_delta = (reading["tick_ms"] - self.previous["tick_ms"]) / 1000
        awake_total = (reading["awake_100ns"] - self.start["awake_100ns"]) / 1e7
        tick_total = (reading["tick_ms"] - self.start["tick_ms"]) / 1000
        difference = tick_total - awake_total
        self.journal.write("heartbeat_clock", **reading, awake_seconds=awake_total,
                           tick_seconds=tick_total, awake_delta=awake_delta, tick_delta=tick_delta,
                           sleep_bias_seconds=difference)
        if min(awake_delta, tick_delta) < 0:
            raise Incomplete("A continuity clock moved backwards.")
        if tick_delta > MAX_HEARTBEAT_GAP:
            raise Incomplete("A heartbeat gap exceeded 90 seconds; continuous observation is unconfirmed.")
        if difference > SLEEP_TOLERANCE_SECONDS or tick_delta - awake_delta > SLEEP_TOLERANCE_SECONDS:
            raise Incomplete("Sleep or hibernation interrupted this continuous run.")
        identities = self.sampler.observe()
        if (self.owner not in identities
                or identities[self.owner]["creation_filetime"] != self.owner_creation):
            raise AssertionError("The original window-owning process exited or was replaced.")
        latency = self.api.responsive(self.hwnd, self.owner)
        self.last, self.previous = reading, reading
        self.count += 1
        self.journal.write("heartbeat_ok", number=self.count, response_ms=latency,
                           visible=bool(self.api.user.IsWindowVisible(self.hwnd)),
                           minimized=bool(self.api.user.IsIconic(self.hwnd)),
                           foreground=self.api.user.GetForegroundWindow() == self.hwnd,
                           processes=list(identities.values()))

    def loop(self):
        try:
            while not self.stopped.wait(HEARTBEAT_SECONDS):
                self.beat()
        except Exception as error:
            self.fault = error
            self.journal.write("continuity_failure", **error_details(error))
            self.stopped.set()

    def check(self):
        if self.fault:
            raise self.fault

    def close(self):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(5)
        if self.thread.is_alive():
            raise native.Blocked("The heartbeat did not stop; native evidence collection is incomplete.")


def restore_window(ui, api):
    if not api.user.IsWindowVisible(ui.hwnd):
        ui.restore_from_tray()
    if api.user.IsIconic(ui.hwnd):
        ui.window.restore()
    ui.window.set_focus()
    wait_for(lambda: api.user.IsWindowVisible(ui.hwnd) and not api.user.IsIconic(ui.hwnd),
             "restored soak window", child=ui.child)


def apply_mode(ui, api, mode, journal):
    restore_window(ui, api)
    if mode == "minimized":
        ui.window.minimize()
        wait_for(lambda: api.user.IsIconic(ui.hwnd), "minimized soak window", child=ui.child)
    elif mode == "tray":
        ui.close_request()
        wait_for(lambda: not api.user.IsWindowVisible(ui.hwnd), "soak window hidden to tray", child=ui.child)
        ui.tray_icon()
    else:
        wait_for(lambda: api.user.GetForegroundWindow() == ui.hwnd,
                 "foreground soak window", child=ui.child)
    journal.write("visibility_transition", mode=mode,
                  visible=bool(api.user.IsWindowVisible(ui.hwnd)), minimized=bool(api.user.IsIconic(ui.hwnd)))


CSV_FIELDS = ("sample", "elapsed_awake_seconds", "mode", "auto_enabled", "window_visible",
              "window_minimized", "window_foreground", "role", "state", "pid",
              "creation_filetime", "image", "kernel_100ns", "user_100ns", "cpu_interval_seconds",
              "cpu_one_core_percent", "cpu_machine_percent", "private_bytes", "working_set_bytes",
              "handle_count", "thread_count", "active_processes", "sampled_live_processes", "total_processes_including_exited",
              "measurement_errors")


def write_sample(writer, file, sample):
    context = {"sample": sample["index"], "elapsed_awake_seconds": sample["elapsed_awake_seconds"],
               "mode": sample["mode"], "auto_enabled": sample["auto_enabled"]}
    context.update({"window_" + name: value for name, value in sample.get("window_state", {}).items()})
    for row in [*sample["processes"], sample["job"]]:
        value = {**context, **{key: row.get(key) for key in CSV_FIELDS if key not in context},
                 "measurement_errors": json.dumps(row.get("errors", sample["errors"]), ensure_ascii=True)}
        writer.writerow(value)
    file.flush()
    os.fsync(file.fileno())


def trend_summary(samples):
    """Describe real measurements; these are review candidates, not leak verdicts."""
    groups = {}
    for sample in samples:
        for row in [sample["job"], *(item for item in sample["processes"] if item["role"] == "main")]:
            for metric in ("private_bytes", "handle_count", "thread_count", "cpu_one_core_percent"):
                value = row.get(metric)
                if value is not None:
                    key = (row["role"], sample["mode"], sample["auto_enabled"], metric)
                    groups.setdefault(key, []).append((sample["elapsed_awake_seconds"], value))
    output = []
    for (role, mode, auto, metric), values in sorted(groups.items()):
        # Remove the first observation of each comparable mode/phase as warm-up.
        series = values[1:] if len(values) > 2 else values
        entry = {"role": role, "mode": mode, "auto_enabled": auto, "metric": metric,
                 "observations": len(values), "review_observations": len(series),
                 "first_observation_omitted_as_warmup": len(values) > 2,
                 "first": series[0][1], "last": series[-1][1], "net_change": series[-1][1] - series[0][1],
                 "minimum": min(y for _, y in series), "maximum": max(y for _, y in series),
                 "slope_per_hour": None, "strictly_increasing": None, "review_required": True}
        if len(series) >= 2:
            average_x = sum(x for x, _ in series) / len(series)
            average_y = sum(y for _, y in series) / len(series)
            denominator = sum((x - average_x) ** 2 for x, _ in series)
            entry["slope_per_hour"] = (sum((x - average_x) * (y - average_y) for x, y in series)
                                       / denominator * 3600) if denominator else None
            entry["strictly_increasing"] = all(b[1] > a[1] for a, b in zip(series, series[1:]))
        entry["growth_candidate"] = len(series) >= 3 and entry["strictly_increasing"] is True
        output.append(entry)
    return {"status": "REVIEW_REQUIRED", "automatic_pass_thresholds": None,
            "method": "Separate main/job, visibility and auto state; omit first comparable observation when possible; least-squares slope.",
            "series": output}


def run(args):
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "resource-soak.json"
    report = {"status": "BLOCKED", "case": "P1-02", "full_p1_02_acceptance": "BLOCKED",
              "required_seconds": REQUIRED_SECONDS, "requested_seconds": args.hours * 3600,
              "sample_seconds": args.sample_seconds, "standard_sample_seconds": 900,
              "heartbeat_seconds": HEARTBEAT_SECONDS, "maximum_heartbeat_gap_seconds": MAX_HEARTBEAT_GAP,
              "sleep_detection_tolerance_seconds": SLEEP_TOLERANCE_SECONDS,
              "platform": platform.platform(), "commit": os.environ.get("GITHUB_SHA"),
              "evidence_kind": "final EXE, UI Automation, native Windows process and job counters",
              "measurement_definitions": {
                  "private_bytes": "PROCESS_MEMORY_COUNTERS_EX.PrivateUsage: private committed bytes, not working set",
                  "cpu_one_core_percent": "delta(kernel+user 100ns) / delta awake time; one logical CPU = 100%, may exceed 100%",
                  "cpu_machine_percent": "one-core percentage divided by GetActiveProcessorCount(ALL_PROCESSOR_GROUPS)",
                  "job_cpu": "Job accounting includes terminated children missed between observations",
                  "live_totals": "Non-atomic sum of successfully measured surviving job members; unavailable values stay null",
                  "first_cpu_sample": "No interval percentage until a second sample of the same PID + creation time",
              },
              "sources": API_REFERENCES, "samples": [], "power": {}, "ui": {},
              "not_verified": ["resource-growth interpretation requires human review",
                               "hardware sampling every 1.5-2 seconds and immediate pause/resume",
                               "absence of internal process scans while automatic switching is off",
                               "real matching-process auto-switching (no trigger is launched)",
                               "popups or foreground changes between periodic observations",
                               "real UAC and a separately logged-on standard account"],
              "public_files": ["resource-soak.json", "resource-samples.csv", "resource-timeline.jsonl"]}
    win = token = plans = base = child = ui = api = sampler = guard = None
    journal = csv_file = None
    attributes = None
    collected = False
    try:
        if os.name != "nt" or C.sizeof(HANDLE) != 8:
            raise native.Blocked("Native Windows x64 is required.")
        if not (args.allow_local_disposable_writes or args.allow_disposable_ci_writes):
            raise native.Blocked("Explicit permission for this run's registered disposable power-plan copies is required.")
        if args.allow_disposable_ci_writes and os.environ.get("GITHUB_ACTIONS") != "true":
            raise native.Blocked("The disposable CI flag requires GITHUB_ACTIONS=true.")
        if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and args.hours >= 6:
            raise native.Blocked("GitHub-hosted jobs have a six-hour limit; run the eight-hour soak on the test PC or one self-hosted runner.")
        win = native.Win32()
        caller = win.process_token()
        if not caller["elevated"]:
            raise native.Blocked("The controller must already be elevated; this script never elevates itself.")
        if not win.desktop_state()["interactive_window_station"]:
            raise native.Blocked("An interactive Windows desktop is required.")
        try:
            import pywinauto
        except ImportError as error:
            raise native.Blocked("pywinauto is required for the final EXE's accessible desktop controls.") from error
        report["automation_version"] = pywinauto.__version__
        report["write_authorization"] = ("local_registered_copies" if args.allow_local_disposable_writes
                                          else "disposable_ci_registered_copies")
        report["controller_token"] = native.public_token(caller, caller["_user_sid"])
        base = Path(tempfile.mkdtemp(prefix="ppm-soak-private-", dir=output))
        extract = base / "中文 空格 便携包"
        extract.mkdir()
        exe, build, digest = native.extract_archive(args.zip.resolve(strict=True), extract)
        sys.path.insert(0, str(ROOT / "scripts"))
        from release_tools.release_metadata import source_snapshot
        if build["inputs"] != source_snapshot():
            raise AssertionError("Final ZIP does not match the complete public source snapshot under acceptance.")
        report.update(zip_sha256=digest, version=build["version"],
                      public_source_count=len(build["inputs"]), final_zip_source_hashes_match=True)
        token, user, actual, inherit_token = prepare_token(win)
        report["application_token"] = native.public_token(actual, user)
        attributes = hidden_attributes()
        (base / "hidden-attributes.private.json").write_text(
            json.dumps(attributes, sort_keys=True), encoding="utf-8")
        report["hidden_attributes_before_sha256"] = canonical_hash(attributes)
        plans = RecoverablePlans(base, report["power"])
        plans.setup()
        plans.checkpoint()
        environment = native.isolated_environment(base / "profile")
        journal = Journal(output / "resource-timeline.jsonl")
        csv_file = (output / "resource-samples.csv").open("w", encoding="utf-8", newline="")
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        child = native.Child(win, token, user, [str(exe)], environment, extract,
                             inherit_token=inherit_token)
        report["instance"] = child.record
        sys.path.insert(0, str(ROOT / "src"))
        from core.common.version import TITLE
        ui = DesktopUI(win, child, exe, TITLE, report["ui"], output)
        ui.ready()
        ui.configure({"close": "tray", "auto": False}, plans, environment)
        api = ResourceAPI()
        sampler = ResourceSampler(api, child, journal)
        apply_mode(ui, api, STATES[0], journal)
        guard = Continuity(api, sampler, ui.hwnd, journal)
        guard.beat()
        guard.thread.start()
        report.update(status="RUNNING", main_identity={"pid": child.pid,
                      "creation_filetime": child.record["created"]},
                      logical_processors=api.processors, automatic_switch_trigger="unique absent name; no process launched")
        target, next_sample, mode_index, auto = args.hours * 3600, 0.0, 0, False
        mode = STATES[0]
        while True:
            guard.check()
            clock = api.clock()
            elapsed = (clock["awake_100ns"] - guard.start["awake_100ns"]) / 1e7
            done = elapsed >= target
            if elapsed >= next_sample or done:
                sample = sampler.sample(clock, elapsed, mode, auto, len(report["samples"]))
                sample["window_state"] = {
                    "visible": bool(api.user.IsWindowVisible(ui.hwnd)),
                    "minimized": bool(api.user.IsIconic(ui.hwnd)),
                    "foreground": api.user.GetForegroundWindow() == ui.hwnd,
                }
                journal.write("resource_sample_window_state", sample=sample["index"], **sample["window_state"])
                report["samples"].append(sample)
                write_sample(writer, csv_file, sample)
                if plans.active() != plans.copies[0]["id"]:
                    raise Incomplete("The active plan changed during an absent-trigger soak; external intervention or product behavior needs review.")
                report["elapsed_awake_seconds"] = elapsed
                native.save(report_path, report, base)
                print(json.dumps({"soak_sample": sample["index"], "awake_seconds": round(elapsed, 2),
                                  "mode": mode, "auto_enabled": auto, "complete": sample["complete"]}), flush=True)
                if done:
                    guard.close()
                    guard.check()
                    guard.beat()  # Last observation must also rule out a just-resumed system.
                    collected = True
                    break
                next_sample += args.sample_seconds
                # There is no catch-up sampling: missing intervals stay missing.
                if next_sample <= elapsed:
                    raise Incomplete("A scheduled resource-sampling interval was missed.")
                if sample["index"]:
                    mode_index += 1
                    mode = STATES[mode_index % len(STATES)]
                    apply_mode(ui, api, mode, journal)
            if not auto and elapsed >= target / 2:
                restore_window(ui, api)
                ui.configure({"close": "tray", "auto": True}, plans, environment)
                auto = True
                journal.write("automatic_switch_enabled_through_ui", elapsed_awake_seconds=elapsed,
                              trigger_started=False)
                apply_mode(ui, api, mode, journal)
                report["automatic_switch_enabled_at_seconds"] = elapsed
            guard.stopped.wait(min(1.0, max(0.01, next_sample - elapsed)))
        report["collection_status"] = "COMPLETED"
        if args.hours < 8:
            report.update(status="INCOMPLETE", reason="Short probe; fewer than eight continuous hours were requested.")
        elif sampler.errors or any(not sample["complete"] for sample in report["samples"]):
            report.update(status="BLOCKED", reason="One or more required native measurements were unavailable.")
        else:
            report.update(status="REVIEW_REQUIRED", full_p1_02_acceptance="REVIEW_REQUIRED",
                          reason="Continuous collection completed; measured trends and outstanding P1-02 behavior require review.")
    except KeyboardInterrupt:
        report.update(status="INCOMPLETE", reason="Interrupted by the operator; elapsed intervals are not reusable for another run.")
    except Incomplete as error:
        report.update(status="INCOMPLETE", **error_details(error))
    except (native.Blocked, ImportError) as error:
        report.update(status="BLOCKED", **error_details(error))
    except Exception as error:
        report.update(status="FAILED", **error_details(error))
    finally:
        if guard:
            try:
                guard.close()
                report["continuity"] = {"heartbeats": guard.count, "completed_requested_duration": collected,
                                        "main_identity_continuous_for_requested_duration": collected and guard.fault is None,
                                        "awake_seconds": (guard.last["awake_100ns"] - guard.start["awake_100ns"]) / 1e7,
                                        "tick_seconds": (guard.last["tick_ms"] - guard.start["tick_ms"]) / 1000}
            except Exception as error:
                report.update(status="FAILED", heartbeat_cleanup_error=error_details(error))
        if child:
            try:
                if not child.exited() and ui and ui.hwnd:
                    start = time.monotonic()
                    ui.tray_action("彻底退出")
                    if child.wait(10) != 0 or not child.clean_naturally(start):
                        raise AssertionError("The soak instance did not exit naturally within ten seconds.")
                    ui.verify_tray_icon_removed(start)
                elif child.exited() and not collected:
                    report["unexpected_application_exit"] = True
            except Exception as error:
                report.update(status="FAILED", natural_exit_error=error_details(error))
            finally:
                try:
                    child.close()  # Only the retained Job, never a name-based process kill.
                    if child.record.get("forced_cleanup"):
                        report.update(status="FAILED", forced_instance_cleanup=True)
                except Exception as error:
                    report.update(status="FAILED", job_cleanup_error=error_details(error))
        if sampler:
            try:
                pending = sampler.close(wait_for_exit=True)
                report["process_identities"] = list(sampler.history.values())
                report["measurement_errors"] = sampler.errors
                if child:
                    child.record.pop("processes", None)  # Native helper's PID-only cache is not soak identity evidence.
                if pending:
                    report.update(status="FAILED", owned_processes_remaining=pending)
            except Exception as error:
                report.update(status="FAILED", process_handle_cleanup_error=error_details(error))
        if plans:
            try:
                plans.restore()  # Restores and reads original activity before deleting owned copies.
                report["power"]["restoration_status"] = "PASS"
            except Exception as error:
                report.update(status="FAILED", power_restoration_error=error_details(error))
        if attributes is not None:
            try:
                after = hidden_attributes()
                report["hidden_attributes_after_sha256"] = canonical_hash(after)
                if after != attributes:
                    raise AssertionError("Global hidden attributes changed; external changes were preserved for review.")
            except Exception as error:
                report.update(status="FAILED", hidden_attribute_verification_error=error_details(error))
        if win:
            win.close(token)
        report["trend_review"] = trend_summary(report["samples"])
        report["standard_15_minute_cadence"] = args.sample_seconds == 900
        report["full_p1_02_acceptance"] = report["status"]
        if journal:
            journal.write("run_finished", status=report["status"], collected=collected)
            journal.close()
        if csv_file:
            csv_file.close()
        native.save(report_path, report, base)
        print(json.dumps({"status": report["status"], "samples": len(report["samples"]),
                          "report": report_path.name}), flush=True)
    return 1 if report["status"] == "FAILED" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--hours", type=float, default=8)
    parser.add_argument("--sample-seconds", type=float, default=900)
    authorization = parser.add_mutually_exclusive_group()
    authorization.add_argument("--allow-local-disposable-writes", action="store_true")
    authorization.add_argument("--allow-disposable-ci-writes", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("--hours must be a positive finite duration.")
    if not math.isfinite(args.sample_seconds) or not 1 <= args.sample_seconds <= 900:
        parser.error("--sample-seconds must be between 1 and 900.")
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output):
        parser.error("Evidence, backups and extracted binaries must be outside the source repository.")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
