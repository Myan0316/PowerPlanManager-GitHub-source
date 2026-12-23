"""On-demand Windows user-mode hardware readings, all optional except CPU/power."""

import ctypes as ct
import math
import os
import re
import threading
import time
from collections import Counter, defaultdict

from core.gpu_observations import NVML, PDH_GPU_ENGINE, nvml_memory_values, source_values
from core.system_power import PowerStatus, classify

UINT = ct.c_uint32
HANDLE = ct.c_void_p
ref = ct.byref


class Processor(ct.Structure):
    _fields_ = [(name, UINT) for name in ("number", "maximum", "current", "limit", "max_idle", "idle")]


def battery_present():
    """A single capability check during a battery preset preview, never a poll."""
    status = PowerStatus()
    if not ct.windll.kernel32.GetSystemPowerStatus(ref(status)) or status.flags == 255:
        return None
    return not bool(status.flags & 128)


class Battery(ct.Structure):
    _fields_ = [("online", ct.c_byte), ("present", ct.c_byte), ("charging", ct.c_byte),
                ("discharging", ct.c_byte), ("reserved", UINT), ("capacity", UINT),
                ("remaining", UINT), ("rate", ct.c_int32), ("time", UINT),
                ("alert1", UINT), ("alert2", UINT)]


class CounterValue(ct.Structure):
    _fields_ = [("name", ct.c_wchar_p), ("status", UINT), ("value", ct.c_double)]


class Luid(ct.Structure):
    _fields_ = [("low", UINT), ("high", ct.c_int32)]


class OpenAdapter(ct.Structure):
    _fields_ = [("luid", Luid), ("handle", UINT)]


class QueryAdapter(ct.Structure):
    _fields_ = [("handle", UINT), ("kind", ct.c_int32),
                ("data", ct.c_void_p), ("size", UINT)]


class AdapterAddress(ct.Structure):
    _fields_ = [(name, UINT) for name in ("bus", "device", "function")]


class PciInfo(ct.Structure):
    # nvmlPciInfo_t for nvmlDeviceGetPciInfo_v3 (NVIDIA's nvml.h).
    _fields_ = [("legacy", ct.c_char * 16), ("domain", UINT), ("bus", UINT),
                ("device", UINT), ("device_id", UINT), ("subsystem_id", UINT),
                ("bus_id", ct.c_char * 32)]


class AdapterAddresses:
    """Resolve PDH LUIDs to PCI addresses using the Windows user-mode API."""

    # ABI and query values: Microsoft's d3dkmthk.h (Win32 metadata SDK headers).
    # https://learn.microsoft.com/windows-hardware/drivers/ddi/d3dkmthk/nf-d3dkmthk-d3dkmtqueryadapterinfo

    def __init__(self):
        self.cache = {}
        self.dll = ct.WinDLL("gdi32.dll", winmode=0x800)
        for name, structure in (("OpenAdapterFromLuid", OpenAdapter),
                                ("QueryAdapterInfo", QueryAdapter), ("CloseAdapter", UINT)):
            function = getattr(self.dll, "D3DKMT" + name)
            function.argtypes = [ct.POINTER(structure)]
            function.restype = ct.c_int32  # NTSTATUS; D3DKMT_HANDLE is always 32 bit.

    def _query(self, handle, kind, value):
        query = QueryAdapter(handle, kind, ct.addressof(value), ct.sizeof(value))
        return self.dll.D3DKMTQueryAdapterInfo(ref(query)) == 0

    def get(self, adapter):
        if adapter not in self.cache:
            self.cache[adapter] = self._address(adapter)
        return self.cache[adapter]

    def _address(self, adapter):
        # PDH uses HighPart_LowPart, not the in-memory LowPart/HighPart order.
        match = re.fullmatch(r"0x([0-9a-fA-F]{1,8})_0x([0-9a-fA-F]{1,8})_phys_0", adapter)
        if not match or not self.dll:
            return None
        high, low = (int(part, 16) for part in match.groups())
        opened = OpenAdapter(Luid(low, ct.c_int32(high).value), 0)
        if self.dll.D3DKMTOpenAdapterFromLuid(ref(opened)) != 0:
            return None
        try:
            # Never identify a linked/multi-physical adapter by its first GPU.
            count, address = UINT(), AdapterAddress()
            if (self._query(opened.handle, 30, count) and count.value == 1 and
                    self._query(opened.handle, 6, address) and
                    address.bus <= 255 and address.device <= 31 and address.function <= 7):
                return (0, address.bus, address.device, address.function)
        finally:
            self.dll.D3DKMTCloseAdapter(ref(UINT(opened.handle)))
        return None

    def close(self):
        self.cache.clear()
        self.dll = None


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
        return {item.name: item.value for item in items[:count.value]
                if item.name and item.status in (0, 1) and math.isfinite(item.value)}

    def close(self):
        if self.query.value:
            self.dll.PdhCloseQuery(self.query)
            self.query = HANDLE()


