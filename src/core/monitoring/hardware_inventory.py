"""Allowlisted hardware facts, separate from sensor streams and SKU metadata."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
import re
import threading
import time
import unicodedata

from core.monitoring.hardware_inventory_windows import (InventoryUnavailable, MAX_ROWS, QUERIES,
                                                         query_inventory)
from core.monitoring.display_inventory import DisplayUnavailable, read_displays
from core.monitoring.physical_memory import read_memory
from core.monitoring.cpu_signature import package_cpuid, SCOPE as CPUID_SCOPE
from core.monitoring.storage_inventory import read_storage_inventory
from core.platform import system_power
from core.scheduling.cpu_topology import get_cpu_topology


SCHEMA_VERSION = 1
CATEGORIES = ("system", "cpu", "board", "bios", "memory", "disks", "adapters", "monitors")
_REASONS = {"unsupported_category", "unsupported_platform", "provider_unavailable", "timed_out",
            "permission_denied", "provider_failed", "output_limit", "row_limit", "invalid_provider_response"}
_PLACEHOLDERS = {"unknown", "not available", "none", "n/a", "default string", "system product name",
                 "system manufacturer", "to be filled by o.e.m.", "oem", "not specified", "not applicable"}
# Windows provider documentation labels ConfiguredClockSpeed in MHz.
# Keep that exact reported unit, not a guessed DDR conversion.
_FIELD_MAP = {
    "system": (("caption", "Caption", "text", None), ("version", "Version", "text", None),
               ("build", "BuildNumber", "text", None), ("architecture", "OSArchitecture", "text", None)),
    "cpu": (("name", "Name", "text", None), ("manufacturer", "Manufacturer", "text", None)),
    "board": (("manufacturer", "Manufacturer", "text", None), ("model", "Product", "text", None),
              ("version", "Version", "text", None)),
    "bios": (("manufacturer", "Manufacturer", "text", None), ("version", "SMBIOSBIOSVersion", "text", None),
             ("release_date", "ReleaseDate", "date", None)),
    "memory": (("slot_label", "DeviceLocator", "text", None), ("manufacturer", "Manufacturer", "text", None),
               ("part_number", "PartNumber", "text", None), ("capacity", "Capacity", "positive", "bytes"),
               ("smbios_type_code", "SMBIOSMemoryType", "positive", "code"),
               ("configured_clock_reported", "ConfiguredClockSpeed", "positive", "MHz"),
               ("speed_raw", "Speed", "positive", None)),
    "disks": (("model", "Model", "text", None), ("capacity", "Size", "positive", "bytes"),
              ("reported_interface", "InterfaceType", "text", None)),
    "adapters": (("name", "Name", "text", None), ("driver_version", "DriverVersion", "text", None)),
}
# No inference for fields the selected native source does not establish.
_MISSING = {
    "board": ("chipset",),
    "memory": ("channels", "runtime_timings", "runtime_voltage"),
    "disks": ("physical_medium", "actual_bus", "associated_volumes", "temperature", "health"),
    "adapters": ("adapter_identity",),
    "monitors": ("edid_identity", "current_resolution", "current_refresh_rate", "physical_size", "primary"),
}
# The generic SMBIOS type code remains visible alongside a conservative label.
_MEMORY_TYPES = {18: "DDR", 19: "DDR2", 24: "DDR3", 26: "DDR4", 27: "LPDDR",
                 28: "LPDDR2", 29: "LPDDR3", 30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}


def _now():
    return time.time_ns() // 1_000_000


def _text(value):
    if type(value) is not str:
        return None
    if any(unicodedata.category(c).startswith("C") for c in value):
        return None
    value = " ".join(value.split()).strip()
    if (not value or len(value) > 200 or value.casefold() in _PLACEHOLDERS
            or "\\" in value
            or re.search(r"(?:[A-Za-z]:/|(?:^|\s)/|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
                         r"|(?:PCI|USB|ACPI|HID|DISPLAY|ROOT|SWD|BTHENUM|STORAGE|SCSI|IDE|USBSTOR|HDAUDIO)[/#]"
                         r"|(?:VEN|DEV|VID|PID|SUBSYS|REV)_[0-9A-F]{2,}"
                         r"|(?:serial\s*(?:number|no\.?)?|device\s*instance\s*id|uuid)\s*[:=])", value, re.I)):
        return None
    return value


def _value(raw, kind):
    if kind == "text":
        return _text(raw)
    if kind == "date":
        try:
            return date.fromisoformat(raw).isoformat() if type(raw) is str and len(raw) == 10 else None
        except ValueError:
            return None
    if kind == "positive":
        if type(raw) is str and re.fullmatch(r"[0-9]{1,16}", raw):
            raw = int(raw)
        # JavaScript transport must preserve exact values.
        return raw if type(raw) is int and 0 < raw <= 2**53 - 1 else None
    return None


def _field(value, unit, source, at, reason=None):
    return {"value": value, "unit": unit, "source": source,
            "kind": "system_reported" if source is not None else "unknown",
            "observed_at_ms": at, "status": "available" if value is not None else "unavailable",
            "reason": None if value is not None else reason or "not_reported"}


def _unavailable_fields(category):
    return {key: _field(None, None, None, None, "source_not_established")
            for key in _MISSING.get(category, ())}


def _read_rows(query, kind):
    rows = query(kind)
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise InventoryUnavailable("invalid_provider_response")
    if len(rows) > MAX_ROWS:
        raise InventoryUnavailable("row_limit")
    return rows


def _devices(category, rows, at):
    klass = QUERIES[category][0]
    devices = []
    for index, raw in enumerate(rows, 1):
        fields = {
            key: _field(_value(raw.get(native), kind), unit, f"windows.cim.{klass}.{native}", at)
            for key, native, kind, unit in _FIELD_MAP[category]
        }
        if category == "memory":
            type_code = fields["smbios_type_code"]
            fields["memory_type"] = _field(_MEMORY_TYPES.get(type_code["value"]), None,
                type_code["source"], at, "type_code_not_mapped")
        # A snapshot-local ordinal is intentionally not a stable device ID.
        devices.append({"key": f"{category}.{index}", "identity_scope": "snapshot_only", "fields": fields})
    return devices


def _native_summary(category, topology, power, clock):
    fields = {}
    if category == "cpu":
        try:
            info = topology()
        except (OSError, RuntimeError, ValueError, TypeError):
            info = {}
        valid = isinstance(info, dict) and info.get("status") == "available"
        at = clock()
        for field, native in (("physical_cores", "physical_core_count"),
                              ("logical_processors", "logical_processor_count")):
            value = _value(info.get(native), "positive") if valid else None
            fields[field] = _field(value, "count", "windows.get_logical_processor_information_ex",
                                   at, "topology_unavailable")
    if category == "system":
        try:
            observed = power()
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            observed = {}
        if not isinstance(observed, dict):
            observed = {}
        at = clock()
        source = observed.get("source")
        battery = observed.get("battery_present")
        fields["power_source"] = _field(source if source in ("ac", "battery") else None,
                                         None, "windows.get_system_power_status", at)
        fields["battery_present"] = _field(battery if type(battery) is bool else None,
                                            None, "windows.get_system_power_status", at)
    return fields


def _memory_summary(rows, query, clock, at):
    fields = {}
    capacities = [_value(row.get("Capacity"), "positive") for row in rows]
    total = sum(capacities) if capacities and all(value is not None for value in capacities) else None
    fields["reported_installed_capacity"] = _field(_value(total, "positive"), "bytes",
                                                    "windows.cim.Win32_PhysicalMemory.Capacity", at)
    fields["reported_module_count"] = _field(len(rows) if rows else None, "count",
                                              "windows.cim.Win32_PhysicalMemory", at)
    slots = None
    reason = "not_reported"
    try:
        arrays = _read_rows(query, "memory_arrays")
        # Use == 3 means system memory; other or unknown arrays cannot
        # establish installed-system-memory slot capacity.
        known = [a for a in arrays if a.get("Use") == 3]
        counts = [_value(a.get("MemoryDevices"), "positive") for a in known]
        if counts and all(n is not None for n in counts) and all(a.get("Use") not in (None, 1, 2) for a in arrays):
            slots = sum(counts) if sum(counts) >= len(rows) else None
    except InventoryUnavailable as error:
        reason = str(error) if str(error) in _REASONS else "provider_failed"
    fields["reported_slots"] = _field(slots, "count", "windows.cim.Win32_PhysicalMemoryArray.MemoryDevices",
                                       clock(), reason)
    return fields


def _display_devices(read_displays, clock):
    try:
        rows = read_displays()
    except DisplayUnavailable as error:
        reason = str(error)
        return [], reason if reason in ("permission_denied","unsupported_platform","display_provider_failed",
            "display_mapping_unconfirmed","display_path_limit") else "display_provider_failed"
    if type(rows) is not list or any(type(row) is not dict for row in rows) or len(rows) > MAX_ROWS:
        return [], "invalid_provider_response"
    at = clock()
    devices = []
    for index,row in enumerate(rows,1):
        fields = {
            "model": _field(_text(row.get("model")), None, "windows.display_config.target_name.edid", at),
            "edid_identity": _field(True if row.get("edid_identity") is True else None, None,
                "windows.display_config.target_name.edid", at, "display_mapping_unconfirmed"),
            "current_resolution": _field(_text(row.get("current_resolution")), "px",
                "windows.display_config.source_mode", at),
            "signal_resolution": _field(_text(row.get("signal_resolution")), "px",
                "windows.display_config.target_mode.active_size", at),
            "physical_size": _field(None, None, None, None, "source_not_established"),
            "primary": _field(row["primary"] if type(row.get("primary")) is bool else None, None,
                "windows.display_config.source_mode.position", at, "display_mapping_unconfirmed"),
        }
        for field,source in (("current_refresh_rate","windows.display_config.path.refresh_rate"),
                             ("signal_refresh_rate","windows.display_config.target_mode.v_sync")):
            value = row.get(field)
            fields[field] = _field(value if type(value) in (float,int) and 0 < value <= 10000 else None,
                                    "Hz", source, at)
        devices.append({"key":f"monitors.{index}","identity_scope":"snapshot_only","fields":fields})
    return devices, None if devices else "no_instances"


def _storage_devices(rows, at):
    source = "windows.storage.MSFT_Disk."
    volume_source = "windows.storage.MSFT_Partition+MSFT_Volume.DriveLetter"
    devices = []
    for index, row in enumerate(rows, 1):
        entries = row["lettered_volumes"]
        volume_text = (
            "；".join(f'{entry["drive_letter"]}: {entry["size_bytes"] / 1024**3:.2f} GiB'
                      for entry in entries) or "未发现盘符卷（无盘符卷未核对）"
        ) if entries is not None else None
        fields = {
            "model": _field(_text(row["model"]), None, source + "Model", at),
            "capacity": _field(_value(row["size"], "positive"), "bytes", source + "Size", at),
            "actual_bus": _field(row["bus"], None, source + "BusType", at, "bus_type_not_reported"),
            "disk_scope": _field(row["scope"], None, source + "BusType", at),
            "physical_medium": _field(row["medium"], None, "windows.storage.MSFT_PhysicalDisk.MediaType",
                                      at, row["medium_reason"]),
            "associated_volumes": {**_field(volume_text, None, volume_source, at, row["volume_reason"]),
                                   "scope": "drive_lettered_volumes_only",
                                   "volume_entries": entries},
            "associated_volume_count": {**_field(len(entries) if entries is not None else None, "count",
                                                volume_source, at, row["volume_reason"]),
                                        "scope": "drive_lettered_volumes_only"},
            "associated_volume_capacity": {**_field(sum(item["size_bytes"] for item in entries)
                                                   if entries is not None else None, "bytes",
                                                   volume_source, at, row["volume_reason"]),
                                           "scope": "drive_lettered_volumes_only"},
            "temperature": _field(None, None, None, None, "source_not_established"),
            "health": _field(None, None, None, None, "source_not_established"),
        }
        devices.append({"key": f"disks.{index}", "identity_scope": "snapshot_only", "fields": fields})
    return devices


def _cpuid_summary(observed, at):
    return {
        f"cpuid_{name}": {
            **_field(observed.get(name), None if name == "vendor" else "code",
                     observed.get("vendor_source" if name == "vendor" else "source"), at, observed.get("reason")),
            "scope": CPUID_SCOPE,
        }
        for name in ("vendor", "family", "model", "stepping")
    }


def scan_category(category, *, query=query_inventory, topology=get_cpu_topology,
                  power=system_power.read, displays=read_displays, memory=read_memory, clock=_now,
                  cpuid=package_cpuid, storage=read_storage_inventory):
    """Produce a fresh category result; independent reads may be partial."""
    if category not in CATEGORIES:
        raise ValueError("Hardware category is not supported.")
    at = clock()
    reason = None
    devices = []
    summary = _unavailable_fields(category)
    summary.update(_native_summary(category, topology, power, clock))
    if category == "cpu":
        summary.update(_cpuid_summary({"reason": "processor_signature_not_reported"}, None))
    if category == "memory":
        summary.update({key: _field(None, unit, source, None) for key, unit, source in (
            ("reported_installed_capacity", "bytes", "windows.cim.Win32_PhysicalMemory.Capacity"),
            ("reported_module_count", "count", "windows.cim.Win32_PhysicalMemory"),
            ("reported_slots", "count", "windows.cim.Win32_PhysicalMemoryArray.MemoryDevices"),
        )})
    if category == "memory":
        physical = memory()
        observed = physical.get("observed_at_ms")
        for key,native,unit in (("os_visible_capacity","total","bytes"),
                                ("os_available_capacity","available","bytes"),
                                ("memory_load_at_scan","utilization","%")):
            val=physical.get(native) if physical.get("status")=="available" else None
            summary[key]=_field(val,unit,"windows.global_memory_status_ex",observed,physical.get("reason"))
    if category == "monitors":
        devices, reason = _display_devices(displays, clock)
        # Native display path values are per-display; generic placeholders
        # are only used when no paths can be qualified.
        if devices:
            summary = {}
    elif category == "disks":
        rows, storage_reason = storage(query=query)
        if rows:
            devices = _storage_devices(rows, clock())
            summary = {}
        else:
            # Independent legacy read preserves useful basic disk facts but
            # never transfers old/mismatched Storage details to Win32 rows.
            reason = storage_reason
            try:
                rows = _read_rows(query, category)
                devices = _devices(category, rows, clock())
                if not rows:
                    reason = "no_instances"
            except InventoryUnavailable as error:
                reason = str(error) if str(error) in _REASONS else "provider_failed"
            except (OSError, ValueError, RuntimeError, TypeError):
                reason = "provider_failed"
    else:
        try:
            rows = _read_rows(query, category)
            at = clock()
            devices = _devices(category, rows, at)
            if not rows:
                reason = "no_instances"
            if category == "cpu":
                signature = cpuid(rows, query=query)
                summary.update(_cpuid_summary(signature, clock()))
            if category == "memory":
                summary.update(_memory_summary(rows, query, clock, at))
        except InventoryUnavailable as error:
            reason = str(error) if str(error) in _REASONS else "provider_failed"
        except (OSError, ValueError, RuntimeError, TypeError):
            reason = "provider_failed"
    fields = [*summary.values(), *(f for device in devices for f in device["fields"].values())]
    available = any(field["status"] == "available" for field in fields)
    partial = reason is not None or any(field["status"] != "available" for field in fields)
    return {"category": category, "status": "partial" if available and partial else
            "available" if available else "unavailable",
            "reason": reason or (None if available else "no_valid_fields"),
            "completed_at_ms": clock(), "devices": devices, "summary": summary}


class HardwareInventory:
    """One bounded scan at a time; cache previous facts separately, never live."""

    def __init__(self, *, reader=scan_category):
        self._reader = reader
        self._lock = threading.Lock()
        self._previous = {}
        self._latest = {}
        self._revision = 0

    def scan(self, category=None):
        if category is not None and (type(category) is not str or category not in CATEGORIES):
            raise ValueError("Hardware category is not supported.")
        selected = CATEGORIES if category is None else (category,)
        if not self._lock.acquire(blocking=False):
            return {"schema_version": SCHEMA_VERSION, "status": "busy", "scan_id": None,
                    "categories": []}
        try:
            self._revision += 1
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {name: pool.submit(self._reader, name) for name in selected}
                results = []
                for name in selected:
                    try:
                        result = futures[name].result()
                    except Exception:
                        result = {"category": name, "status": "unavailable", "reason": "provider_failed",
                                  "completed_at_ms": _now(), "devices": [], "summary": {}}
                    prior = self._previous.get(name)
                    self._latest[name] = deepcopy(result)
                    if result["status"] != "unavailable":
                        self._previous[name] = deepcopy(result)
                    results.append({**result, "previous": deepcopy(prior) if result["status"] != "available" else None})
            status = "available" if all(r["status"] == "available" for r in results) else (
                "partial" if any(r["status"] != "unavailable" for r in results) else "unavailable")
            return {"schema_version": SCHEMA_VERSION, "status": status,
                    "scan_id": self._revision, "categories": results}
        finally:
            self._lock.release()

    def summary_preview(self):
        """Default share preview: no device IDs, labels, paths or cached past results.

        No clipboard, file, or upload action occurs here.
        """
        if not self._lock.acquire(blocking=False):
            return {"schema_version": SCHEMA_VERSION, "status": "busy", "categories": []}
        try:
            categories = []
            for name in CATEGORIES:
                if name not in self._latest:
                    continue
                row = deepcopy(self._latest[name])
                row["devices"] = [
                    {key: value for key, value in device["fields"].items()
                     if key not in ("slot_label", "part_number", "associated_volumes") and not (name=="monitors" and key=="model")}
                    for device in row["devices"]
                ]
                categories.append(row)
            status = ("not_scanned" if not categories else
                      "available" if all(r["status"] == "available" for r in categories) else
                      "partial" if any(r["status"] != "unavailable" for r in categories) else "unavailable")
            return {"schema_version": SCHEMA_VERSION, "status": status, "categories": categories}
        finally:
            self._lock.release()
