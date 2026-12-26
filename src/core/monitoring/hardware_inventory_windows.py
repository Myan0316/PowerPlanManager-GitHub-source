"""Bounded, local-only, read-only Windows CIM inventory boundary.

The caller selects a fixed query kind; no device names, filters, paths, or
script fragments supplied by the renderer are ever incorporated in a command.
"""

import ctypes
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess

from core.platform.system import CREATE_NO_WINDOW


MAX_ROWS = 128
MAX_OUTPUT = 256 * 1024
TIMEOUT_SECONDS = 6

# Deliberately omit serial numbers, UUIDs, device IDs, computer/user names,
# file paths and free-form raw diagnostics. ProcessorId is the x86 CPUID
# evidence field documented by Microsoft, and is confined to the local
# signature verifier; it is not displayed, exported, or treated as a device ID.
# Storage UniqueId is transient comparison evidence only, never displayed,
# persisted in a scan result, copied, or exported; no serials or paths are read.
QUERIES = {
    "system": ("Win32_OperatingSystem", ("Caption", "Version", "BuildNumber", "OSArchitecture")),
    "cpu": ("Win32_Processor", ("Name", "Manufacturer", "Architecture", "ProcessorId")),
    # Internal evidence only, not an independent user-facing inventory category.
    "cpu_environment": ("Win32_ComputerSystem", ("HypervisorPresent", "NumberOfProcessors")),
    "board": ("Win32_BaseBoard", ("Manufacturer", "Product", "Version")),
    "bios": ("Win32_BIOS", ("Manufacturer", "SMBIOSBIOSVersion", "ReleaseDate")),
    "memory": ("Win32_PhysicalMemory", (
        "DeviceLocator", "Manufacturer", "PartNumber", "Capacity",
        "SMBIOSMemoryType", "ConfiguredClockSpeed", "Speed")),
    "memory_arrays": ("Win32_PhysicalMemoryArray", ("MemoryDevices", "Use")),
    "disks": ("Win32_DiskDrive", ("Model", "Size", "InterfaceType")),
    "storage_disks": ("MSFT_Disk", ("Number", "Model", "Size", "BusType", "NumberOfPartitions",
                                     "IsOffline", "IsClustered", "UniqueId", "UniqueIdFormat")),
    "storage_partitions": ("MSFT_Partition", ("DiskNumber", "PartitionNumber", "DriveLetter", "Size")),
    "storage_volumes": ("MSFT_Volume", ("DriveLetter", "Size", "DriveType")),
    "storage_physical": ("MSFT_PhysicalDisk", ("Model", "Size", "BusType", "UniqueId", "UniqueIdFormat",
                                              "MediaType", "IsPartial")),
    "adapters": ("Win32_VideoController", ("Name", "DriverVersion")),
}


_STORAGE_KINDS = frozenset(("storage_disks", "storage_partitions", "storage_volumes", "storage_physical"))
_STORAGE_NAMESPACE = r"root\Microsoft\Windows\Storage"


class InventoryUnavailable(RuntimeError):
    """Stable public reason without shell output, path, or device identifiers."""


def _system_directory(kernel=None):
    """Resolve the system directory through kernel32, not inherited environment."""
    library = kernel if kernel is not None else ctypes.WinDLL("kernel32.dll", winmode=0x800)
    read = library.GetSystemDirectoryW
    read.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    read.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(32768)
    count = read(buffer, len(buffer))
    if not 0 < count < len(buffer) or count != len(buffer.value):
        raise InventoryUnavailable("provider_unavailable")
    directory = PureWindowsPath(buffer.value)
    # No UNC, device namespace, relative segments, network, or removable drive.
    if (not re.fullmatch(r"[A-Za-z]:", directory.drive) or directory.root != "\\"
            or any(part in (".", "..") or ":" in part for part in directory.parts[1:])):
        raise InventoryUnavailable("provider_unavailable")
    drive = library.GetDriveTypeW
    drive.argtypes = [ctypes.c_wchar_p]
    drive.restype = ctypes.c_uint32
    if drive(directory.anchor) != 3:  # DRIVE_FIXED
        raise InventoryUnavailable("provider_unavailable")
    return directory


def _system_powershell():
    directory = _system_directory()
    target = directory / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    # Reject reparse points component by component, before following a path
    # that could redirect the supposedly built-in executable elsewhere.
    for index in range(2, len(target.parts) + 1):
        component = Path(*target.parts[:index])
        info = component.lstat()
        attributes = getattr(info, "st_file_attributes", None)
        if attributes is None or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise InventoryUnavailable("provider_unavailable")
        expect_type = stat.S_ISREG if index == len(target.parts) else stat.S_ISDIR
        if not expect_type(info.st_mode):
            raise InventoryUnavailable("provider_unavailable")
    return Path(str(target))