class _NvmlMemoryV1(ct.Structure):
    # NVIDIA nvmlMemory_t v1, not the versioned v2 layout or BAR1.
    _fields_ = [(name, ct.c_ulonglong) for name in ("total", "free", "used")]


class Nvidia:
    # https://github.com/NVIDIA/gpu-monitoring-tools/blob/master/bindings/go/nvml/nvml.h
    NO_PERMISSION = 4
    NOT_SUPPORTED = 3

    def _success(self, status):
        if status == self.NO_PERMISSION:
            self.denied = True
        return status == 0

    def __init__(self):
        self.denied = False
        self.devices = []
        self._memory_info = None
        self.dll = ct.CDLL("nvml.dll", winmode=0x800)  # system driver only
        if not self._success(self.dll.nvmlInit_v2()):
            self.dll = None
            return
        try:
            read_memory = getattr(self.dll, "nvmlDeviceGetMemoryInfo", None)
            if read_memory is not None:
                read_memory.argtypes = [HANDLE, ct.POINTER(_NvmlMemoryV1)]
                read_memory.restype = ct.c_int
                self._memory_info = read_memory
        except (AttributeError, OSError):
            pass  # Older/missing export: keep the existing metrics usable.
        count = UINT()
        try:
            if self._success(self.dll.nvmlDeviceGetCount_v2(ref(count))):
                for index in range(count.value):
                    handle = HANDLE()
                    if self._success(self.dll.nvmlDeviceGetHandleByIndex_v2(index, ref(handle))) and handle:
                        self.devices.append((handle, self._identity(handle)))
        except (OSError, AttributeError):
            self.close()

    def _identity(self, device):
        identity = {}
        name = ct.create_string_buffer(96)
        get_name = getattr(self.dll, "nvmlDeviceGetName", None)
        try:
            if get_name and not get_name(device, name, len(name)) and name.value:
                identity["name"] = name.value.decode("utf-8", errors="replace")
        except OSError:
            pass
        pci = PciInfo()
        get_pci = getattr(self.dll, "nvmlDeviceGetPciInfo_v3", None)
        try:
            available = get_pci and get_pci(device, ref(pci)) == 0
        except OSError:
            available = False
        if available:
            match = re.fullmatch(rb"([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9a-fA-F]+)\.([0-7])",
                                 pci.bus_id)
            if match:
                domain, bus, slot, function = (int(part, 16) for part in match.groups())
                if (domain == pci.domain and bus == pci.bus <= 255 and slot == pci.device <= 31):
                    complete = (domain, bus, slot, function)
                    # The full key is private to the NVML enumeration. KMT
                    # reports no domain, so nonzero domains must never join PDH.
                    identity["_nvml_pci"] = complete
                    if domain == 0:
                        identity["_pci"] = complete
        return identity

    def _read_memory(self, device):
        def unavailable(reason):
            return {"status": "unavailable", "reason": reason}

        if self._memory_info is None:
            return unavailable("unsupported")
        if not self.dll or not device:
            return unavailable("read_failed")
        # Distinguish an unwritten field from a real zero. Use the exact same
        # device handle as the other readings, once per existing monitor sample.
        sentinel = 2**64 - 1
        info = _NvmlMemoryV1(sentinel, sentinel, sentinel)
        try:
            result = self._memory_info(device, ref(info))
        except OSError:
            return unavailable("read_failed")
        if result != 0:
            return unavailable({self.NO_PERMISSION: "permission_denied",
                                self.NOT_SUPPORTED: "unsupported"}.get(result, "read_failed"))
        return nvml_memory_values({"status": "available", "total_bytes": info.total,
                                   "free_bytes": info.free, "used_bytes": info.used}) or unavailable("invalid_memory_info")

    def read(self):
        readings = []
        handles = Counter(device.value for device, _ in self.devices if device)
        # Prove identity against every enumerated handle, not just the ones
        # which successfully return another metric. A denied or unreadable
        # member of a known duplicate cannot make the other member unique.
        addresses = Counter(identity["_nvml_pci"] for _, identity in self.devices
                            if identity.get("_nvml_pci") is not None)
        for device, identity in self.devices:
            ambiguous = ((bool(device) and handles[device.value] > 1)
                         or addresses[identity.get("_nvml_pci")] > 1)
            data = {}
            for key, name, args in (
                ("temperature", "Temperature", (0,)), ("clock", "ClockInfo", (0,)),
                ("watts", "PowerUsage", ()), ("usage", "UtilizationRates", ()),
            ):
                fn = getattr(self.dll, "nvmlDeviceGet" + name, None)
                values = (UINT * 2)()
                try:
                    if fn and self._success(fn(device, *args, values)):
                        data[key] = values[0] / 1000 if key == "watts" else values[0]
                except OSError:
                    continue
            memory = ({"status": "unavailable", "reason": "ambiguous_device"}
                      if ambiguous else self._read_memory(device))
            # A non-null enumerated handle is a device observation even if
            # every metric is unavailable. Preserve the memory reason for
            # this slot without inventing values or a slot for a null handle.
            row = dict(identity, **data, vram=memory)
            if ambiguous:
                row["_nvml_duplicate"] = True
            readings.append(row)
        return readings

    def close(self):
        if self.dll:
            self.dll.nvmlShutdown()
            self.dll = None
        self._memory_info = None
        self.devices.clear()


