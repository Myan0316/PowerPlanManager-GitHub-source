"""Bounded, package-scope CPU signature evidence for the local inventory.

DMTF SMBIOS 3.8 DSP0134 sections 6.1.2/6.1.3, 7.5, 7.5.3.1:
https://www.dmtf.org/sites/default/files/standards/documents/DSP0134_3.8.0.pdf#page=54
The raw Type 4 Processor ID is CPUID leaf 1 EAX then EDX for a CPUID-
capable x86 processor. The Win32_Processor ProcessorId string maps to that
field but is not independently decoded:
https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-processor
https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-getsystemfirmwaretable

This metadata is a firmware/OS report, not actual CPUID execution or
per-core type evidence. Never use it as a scheduling permission or to
associate a logical processor with a P/E/LP-E core.
"""

import ctypes
import os
import re
import struct

from core.monitoring.hardware_inventory_windows import InventoryUnavailable, query_inventory
from core.scheduling.cpu_architecture import read_cpu_identity

_CPUID_SOURCE = "windows.smbios.type4.cpuid1_eax"
_VENDOR_SOURCE = "windows.registry.CentralProcessor.VendorIdentifier"
SCOPE = "single_package_firmware_report"
MAX_FIRMWARE_BYTES = 1024 * 1024
_MAX_RECORDS = 4096
_RSMB = int.from_bytes(b"RSMB", "big")
_VENDOR_NAMES = {
    "authenticamd": "amd",
    "amd": "amd",
    "advanced micro devices, inc.": "amd",
    "advanced micro devices, inc": "amd",
    "genuineintel": "intel",
    "intel": "intel",
    "intel corporation": "intel",
    "intel(r) corporation": "intel",
}


def _unavailable(reason):
    return {"status": "unknown", "reason": reason, "scope": SCOPE,
            "vendor": None, "family": None, "model": None, "stepping": None,
            "source": _CPUID_SOURCE, "vendor_source": _VENDOR_SOURCE}


def _vendor(value):
    if type(value) is bytes:
        try:
            value = value.decode("ascii")
        except UnicodeError:
            return None
    return _VENDOR_NAMES.get(value.strip().lower()) if type(value) is str else None


def _collect_firmware(query):
    size = query(None, 0)
    if type(size) is not int or not 8 <= size <= MAX_FIRMWARE_BYTES:
        raise InventoryUnavailable("firmware_table_unavailable")
    # Bounded buffer growth; never accept a truncated table.
    for _ in range(3):
        buffer = (ctypes.c_ubyte * size)()
        count = query(buffer, size)
        if type(count) is not int or not 8 <= count <= MAX_FIRMWARE_BYTES:
            raise InventoryUnavailable("firmware_table_unavailable")
        if count <= size:
            return bytes(buffer[:count])
        size = count
    raise InventoryUnavailable("firmware_table_unavailable")


def read_raw_smbios():
    """Use the documented user-mode firmware read. No driver, file or shell."""
    if os.name != "nt":
        raise InventoryUnavailable("unsupported_platform")
    try:
        native = ctypes.WinDLL("kernel32.dll", winmode=0x800).GetSystemFirmwareTable
        native.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        native.restype = ctypes.c_uint32
        return _collect_firmware(lambda buf, size: native(_RSMB, 0, buf, size))
    except (AttributeError, OSError, RuntimeError, ValueError) as error:
        if isinstance(error, InventoryUnavailable):
            raise
        raise InventoryUnavailable("firmware_table_unavailable") from None


def _package_signature(raw):
    """Parse one enabled populated Central Processor's Type 4 record.

    Only manufacturer and EAX/EDX leave this parser; other strings, serial
    numbers and firmware identifiers never enter the output.
    """
    if type(raw) is not bytes or not 8 <= len(raw) <= MAX_FIRMWARE_BYTES:
        raise ValueError("invalid_firmware_table")
    # RawSMBIOSData: four byte header then little endian Length and table.
    if raw[1] not in (2, 3) or struct.unpack_from("<I", raw, 4)[0] != len(raw) - 8:
        raise ValueError("invalid_firmware_table")
    offset = 8
    packages = []
    found_end = False
    for _ in range(_MAX_RECORDS):
        if offset + 4 > len(raw):
            break
        kind, length = struct.unpack_from("<BB", raw, offset)
        if length < 4 or offset + length + 2 > len(raw):
            raise ValueError("invalid_firmware_table")
        formatted_end = offset + length
        strings_end = raw.find(b"\x00\x00", formatted_end)
        if strings_end == -1:
            raise ValueError("invalid_firmware_table")
        if kind == 127:
            if length != 4 or strings_end != formatted_end or any(raw[strings_end + 2:]):
                raise ValueError("invalid_firmware_table")
            found_end = True
            break
        if kind == 4:
            if length < 0x1A:
                raise ValueError("invalid_firmware_table")
            flags = raw[offset + 0x18]
            if flags & 0x40:  # populated socket
                if raw[offset + 5] != 3 or flags != 0x41:
                    raise ValueError("processor_package_ambiguous")
                index = raw[offset + 7]
                strings = raw[formatted_end:strings_end].split(b"\x00")
                if index == 0 or index > len(strings):
                    raise ValueError("processor_vendor_unverified")
                packages.append((_vendor(strings[index - 1]), *struct.unpack_from("<II", raw, offset + 8)))
                if len(packages) > 1:
                    raise ValueError("processor_package_ambiguous")
        offset = strings_end + 2
    if not found_end:
        raise ValueError("invalid_firmware_table")
    if len(packages) != 1:
        raise ValueError("processor_package_ambiguous")
    return packages[0]


