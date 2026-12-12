"""On-demand Windows user-mode hardware readings, all optional except CPU/power."""

import ctypes as ct
import os
import re
import threading
import time
from collections import defaultdict

UINT = ct.c_uint32
HANDLE = ct.c_void_p
ref = ct.byref


class Processor(ct.Structure):
    _fields_ = [(name, UINT) for name in ("number", "maximum", "current", "limit", "max_idle", "idle")]


class PowerStatus(ct.Structure):
    _fields_ = [("ac", ct.c_byte), ("flags", ct.c_ubyte), ("percent", ct.c_ubyte),
                ("saver", ct.c_ubyte), ("seconds", UINT), ("full", UINT)]


class Battery(ct.Structure):
    _fields_ = [("online", ct.c_byte), ("present", ct.c_byte), ("charging", ct.c_byte),
                ("discharging", ct.c_byte), ("reserved", UINT), ("capacity", UINT),
                ("remaining", UINT), ("rate", ct.c_int32), ("time", UINT),
                ("alert1", UINT), ("alert2", UINT)]


class CounterValue(ct.Structure):
    _fields_ = [("name", ct.c_wchar_p), ("status", UINT), ("value", ct.c_double)]


class Counters:
    """PDH English counter names work independently of Windows display language."""

    def __init__(self):
        self.dll = ct.WinDLL("pdh.dll", winmode=0x800)
        self.query = HANDLE()
        self.handles = {}
        if self.dll.PdhOpenQueryW(None, 0, ref(self.query)):
            return
        for key, path in {
            "gpu": r"\GPU Engine(*)\Utilization Percentage",
            "thermal": r"\Thermal Zone Information(*)\Temperature",
            "performance": r"\Processor Information(*)\% Processor Performance",
        }.items():
            counter = HANDLE()
            if not self.dll.PdhAddEnglishCounterW(self.query, path, 0, ref(counter)):
                self.handles[key] = counter

    def collect(self):
        return self.query.value and self.dll.PdhCollectQueryData(self.query) == 0

    def read(self, key):
        if key not in self.handles:
            return {}
        size, count = UINT(), UINT()
        read = self.dll.PdhGetFormattedCounterArrayW
        args = (self.handles[key], 0x8200, ref(size), ref(count))  # DOUBLE | NOCAP100
        read(*args, None)
        if not 0 < size.value <= 16 * 1024 * 1024:
            return {}
        buffer = ct.create_string_buffer(size.value)
        if read(*args, buffer):
            return {}
        items = ct.cast(buffer, ct.POINTER(CounterValue))
        return {item.name: item.value for item in items[:count.value] if item.status in (0, 1)}

    def close(self):
        if self.query.value:
            self.dll.PdhCloseQuery(self.query)
            self.query = HANDLE()


class Nvidia:
    def __init__(self):
        self.devices = []
        self.dll = ct.CDLL("nvml.dll", winmode=0x800)  # system driver only
        if self.dll.nvmlInit_v2():
            self.dll = None
            return
        count = UINT()
        try:
            if not self.dll.nvmlDeviceGetCount_v2(ref(count)):
                for index in range(count.value):
                    handle = HANDLE()
                    if not self.dll.nvmlDeviceGetHandleByIndex_v2(index, ref(handle)):
                        self.devices.append(handle)
        except AttributeError:
            self.close()

    def read(self):
        readings = []
        for device in self.devices:
            data = {}
            for key, name, args in (
                ("temperature", "Temperature", (0,)), ("clock", "ClockInfo", (0,)),
                ("watts", "PowerUsage", ()), ("usage", "UtilizationRates", ()),
            ):
                fn = getattr(self.dll, "nvmlDeviceGet" + name, None)
                values = (UINT * 2)()
                if fn and not fn(device, *args, values):
                    data[key] = values[0] / 1000 if key == "watts" else values[0]
            if data:
                readings.append(data)
        return readings

    def close(self):
        if self.dll:
            self.dll.nvmlShutdown()
            self.dll = None