def engine_loads(values, identified=False):
    # Sum processes sharing an engine. Report the busiest engine of each adapter.
    engines = defaultdict(float)
    for name, usage in values.items():
        match = re.search(r"luid_(.+?_phys_\d+)_eng_(\d+)", name)
        # PDH's NOCAP100 preserves outliers. A single process/engine
        # occupancy cannot take more than the whole interval. Drop impossible
        # instances before summing; the combined result is capped separately.
        if match and type(usage) in (int, float) and 0 <= usage <= 100:
            engines[match.groups()] += usage
    adapters = defaultdict(float)
    for (adapter, _), usage in engines.items():
        adapters[adapter] = min(100, max(adapters[adapter], usage))
    return [dict(usage=usage, **({"_adapter": adapter} if identified else {}))
            for adapter, usage in sorted(adapters.items())]


def merge_gpus(nvidia, windows, addresses=None):
    """Join only unique PCI identities and preserve provenance per field."""
    def mark_duplicate(gpu, note):
        gpu["possibleDuplicate"] = True
        gpu.setdefault("note", note)

    def with_sources(readings, source, identity_fields):
        result = []
        for gpu in readings:
            values = source_values(gpu, source)
            memory = nvml_memory_values(gpu.get("vram")) if source == NVML else None
            if memory is not None:
                values["vram"] = memory
            if values:
                identity = {key: gpu[key] for key in identity_fields if key in gpu}
                result.append({**identity, **values, "sources": dict.fromkeys(values, source)})
        return result

    native = with_sources(nvidia, NVML, ("_pci", "_nvml_duplicate", "name"))
    for gpu in native:
        if gpu.get("_nvml_duplicate") is True:
            mark_duplicate(gpu, "NVIDIA 设备身份重复，无法核对显存")
    counters = with_sources(windows, PDH_GPU_ENGINE, ("_adapter",))
    # A newly retained failure-only slot is not a reason to open a KMT
    # adapter for PCI association. Leave it separate from the PDH readings
    # unless the existing valid/duplicate NVML observations already allow it.
    if addresses and any(
        gpu.get("_nvml_duplicate") is True or gpu.get("vram", {}).get("status") == "available"
        or any(field != "vram" for field in gpu["sources"]) for gpu in native
    ):
        for gpu in counters:
            try:
                gpu["_pci"] = addresses.get(gpu["_adapter"])
            except (OSError, AttributeError):
                gpu["_pci"] = None
    groups = []
    for readings in (native, counters):
        grouped = defaultdict(list)
        for index, gpu in enumerate(readings):
            if gpu.get("_pci") is not None:
                grouped[gpu["_pci"]].append(index)
        for indices in grouped.values():
            if len(indices) > 1:
                for index in indices:
                    mark_duplicate(readings[index], "同一数据源报告多个相同 PCI 身份的读数，可能重复")
        groups.append(grouped)
    paired = {}
    for pci in groups[0].keys() & groups[1].keys():
        left, right = groups[0][pci], groups[1][pci]
        if len(left) == len(right) == 1 and native[left[0]].get("_nvml_duplicate") is not True:
            paired[left[0]] = right[0]
    unused = [index for index in range(len(counters)) if index not in paired.values()]

    def overlaps(gpu, others):
        return any(gpu.get("_pci") is None or other.get("_pci") is None or
                   gpu["_pci"] == other["_pci"] for other in others)

    results = []
    for index, gpu in enumerate(native):
        gpu.setdefault("name", "NVIDIA GPU " + str(index))
        if (gpu.get("_nvml_duplicate") is True or len(groups[0].get(gpu.get("_pci"), ())) > 1) and "vram" in gpu:
            # Do not assign distinct memory balances to repeated identities
            # from one provider. Unpaired PDH never supplies memory.
            gpu["vram"] = nvml_memory_values({"status": "unavailable", "reason": "ambiguous_device"})
        match = paired.get(index)
        if match is not None:
            if gpu.get("usage") is None:
                gpu["usage"] = counters[match]["usage"]
                gpu["sources"]["usage"] = PDH_GPU_ENGINE
        if (overlaps(gpu, [other for i, other in enumerate(counters) if i != match])
                or match is not None and overlaps(counters[match], native[:index] + native[index + 1:])):
            if match is None:
                gpu["name"] += " · NVIDIA 读数"
                mark_duplicate(gpu, "身份未关联，可能与 Windows 读数重复")
            else:
                mark_duplicate(gpu, "存在未关联的 GPU 读数，可能重复")
        results.append(gpu)
    for index in unused:
        gpu = counters[index]
        gpu["name"] = "GPU " + str(index) + " · Windows 读数"
        if overlaps(gpu, native):
            mark_duplicate(gpu, "身份未关联，可能与 NVIDIA 读数重复")
        results.append(gpu)
    return [{key: value for key, value in gpu.items() if not key.startswith("_")}
            for gpu in results]