def _decode_fms(vendor, eax, edx):
    # Without CPUID support SMBIOS stores a reset DX value, with EDX zero.
    # Reserved or unsupported combinations are withheld, not guessed.
    if edx == 0 or edx == 0xFFFFFFFF or eax & 0xF000C000 or eax == 0:
        raise ValueError("invalid_processor_signature")
    base_family, base_model, stepping = (eax >> 8) & 15, (eax >> 4) & 15, eax & 15
    ext_family, ext_model = (eax >> 20) & 255, (eax >> 16) & 15
    if not 4 <= base_family <= 15 or (vendor == "amd" and eax & 0x3000):
        raise ValueError("invalid_processor_signature")
    if (vendor == "intel" and eax & 0x3000 == 0x3000) or (base_family != 15 and ext_family):
        raise ValueError("invalid_processor_signature")
    # AMD CPUID Specification 25481, section Fn0000_0001_EAX:
    # https://www.amd.com/content/dam/amd/en/documents/archived-tech-docs/design-guides/25481.pdf#page=10
    # Intel SDM Vol 2 CPUID: base family 6 or F uses extended model.
    # https://cdrdv2-public.intel.com/774492/325383-sdm-vol-2abcd.pdf#page=351
    extended_model = base_family == 15 or (vendor == "intel" and base_family == 6)
    if ext_model and not extended_model:
        raise ValueError("invalid_processor_signature")
    family = base_family + ext_family
    if vendor == "amd" and family > 255:
        raise ValueError("invalid_processor_signature")
    return family, base_model + (ext_model << 4 if extended_model else 0), stepping


def package_cpuid(cpu_rows, *, query=query_inventory, read_firmware=read_raw_smbios, read_identity=read_cpu_identity):
    """Cross-check firmware, fixed CIM fields and local vendor before exposing FMS.

    HypervisorPresent=False is a conservative provider-reported prerequisite,
    not an assertion that an undetectable hypervisor cannot exist.
    """
    if type(cpu_rows) is not list or len(cpu_rows) != 1 or type(cpu_rows[0]) is not dict:
        return _unavailable("processor_package_ambiguous")
    row = cpu_rows[0]
    if type(row.get("Architecture")) is not int or row["Architecture"] not in (0, 9):
        return _unavailable("processor_architecture_unverified")
    vendor = _vendor(row.get("Manufacturer"))
    if vendor is None:
        return _unavailable("processor_vendor_unverified")
    identity = row.get("ProcessorId")
    if type(identity) is not str or not re.fullmatch(r"[0-9a-fA-F]{16}", identity):
        return _unavailable("processor_signature_not_reported")
    try:
        system = query("cpu_environment")
        if (type(system) is not list or len(system) != 1 or type(system[0]) is not dict
                or system[0].get("HypervisorPresent") is not False):
            return _unavailable("virtualization_unverified")
        if type(system[0].get("NumberOfProcessors")) is not int or system[0]["NumberOfProcessors"] != 1:
            return _unavailable("processor_package_ambiguous")
        if read_identity()[0] != vendor:
            return _unavailable("processor_vendor_unverified")
        firmware_vendor, eax, edx = _package_signature(read_firmware())
        if firmware_vendor != vendor:
            return _unavailable("processor_vendor_unverified")
        # WMI documents the underlying DWORDs, not its text rendering order.
        # Accept only an exact corroboration of those two DWORDs; derive FMS
        # from the specified raw offsets, never from a guessed text substring.
        if identity.upper() not in (f"{edx:08X}{eax:08X}", f"{eax:08X}{edx:08X}"):
            return _unavailable("processor_signature_mismatch")
        family, model, stepping = _decode_fms(vendor, eax, edx)
    except InventoryUnavailable as error:
        allowed = {"unsupported_platform", "firmware_table_unavailable", "provider_unavailable",
                   "provider_failed", "timed_out", "permission_denied", "output_limit", "row_limit",
                   "invalid_provider_response", "unsupported_category"}
        return _unavailable(str(error) if str(error) in allowed else "processor_signature_unavailable")
    except ValueError as error:
        allowed = {"invalid_firmware_table", "processor_package_ambiguous", "processor_vendor_unverified",
                   "invalid_processor_signature"}
        return _unavailable(str(error) if str(error) in allowed else "processor_signature_unavailable")
    except (OSError, RuntimeError, TypeError, KeyError, IndexError):
        return _unavailable("processor_signature_unavailable")
    return {**_unavailable(None), "status": "available", "vendor": vendor,
            "family": family, "model": model, "stepping": stepping}
