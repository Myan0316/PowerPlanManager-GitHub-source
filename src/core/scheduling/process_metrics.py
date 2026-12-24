"""Live process metrics (CPU%, memory, thread count) and group policy application."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import time

from core.common.paths import data_directory
from core.scheduling.processes import PROCESSENTRY32W, TH32CS_SNAPPROCESS

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_INFORMATION = 0x0200
PROCESS_SET_LIMITED_INFORMATION = 0x2000

PRIORITY_CLASSES = {
    "idle": 0x00000040,
    "low": 0x00000040,
    "below": 0x00004000,
    "below_normal": 0x00004000,
    "normal": 0x00000020,
    "above": 0x00008000,
    "above_normal": 0x00008000,
    "high": 0x00000080,
}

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
        ("InterruptCount", wintypes.ULONG),
    ]


def _ft_to_int(ft):
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


class ProcessMetricsSampler:
    """Samples running Windows processes with CPU%, working set MB, thread counts, and per-core CPU%."""

    def __init__(self):
        self._prev_times = {}
        self._prev_ts = None
        self._prev_core_times = None
        self._cpu_count = max(1, os.cpu_count() or 1)

    def _sample_per_core(self):
        try:
            ntdll = ctypes.WinDLL("ntdll.dll", winmode=0x800)
            arr = (SYSTEM_PROCESSOR_PERFORMANCE_INFORMATION * self._cpu_count)()
            ret_len = wintypes.ULONG(0)
            status = ntdll.NtQuerySystemInformation(8, arr, ctypes.sizeof(arr), ctypes.byref(ret_len))
            if status != 0:
                return []
            current = [(a.IdleTime, a.KernelTime, a.UserTime) for a in arr]
            prev = self._prev_core_times
            self._prev_core_times = current
            if prev is None or len(prev) != len(current):
                return [0.0] * len(current)
            utils = []
            for (i1, k1, u1), (i2, k2, u2) in zip(prev, current):
                di = i2 - i1
                dt = (k2 - k1) + (u2 - u1)
                if dt > 0:
                    utils.append(round(max(0.0, min(100.0, (1.0 - di / dt) * 100.0)), 1))
                else:
                    utils.append(0.0)
            return utils
        except Exception:
            return []

    def sample(self):
        if os.name != "nt":
            return {"status": "unavailable", "processes": [], "cpu_count": self._cpu_count}

        kernel32 = ctypes.WinDLL("kernel32.dll", winmode=0x800)
        psapi = ctypes.WinDLL("psapi.dll", winmode=0x800)

        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        now = time.monotonic()
        elapsed = (now - self._prev_ts) if self._prev_ts is not None else 0.0
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (None, 0, ctypes.c_void_p(-1).value):
            return {"status": "unavailable", "processes": [], "cpu_count": self._cpu_count}

        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        new_times = {}
        rows = []
        try:
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                name = entry.szExeFile
                if pid > 4 and name:
                    threads = int(entry.cntThreads)
                    mem_mb = 0.0
                    cpu_pct = 0.0
                    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if handle:
                        try:
                            ct_ft, ex_ft, kt_ft, ut_ft = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                            if kernel32.GetProcessTimes(
                                handle, ctypes.byref(ct_ft), ctypes.byref(ex_ft),
                                ctypes.byref(kt_ft), ctypes.byref(ut_ft),
                            ):
                                total_100ns = _ft_to_int(kt_ft) + _ft_to_int(ut_ft)
                                new_times[pid] = total_100ns
                                if elapsed > 0.05 and pid in self._prev_times:
                                    delta_sec = max(0, total_100ns - self._prev_times[pid]) / 1e7
                                    cpu_pct = min(100.0, (delta_sec / (elapsed * self._cpu_count)) * 100.0)
                            pmc = PROCESS_MEMORY_COUNTERS()
                            pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                                mem_mb = round(pmc.WorkingSetSize / (1024 * 1024), 1)
                        finally:
                            kernel32.CloseHandle(handle)
                    rows.append({
                        "pid": pid,
                        "name": name,
                        "threads": threads,
                        "cpu": round(cpu_pct, 1),
                        "memory_mb": mem_mb,
                        "system": name.lower() in SYSTEM_PROCESS_NAMES,
                    })
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)

        self._prev_times = new_times
        self._prev_ts = now
        rows.sort(key=lambda r: (-r["cpu"], -r["memory_mb"], r["name"].lower()))
        return {
            "status": "available",
            "processes": rows,
            "cpu_count": self._cpu_count,
            "per_core": self._sample_per_core(),
        }


def apply_process_rules(targets):
    """Apply affinity / default CPU sets / priority to matching running processes.

    targets: list of {"name": "foo.exe", "processors": [0, 1, ...], "mode": "cpuset"|"affinity", "priority": "normal"}
    Returns {"applied": int, "skipped": int, "matched": int}.
    """
    if os.name != "nt" or not isinstance(targets, list):
        return {"applied": 0, "skipped": 0, "matched": 0}

    by_name = {}
    for t in targets:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "").strip().lower()
        procs = [int(p) for p in (t.get("processors") or []) if isinstance(p, int) and 0 <= p < 64]
        if not name or not procs:
            continue
        by_name[name] = {
            "processors": sorted(set(procs)),
            "mode": "affinity" if t.get("mode") == "affinity" else "cpuset",
            "priority": str(t.get("priority") or "normal").lower(),
        }
    if not by_name:
        return {"applied": 0, "skipped": 0, "matched": 0}

    kernel32 = ctypes.WinDLL("kernel32.dll", winmode=0x800)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel32.SetProcessAffinityMask.restype = wintypes.BOOL
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL

    set_cpu_sets = getattr(kernel32, "SetProcessDefaultCpuSets", None)
    if set_cpu_sets is not None:
        set_cpu_sets.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]
        set_cpu_sets.restype = wintypes.BOOL

    # Map logical processor number -> CPU Set ID (0x100 + proc_num on single-group Windows, or query via GetSystemCpuSetInformation)
    cpu_set_ids = _query_cpu_set_id_map(kernel32)

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (None, 0, ctypes.c_void_p(-1).value):
        return {"applied": 0, "skipped": 0, "matched": 0}

    matched = applied = skipped = 0
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            rule = by_name.get(entry.szExeFile.lower())
            if pid > 4 and rule:
                matched += 1
                access = PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
                handle = kernel32.OpenProcess(access, False, pid)
                if not handle:
                    handle = kernel32.OpenProcess(PROCESS_SET_LIMITED_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if not handle:
                    skipped += 1
                else:
                    try:
                        wrote = False
                        if rule["mode"] == "cpuset" and set_cpu_sets is not None and cpu_set_ids:
                            ids = [cpu_set_ids[p] for p in rule["processors"] if p in cpu_set_ids]
                            if ids:
                                arr = (wintypes.ULONG * len(ids))(*ids)
                                wrote = bool(set_cpu_sets(handle, arr, len(ids)))
                        if not wrote:
                            mask = 0
                            for p in rule["processors"]:
                                mask |= 1 << p
                            wrote = bool(kernel32.SetProcessAffinityMask(handle, mask))
                        prio_val = PRIORITY_CLASSES.get(rule["priority"])
                        if prio_val is not None:
                            kernel32.SetPriorityClass(handle, prio_val)
                        if wrote:
                            applied += 1
                        else:
                            skipped += 1
                    finally:
                        kernel32.CloseHandle(handle)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)

    return {"applied": applied, "skipped": skipped, "matched": matched}


def _query_cpu_set_id_map(kernel32):
    """Map group-0 logical processor index -> Windows CPU Set ID."""
    fn = getattr(kernel32, "GetSystemCpuSetInformation", None)
    if fn is None:
        return {}
    fn.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG]
    fn.restype = wintypes.BOOL
    needed = wintypes.ULONG(0)
    fn(None, 0, ctypes.byref(needed), None, 0)
    if not 32 <= needed.value <= 2 * 1024 * 1024:
        return {}
    buf = (ctypes.c_ubyte * needed.value)()
    if not fn(buf, needed.value, ctypes.byref(needed), None, 0):
        return {}
    raw = bytes(buf[:needed.value])
    mapping = {}
    offset = 0
    import struct
    while offset + 20 <= len(raw):
        size, kind = struct.unpack_from("<II", raw, offset)
        if not 20 <= size <= len(raw) - offset:
            break
        if kind == 0:  # CpuSetInformation
            cs_id, group, lp_idx = struct.unpack_from("<IHB", raw, offset + 8)
            if group == 0:
                mapping[lp_idx] = cs_id
        offset += size
    return mapping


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
