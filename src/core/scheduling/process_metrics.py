"""Read live process metrics and store process-group drafts without applying them."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import time

from core.common.paths import data_directory
from core.scheduling.processes import PROCESSENTRY32W, TH32CS_SNAPPROCESS

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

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
