"""Read live process metrics and store process-group drafts without applying them."""

import ctypes
from dataclasses import dataclass, field
from hashlib import sha256
import hmac
import ntpath
from ctypes import wintypes
import json
import os
from pathlib import Path
from threading import Lock
import time
from uuid import uuid4

from core.common.paths import data_directory
from core.scheduling import cpu_topology
from core.scheduling.scheduling_presets import topology_key
from core.scheduling.processes import PROCESSENTRY32W, TH32CS_SNAPPROCESS

PROCESS_QUERY_AND_WAIT = 0x1000 | 0x100000
_OBSERVATION_TTL = 30
_OBSERVATION_LIMIT = 8192
_MAX_PER_SCAN = 512
_CORE_MAX_AGE = 10.0  # two-second samples must not bridge an unobserved interval

SYSTEM_PROCESS_NAMES = frozenset({
    "[system process]", "system", "registry", "memory compression",
    "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe",
    "svchost.exe", "winlogon.exe", "fontdrvhost.exe", "dwm.exe",
    "sihost.exe", "taskhostw.exe", "explorer.exe", "runtimebroker.exe",
    "searchhost.exe", "searchindexer.exe", "ctfmon.exe", "conhost.exe",
    "dllhost.exe", "spoolsv.exe", "audiodg.exe", "wudfhost.exe",
    "nvcontainer.exe", "nvdisplay.container.exe", "securityhealthservice.exe",
    "msmpeng.exe", "shellhost.exe", "startmenuexperiencehost.exe",
    "textinputhost.exe", "widgets.exe", "lockapp.exe", "applicationframehost.exe",
    "systemsettings.exe", "smartscreen.exe", "dashost.exe", "wmiprvse.exe",
})


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("IdleTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("DpcTime", ctypes.c_longlong),
        ("InterruptTime", ctypes.c_longlong),
        ("InterruptCount", ctypes.c_uint32),
    ]


def _read_core_times(count):
    # SystemProcessorPerformanceInformation returns one native record per
    # processor. Do not interpret an unfilled tail as a real idle counter.
    ntdll = ctypes.WinDLL("ntdll.dll", winmode=0x800)
    native = ntdll.NtQuerySystemInformation
    native.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                       ctypes.POINTER(ctypes.c_uint32)]
    native.restype = ctypes.c_int32
    arr = (SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION * count)()
    ret_len = ctypes.c_uint32(0)
    status = native(8, arr, ctypes.sizeof(arr), ctypes.byref(ret_len))
    if status != 0 or ret_len.value != ctypes.sizeof(arr):
        raise OSError("per-processor performance record count unavailable")
    return tuple((a.IdleTime, a.KernelTime, a.UserTime) for a in arr)


def _dense_core_key(value, count):
    # This legacy sequential array lacks a group/processor label per record.
    # Only the explicitly verified contiguous group-zero view is safe to map.
    key, active = topology_key(value)
    if type(count) is not int or not 1 <= count <= 64 or active != list(range(count)):
        raise ValueError("per-processor index mapping unavailable")
    return key


def _ft_to_int(ft):
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


@dataclass(frozen=True)
class ApplicationObservation:
    """Local query-only identity evidence, not a file signature or write permission."""
    path: str = field(repr=False)
    user: str = field(repr=False)
    session: int = field(repr=False)


@dataclass(frozen=True)
class InstanceObservation:
    pid: int
    creation: int
    application: ApplicationObservation = field(repr=False)


class _CleanupUnconfirmed(OSError):
    pass