class Monitor:
    def __init__(self, *, desktop_cpu_history=False):
        self.lock = threading.Lock()
        self.previous = None
        self.zones = {}
        self.counters = self.nvidia = self.addresses = None
        self.kernel = ct.WinDLL("kernel32.dll", winmode=0x800)
        self.power_info = ct.WinDLL("powrprof.dll", winmode=0x800).CallNtPowerInformation
        self.processors = (Processor * (os.cpu_count() or 1))()
        self.active = False
        self.denied = set()
        self._desktop_cpu_history = desktop_cpu_history is True
        self._history_cpu_counters = None
        self._active_cpu_groups = None
        if self._desktop_cpu_history:
            try:
                groups = self.kernel.GetActiveProcessorGroupCount
                groups.argtypes, groups.restype = [], ct.c_uint16
                self._active_cpu_groups = groups
            except (AttributeError, OSError):
                pass  # Existing live and comparison paths do not need this proof.

    def _single_history_group(self):
        # GetSystemTimes can report only the calling thread's primary group.
        # This is scope metadata for an already requested sample, not another
        # sensor sample. Only one raw baseline, not a history, stays native.
        if self._active_cpu_groups is None:
            return False
        try:
            count = self._active_cpu_groups()
        except (OSError, ValueError):
            return False
        return type(count) is int and count == 1

    def _start(self):
        for attr, provider in (("counters", Counters), ("nvidia", Nvidia),
                               ("addresses", AdapterAddresses)):
            try:
                setattr(self, attr, provider())
            except (OSError, AttributeError) as error:
                if isinstance(error, PermissionError):
                    self.denied.add(attr)
                setattr(self, attr, None)
        self.active = True

    def _cpu(self, data, performance):
        comparison_times = None
        idle, kernel, user = ct.c_ulonglong(), ct.c_ulonglong(), ct.c_ulonglong()
        history = getattr(self, "_desktop_cpu_history", False)
        group_before = history and self._single_history_group()
        if self.kernel.GetSystemTimes(ref(idle), ref(kernel), ref(user)):
            total = kernel.value + user.value
            previous = self.previous
            total_delta, idle_delta = ((total - previous[0], idle.value - previous[1]) if previous else (0, 0))
            if total_delta > 0:
                ratio = idle_delta / total_delta
                data["cpu"] = max(0, min(100, 100 * (1 - ratio)))
            if history:
                same_scope = group_before and self._single_history_group()
                raw_cpu = (idle.value, kernel.value, user.value)
                old_cpu = self._history_cpu_counters
                # Kernel time includes idle time. A larger user delta cannot
                # make negative kernel time or extra idle ticks plausible.
                valid_endpoint = same_scope and idle.value <= kernel.value
                valid_delta = False
                if valid_endpoint and old_cpu is not None:
                    elapsed_idle, elapsed_kernel, elapsed_user = (now - old for now, old in zip(raw_cpu, old_cpu))
                    valid_delta = (0 <= old_cpu[0] <= old_cpu[1]
                                   and 0 <= elapsed_idle <= elapsed_kernel
                                   and elapsed_user >= 0
                                   and elapsed_kernel + elapsed_user > 0)
                # When either endpoint, scope, or the delta is unverified, do
                # not bridge the break using this legacy live value or clamp.
                self._history_cpu_counters = raw_cpu if valid_endpoint and (old_cpu is None or valid_delta) else None
                data["cpuHistoryBasis"] = ("single_group_system_times" if valid_delta else
                                           "unverified_delta" if same_scope else "unverified_scope")
            self.previous = (total, idle.value)
            # GetSystemTimes can be specific to the calling thread's primary
            # processor group with >64 processors. Do not compare a presumed
            # system-wide identity across native bridge threads on that host.
            if len(self.processors) <= 64:
                comparison_times = (total, idle.value)
        elif history:
            self._history_cpu_counters = None
            data["cpuHistoryBasis"] = "unverified_delta"
        if self.power_info(11, None, 0, self.processors, ct.sizeof(self.processors)):
            return comparison_times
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
        return comparison_times

    def _power(self, data, *, comparison=False):
        status = PowerStatus(ac=255, flags=255) if comparison else PowerStatus()
        if not self.kernel.GetSystemPowerStatus(ref(status)):
            return None
        # The verified supply is internal. Legacy display fields and the
        # default Monitor/Agent calls keep their existing behavior.
        verified_supply = classify(status)["source"] if comparison else None
        if status.ac in (0, 1):
            data["power"] = "接通电源" if status.ac else "使用电池"
        if status.flags == 255:
            data["batteryNote"] = "无法读取电池状态"
            return verified_supply
        if status.flags & 128:
            data["batteryNote"] = "未检测到电池"
            return verified_supply
        if status.percent <= 100:
            data["battery"] = status.percent
        battery = Battery()
        if self.power_info(5, None, 0, ref(battery), ct.sizeof(battery)) == 0:
            if battery.present and 0 < abs(battery.rate) < 1000000 and battery.rate != -1:
                if battery.charging or battery.discharging:
                    data["rate"] = abs(battery.rate) / (1000 if battery.charging else -1000)
        return verified_supply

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
        return self._sample(comparison=False)[0]

    def sample_with_power_evidence(self):
        """The normal sample and private supply/CPU counters from the same calls."""
        return self._sample(comparison=True)

    def _sample(self, *, comparison):
        with self.lock:
            start = time.perf_counter()
            observed_at = time.time_ns() // 1_000_000
            first = not self.active
            if first:
                self._start()
            data = {"cold": first}
            collected = self.counters and self.counters.collect()
            cpu_times = self._cpu(data, self.counters.read("performance") if collected else {})
            supply = self._power(data, comparison=True) if comparison else self._power(data)
            self._temperature(data, self.counters.read("thermal") if collected else {})
            nvidia = self.nvidia.read() if self.nvidia else []
            windows = engine_loads(self.counters.read("gpu"), identified=True) if collected else []
            data["gpu"] = merge_gpus(nvidia, windows, self.addresses)
            if "counters" in self.denied:
                data["thermalNote"] = "没有读取系统性能计数器的权限"
            if "nvidia" in self.denied or getattr(self.nvidia, "denied", False):
                data["gpuNote"] = "没有读取 NVIDIA 传感器的权限，保留可用的系统读数"
            data["sampleMs"] = round((time.perf_counter() - start) * 1000, 1)
            # Mark the oldest possible observation, not completion of a slow
            # provider call that would make earlier readings appear fresh.
            data["sampledAt"] = observed_at
            return data, supply, cpu_times

    def close(self):
        with self.lock:
            for provider in (self.counters, self.nvidia, self.addresses):
                if provider:
                    provider.close()
            self.counters = self.nvidia = self.addresses = self.previous = None
            self.zones.clear()
            self.denied.clear()
            self._history_cpu_counters = None
            self.active = False