def engine_loads(values):
    # Sum processes sharing an engine. Report the busiest engine of each adapter.
    engines = defaultdict(float)
    for name, usage in values.items():
        match = re.search(r"luid_(.+?_phys_\d+)_eng_(\d+)", name)
        if match and usage >= 0:
            engines[match.groups()] += usage
    adapters = defaultdict(float)
    for (adapter, _), usage in engines.items():
        adapters[adapter] = min(100, max(adapters[adapter], usage))
    return [{"usage": usage} for _, usage in sorted(adapters.items())]


class Monitor:
    def __init__(self):
        self.lock = threading.Lock()
        self.previous = None
        self.zones = {}
        self.counters = self.nvidia = None
        self.kernel = ct.WinDLL("kernel32.dll", winmode=0x800)
        self.power_info = ct.WinDLL("powrprof.dll", winmode=0x800).CallNtPowerInformation
        self.processors = (Processor * (os.cpu_count() or 1))()
        self.active = False

    def _start(self):
        for attr, provider in (("counters", Counters), ("nvidia", Nvidia)):
            try:
                setattr(self, attr, provider())
            except (OSError, AttributeError):
                setattr(self, attr, None)
        self.active = True

    def _cpu(self, data, performance):
        idle, kernel, user = ct.c_ulonglong(), ct.c_ulonglong(), ct.c_ulonglong()
        if self.kernel.GetSystemTimes(ref(idle), ref(kernel), ref(user)):
            total = kernel.value + user.value
            if self.previous and total > self.previous[0]:
                ratio = (idle.value - self.previous[1]) / (total - self.previous[0])
                data["cpu"] = max(0, min(100, 100 * (1 - ratio)))
            self.previous = (total, idle.value)
        if self.power_info(11, None, 0, self.processors, ct.sizeof(self.processors)):
            return
        frequencies = []
        for cpu in self.processors:
            perf = performance.get(f"0,{cpu.number}")
            mhz = cpu.current
            if perf and 0 < perf < 500 and cpu.maximum:
                mhz = cpu.maximum * perf / 100
            if mhz:
                frequencies.append(mhz)
        if frequencies:
            data["mean"] = sum(frequencies) / len(frequencies) / 1000
            data["peak"] = max(frequencies) / 1000
        base = max(cpu.maximum for cpu in self.processors)
        if base:
            data["base"] = base / 1000

    def _power(self, data):
        status = PowerStatus()
        if not self.kernel.GetSystemPowerStatus(ref(status)):
            return
        if status.ac in (0, 1):
            data["power"] = "接通电源" if status.ac else "使用电池"
        if status.flags == 255 or status.flags & 128:
            return
        if status.percent <= 100:
            data["battery"] = status.percent
        battery = Battery()
        if self.power_info(5, None, 0, ref(battery), ct.sizeof(battery)) == 0:
            if battery.present and 0 < abs(battery.rate) < 1000000 and battery.rate != -1:
                if battery.charging or battery.discharging:
                    data["rate"] = abs(battery.rate) / (1000 if battery.charging else -1000)

    def _temperature(self, data, values):
        now = time.monotonic()
        for name, kelvin in values.items():
            if not 273 < kelvin < 403:
                continue
            old, changed = self.zones.get(name, (kelvin, None))
            if old != kelvin:
                changed = now
            self.zones[name] = (kelvin, changed)
            if changed is not None and now - changed < 60:
                data["thermal"] = kelvin - 273.15
                return
        data["thermalNote"] = "热区读数尚无变化" if self.zones else "系统未提供有效热区读数"

    def sample(self):
        with self.lock:
            if not self.active:
                self._start()
            data = {}
            collected = self.counters and self.counters.collect()
            self._cpu(data, self.counters.read("performance") if collected else {})
            self._power(data)
            self._temperature(data, self.counters.read("thermal") if collected else {})
            data["gpu"] = self.nvidia.read() if self.nvidia else []
            if collected and not data["gpu"]:
                data["gpu"] = engine_loads(self.counters.read("gpu"))
            return data

    def close(self):
        with self.lock:
            for provider in (self.counters, self.nvidia):
                if provider:
                    provider.close()
            self.counters = self.nvidia = self.previous = None
            self.zones.clear()
            self.active = False