class _WindowsMetrics:
    def __init__(self):
        self.kernel = kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        self.psapi = psapi = ctypes.WinDLL("psapi.dll", winmode=0x800, use_last_error=True)
        def bind(library, name, args, result):
            fn = getattr(library, name)
            fn.argtypes, fn.restype = args, result
            return fn
        dword, handle, boolean = wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL
        self.snapshot = bind(kernel, "CreateToolhelp32Snapshot", [dword, dword], handle)
        self.first = bind(kernel, "Process32FirstW", [handle, ctypes.POINTER(PROCESSENTRY32W)], boolean)
        self.next = bind(kernel, "Process32NextW", [handle, ctypes.POINTER(PROCESSENTRY32W)], boolean)
        self.open = bind(kernel, "OpenProcess", [dword, boolean, dword], handle)
        self.close = bind(kernel, "CloseHandle", [handle], boolean)
        self.wait = bind(kernel, "WaitForSingleObject", [handle, dword], dword)
        self.pid = bind(kernel, "GetProcessId", [handle], dword)
        self.times = bind(kernel, "GetProcessTimes", [handle] + [ctypes.POINTER(FILETIME)] * 4, boolean)
        self.image = bind(kernel, "QueryFullProcessImageNameW",
                          [handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword)], boolean)
        self.memory = bind(psapi, "GetProcessMemoryInfo",
                           [handle, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), dword], boolean)

    def rows(self, identity_reader):
        snap = self.snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (None, 0, ctypes.c_void_p(-1).value):
            raise OSError("process snapshot unavailable")
        rows = []
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        try:
            ok = self.first(snap, ctypes.byref(entry))
            if not ok:
                raise OSError("process snapshot unavailable")
            while ok:
                pid, name = int(entry.th32ProcessID), entry.szExeFile
                if pid > 4 and name:
                    row = {"pid": pid, "name": name, "threads": int(entry.cntThreads),
                           "parent_pid": int(entry.th32ParentProcessID),
                           "system": name.lower() in SYSTEM_PROCESS_NAMES}
                    try:
                        observed = self._read(pid, name, identity_reader)
                    except _CleanupUnconfirmed:
                        raise
                    except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
                        observed = None
                    rows.append((row, observed))
                ok = self.next(snap, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise OSError("incomplete process snapshot")
        finally:
            if not self.close(snap):
                raise _CleanupUnconfirmed("process snapshot cleanup unconfirmed")
        return rows

    def _read(self, pid, name, identity_reader):
        handle = self.open(PROCESS_QUERY_AND_WAIT, False, pid)
        if not handle:
            return None
        try:
            # Borrow the same live handle for metrics and application evidence,
            # not a later PID lookup, and never request PROCESS_SET_* access.
            if self.pid(handle) != pid or self.wait(handle, 0) != 0x102:
                return None
            times = [FILETIME() for _ in range(4)]
            if not self.times(handle, *(ctypes.byref(t) for t in times)):
                return None
            created = _ft_to_int(times[0])
            image = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(image))
            if (not created or not self.image(handle, 0, image, ctypes.byref(size))
                    or not 0 < size.value < len(image) or image[size.value] != "\0"
                    or ntpath.basename(image.value).lower() != name.lower()):
                return None
            total = _ft_to_int(times[2]) + _ft_to_int(times[3])
            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(pmc)
            memory = (round(pmc.WorkingSetSize / (1024 * 1024), 1)
                      if self.memory(handle, ctypes.byref(pmc), pmc.cb) else None)
            application = identity_reader.target(handle, pid, name) if identity_reader else None
            if application is not None and ntpath.normcase(image.value) != application.path:
                application = None
            if self.wait(handle, 0) != 0x102 or self.pid(handle) != pid:
                return None
            return created, total, memory, application
        finally:
            if not self.close(handle):
                raise _CleanupUnconfirmed("process handle cleanup unconfirmed")