def _script(kind):
    klass, fields = QUERIES[kind]
    namespace = _STORAGE_NAMESPACE if kind in _STORAGE_KINDS else "root/cimv2"
    selectors = []
    for field in fields:
        if kind == "bios" and field == "ReleaseDate":
            selectors.append("@{Name='ReleaseDate';Expression={if ($_.ReleaseDate -is [datetime]) "
                             "{$_.ReleaseDate.ToString('yyyy-MM-dd',[Globalization.CultureInfo]::InvariantCulture)}}}")
        elif kind in _STORAGE_KINDS and field == "DriveLetter":
            # CIM Char16 must be a scalar string in the bounded JSON result.
            selectors.append("@{Name='DriveLetter';Expression={if ($null -ne $_.DriveLetter) {[string]$_.DriveLetter}}}")
        else:
            selectors.append(field)
    return ("$ErrorActionPreference='Stop';$WarningPreference='Stop';"
            "$ProgressPreference='SilentlyContinue';$VerbosePreference='SilentlyContinue';"
            "$DebugPreference='SilentlyContinue';$InformationPreference='SilentlyContinue';"
            "$env:PSModulePath=$PSHOME+'\\Modules';"
            "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
            "try {"
            f"$rows=@(CimCmdlets\\Get-CimInstance -Namespace {namespace} -ClassName {klass} "
            f"-Property {','.join(fields)} -OperationTimeoutSec 4 | "
            f"Microsoft.PowerShell.Utility\\Select-Object -First {MAX_ROWS + 1} -Property {','.join(selectors)});"
            f"if ($rows.Count -gt {MAX_ROWS}) {{exit 7}};"
            # Cap every allowlisted provider value before JSON construction.
            # Reject an overlong or non-scalar value, never truncate a fact.
            "foreach ($row in $rows) {foreach ($property in $row.PSObject.Properties) {"
            "$value=$property.Value;"
            "if ($value -is [string]) {if ($value.Length -gt 200) {exit 6}} "
            "elseif ($null -ne $value -and $value -isnot [byte] -and $value -isnot [uint16] "
            "-and $value -isnot [int16] -and $value -isnot [uint32] -and $value -isnot [int32] "
            "-and $value -isnot [uint64] -and $value -isnot [int64] -and $value -isnot [bool]) {exit 6}"
            "}};"
            "$json=Microsoft.PowerShell.Utility\\ConvertTo-Json -InputObject $rows -Compress -Depth 2;"
            f"if ([Text.UTF8Encoding]::new($false).GetByteCount($json) -gt {MAX_OUTPUT}) {{exit 6}};"
            "[Console]::Write($json);"
            "} catch {"
            "if ($_.CategoryInfo.Category -eq 'PermissionDenied') {exit 5};exit 1}")


def query_inventory(kind):
    if kind not in QUERIES:
        raise InventoryUnavailable("unsupported_category")
    if os.name != "nt":
        raise InventoryUnavailable("unsupported_platform")
    try:
        executable = _system_powershell()
        environment = dict(os.environ)
        environment["SystemRoot"] = environment["WINDIR"] = str(executable.parents[3])
        # Prevent user profile/module search paths from replacing the fixed
        # built-in CIM and Utility cmdlets with same-named modules.
        environment["PSModulePath"] = str(executable.parent / "Modules")
        result = subprocess.run(
            [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _script(kind)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS, creationflags=CREATE_NO_WINDOW, check=False,
            cwd=str(executable.parent), env=environment)
    except subprocess.TimeoutExpired:
        raise InventoryUnavailable("timed_out") from None
    except (AttributeError, OSError, ValueError, RuntimeError) as error:
        if isinstance(error, InventoryUnavailable):
            raise
        raise InventoryUnavailable("provider_unavailable") from None
    if result.returncode:
        raise InventoryUnavailable({5:"permission_denied", 6:"output_limit", 7:"row_limit"}
                                   .get(result.returncode, "provider_failed"))
    if not isinstance(result.stdout, bytes) or len(result.stdout) > MAX_OUTPUT:
        raise InventoryUnavailable("output_limit")
    try:
        rows = json.loads(result.stdout.decode("utf-8-sig"))
    except (UnicodeError, ValueError):
        raise InventoryUnavailable("invalid_provider_response") from None
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise InventoryUnavailable("invalid_provider_response")
    if len(rows) > MAX_ROWS:
        raise InventoryUnavailable("row_limit")
    return rows