class ProcessMetricsSampler:
    """Serialize sampling; short-lived observations are separate from display keys."""

    def __init__(self, *, native=_WindowsMetrics, identity_factory=None, clock=time.monotonic):
        self._native = native
        self._identity_factory = identity_factory
        self._clock = clock
        self._lock = Lock()
        self._secret = os.urandom(32)
        self._cleanup_unconfirmed = False
        self._observations = {}  # opaque token -> (deadline, snapshot, exact observation)
        self._prev_times = {}
        self._prev_ts = None
        self._prev_core_times = None
        self._prev_core_topology = None
        self._prev_core_ts = None
        self._core_lock = Lock()
        self._cpu_count = max(1, os.cpu_count() or 1)

    def _reset_core_sample(self):
        self._prev_core_times = None
        self._prev_core_topology = None
        self._prev_core_ts = None

    def _sample_per_core(self):
        with self._core_lock:
            try:
                key = _dense_core_key(cpu_topology.get_cpu_topology(), self._cpu_count)
                started = self._clock()
                current = _read_core_times(self._cpu_count)
                fresh = _dense_core_key(cpu_topology.get_cpu_topology(), self._cpu_count)
                now = self._clock()
                if (fresh != key or not 0 <= now - started <= _CORE_MAX_AGE
                        or type(current) is not tuple or len(current) != self._cpu_count
                        or any(type(row) is not tuple or len(row) != 3
                               or any(type(value) is not int or value < 0 for value in row)
                               or row[0] > row[1] for row in current)):
                    raise ValueError("per-processor sample unavailable")
                prev, previous_key, previous_ts = (self._prev_core_times, self._prev_core_topology,
                                                   self._prev_core_ts)
                self._prev_core_times, self._prev_core_topology, self._prev_core_ts = current, key, now
                if (prev is None or previous_key != key or previous_ts is None
                        or not 0 < now - previous_ts <= _CORE_MAX_AGE):
                    return [None] * self._cpu_count
                results = []
                for (i1, k1, u1), (i2, k2, u2) in zip(prev, current):
                    di, dk, du = i2 - i1, k2 - k1, u2 - u1
                    total = dk + du
                    # Kernel includes idle. A reset, backward or internally
                    # inconsistent delta is unknown, not a clamped percentage.
                    if min(di, dk, du) < 0 or di > dk or total <= 0:
                        results.append(None)
                    else:
                        results.append(round((1.0 - di / total) * 100.0, 1))
                return results
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError, ctypes.ArgumentError):
                self._reset_core_sample()
                return []

    def _unavailable(self):
        with self._core_lock:
            self._reset_core_sample()
        self._prev_times.clear()
        self._prev_ts = None
        self._observations.clear()
        return {"status": "unavailable", "snapshot_version": None,
                "processes": [], "cpu_count": self._cpu_count}

    def _application_key(self, app):
        payload = json.dumps((app.path, app.user, app.session), ensure_ascii=True).encode()
        return hmac.new(self._secret, payload, sha256).hexdigest()

    def _observed_instance(self, operation_token, snapshot_version):
        """Internal lookup only: a future writer MUST independently revalidate this evidence."""
        if type(operation_token) is not str or type(snapshot_version) is not str:
            return None
        with self._lock:
            record = self._observations.get(operation_token)
            if record and record[0] > self._clock() and record[1] == snapshot_version:
                return record[2]
            return None

    def sample(self):
        with self._lock:
            return self._sample()

    def _sample(self):
        if self._cleanup_unconfirmed or (os.name != "nt" and self._native is _WindowsMetrics):
            return self._unavailable()
        now = self._clock()
        elapsed = now - self._prev_ts if self._prev_ts is not None else 0.0
        try:
            reader = self._identity_factory() if self._identity_factory else None
        except (OSError, AttributeError, RuntimeError, ValueError, ctypes.ArgumentError):
            reader = None
        try:
            samples = self._native().rows(reader)
        except _CleanupUnconfirmed:
            self._cleanup_unconfirmed = True
            return self._unavailable()
        except (OSError, AttributeError, RuntimeError, ValueError, ctypes.ArgumentError):
            return self._unavailable()
        try:
            scope_valid = reader is not None and reader.valid()
        except (OSError, AttributeError, RuntimeError, ValueError, ctypes.ArgumentError):
            scope_valid = False

        new_times, rows, exact = {}, [], {}
        version = uuid4().hex
        for row, observed in samples:
            row.update(cpu=None, memory_mb=None, creation_time=None, instance_key=None,
                       identity_status="unverified", application_key=None,
                       operation_token=None, snapshot_version=version)
            if observed is not None:
                created, total, memory, app = observed
                key = (row["pid"], created)
                row.update(creation_time=str(created), instance_key=f"{key[0]}:{key[1]}",
                           memory_mb=memory)
                new_times[key] = total
                previous = self._prev_times.get(key)
                if previous is not None and elapsed > 0.05 and total >= previous:
                    delta = (total - previous) / 1e7
                    row["cpu"] = round(min(100.0, delta * 100 / (elapsed * self._cpu_count)), 1)
                if scope_valid and app is not None and not row["system"]:
                    instance = InstanceObservation(row["pid"], created, app)
                    exact[instance] = row
                    row.update(identity_status="verified", application_key=self._application_key(app))
            rows.append(row)

        # Old observations survive a normal utilization refresh, but not an
        # expired deadline, failed proof, disappeared process or PID reuse.
        issued_at = self._clock()
        self._observations = {key: record for key, record in self._observations.items()
                              if record[0] > issued_at and record[2] in exact}
        for instance, row in list(exact.items())[:_MAX_PER_SCAN]:
            if len(self._observations) >= _OBSERVATION_LIMIT:
                break
            key = uuid4().hex
            row["operation_token"] = key
            self._observations[key] = (issued_at + _OBSERVATION_TTL, version, instance)

        self._prev_times, self._prev_ts = new_times, now
        rows.sort(key=lambda r: (r["cpu"] is None, -(r["cpu"] or 0), r["memory_mb"] is None,
                                 -(r["memory_mb"] or 0), r["name"].lower(), r["pid"]))
        return {"status": "available", "snapshot_version": version, "processes": rows,
                "cpu_count": self._cpu_count, "per_core": self._sample_per_core()}


def groups_config_path():
    return Path(data_directory()) / "process_groups.json"


def load_process_groups(path=None):
    target = Path(path) if path is not None else groups_config_path()
    try:
        if target.is_file() and target.stat().st_size <= 256 * 1024:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("groups"), list):
                return data
    except (OSError, ValueError):
        pass
    return None


def save_process_groups(config, path=None):
    if not isinstance(config, dict) or not isinstance(config.get("groups"), list):
        raise ValueError("分组配置格式无效。")
    target = Path(path) if path is not None else groups_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(config, ensure_ascii=False, indent=2)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return {"saved": True}
