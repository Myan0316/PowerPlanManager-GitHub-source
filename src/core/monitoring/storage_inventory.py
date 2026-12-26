"""Bounded read-only Windows storage evidence for the local hardware inventory.

Sources: Microsoft Storage Management API MSFT_Disk, MSFT_Partition,
MSFT_Volume, MSFT_PhysicalDisk and MSFT_StorageObject. A Windows disk may
be virtual or array-backed. We never equate a logical disk number or model
with a physical disk, or deduce disk media from interface/rotation hints.
https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/msft-disk
https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/msft-partition
https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/msft-volume
https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/msft-physicaldisk
https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/msft-storageobject
"""
from collections import Counter
import re
import time

from core.monitoring.hardware_inventory_windows import InventoryUnavailable, MAX_ROWS, query_inventory

# Keep future/unknown enum values unknown; do not substitute model guesses.
BUS = {1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "IEEE 1394", 5: "SSA", 6: "Fibre Channel",
       7: "USB", 8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC",
       14: "Virtual (system reserved)", 15: "File-backed virtual", 16: "Storage Spaces", 17: "NVMe"}
_MEDIA = {3: "HDD", 4: "SSD", 5: "SCM"}
_ARRAY_VIRTUAL = {8, 14, 15, 16}
_REMOTE = {6, 9}
_DIRECT_CANDIDATES = {1, 2, 3, 4, 5, 7, 10, 11, 12, 13, 17}
# Globally identifying VPD descriptor types, not vendor-specific strings.
_STRONG_ID_FORMATS = {2, 3, 8}
_MAX_BYTES = 2**53 - 1
_SCAN_BUDGET_SECONDS = 18
_REASONS = {"unsupported_platform", "provider_unavailable", "timed_out", "permission_denied", "provider_failed",
            "output_limit", "row_limit", "invalid_provider_response", "storage_scan_timed_out",
            "storage_disk_changed", "storage_disk_ambiguous", "storage_partition_ambiguous",
            "storage_volume_ambiguous"}


def _int(value, lo, hi):
    if type(value) is str and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    return value if type(value) is int and lo <= value <= hi else None


def _str(value):
    return value.strip() if type(value) is str and 0 < len(value.strip()) <= 200 else None


def _id(row):
    # Internal raw comparison only. No identifier enters the result dict.
    value, kind = row.get("UniqueId"), _int(row.get("UniqueIdFormat"), 0, 65535)
    valid = (type(value) is str and 0 < len(value) <= 200 and value == value.strip()
             and not any(ord(char) < 32 for char in value))
    return (kind, value) if valid and kind is not None else None


def _identity_key(identity):
    # Case-equivalent provider values are ambiguous even if formats disagree.
    # This key is for duplicate detection only; chosen physical pairs must
    # retain the exact original value AND format.
    return identity[1].casefold() if identity is not None else None


def _public_model(disk):
    model, identity = disk["model"], disk["identity"]
    if model is not None and identity is not None:
        private = identity[1].casefold()
        # Provider model is free-form; never repeat its own private ID.
        if private == model.casefold() or (len(private) >= 8 and private in model.casefold()):
            return None
    return model


def _scope(bus):
    if bus == 8:
        return "Windows 报告的 RAID 设备"
    if bus == 16:
        return "Windows 报告的 Storage Spaces 设备"
    if bus in (14, 15):
        return "Windows 报告的虚拟设备"
    if bus in _REMOTE:
        return "Windows 报告的远程存储设备"
    return "Windows 可见磁盘设备，未独立确认物理成员"


def _read(query, kind):
    rows = query(kind)
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise InventoryUnavailable("invalid_provider_response")
    if len(rows) > MAX_ROWS:
        raise InventoryUnavailable("row_limit")
    return rows


def _disks(rows):
    by_number = {}
    for row in rows:
        number = _int(row.get("Number"), 0, 2**32 - 2)
        size = _int(row.get("Size"), 1, _MAX_BYTES)
        if number is None or size is None or number in by_number:
            raise InventoryUnavailable("storage_disk_ambiguous")
        by_number[number] = {
            "model": _str(row.get("Model")), "size": size, "identity": _id(row),
            "bus": _int(row.get("BusType"), 0, 65535),
            "partition_count": _int(row.get("NumberOfPartitions"), 0, 2**32 - 1),
            "offline": row.get("IsOffline") if type(row.get("IsOffline")) is bool else None,
            "clustered": row.get("IsClustered") if type(row.get("IsClustered")) is bool else None,
        }
    return by_number


def _letter(value):
    if value in (None, "", "\x00"):
        return None
    if type(value) is str and re.fullmatch(r"[A-Za-z]", value):
        return value.upper()
    raise InventoryUnavailable("storage_volume_ambiguous")


def _partitions(rows):
    by_number = {}
    letters = set()
    for row in rows:
        disk = _int(row.get("DiskNumber"), 0, 2**32 - 2)
        partition = _int(row.get("PartitionNumber"), 1, 2**32 - 1)
        size = _int(row.get("Size"), 1, _MAX_BYTES)
        letter = _letter(row.get("DriveLetter"))
        key = (disk, partition)
        if (disk is None or partition is None or size is None or key in by_number
                or letter is not None and letter in letters):
            raise InventoryUnavailable("storage_partition_ambiguous")
        if letter is not None:
            letters.add(letter)
        by_number[key] = (size, letter)
    return by_number


def _volumes(rows):
    by_letter = {}
    for row in rows:
        letter = _letter(row.get("DriveLetter"))
        if letter is None:
            # No claim about unlettered/mounted-folder volumes.
            continue
        size = _int(row.get("Size"), 1, _MAX_BYTES)
        drive_type = _int(row.get("DriveType"), 0, 6)
        if letter in by_letter:
            raise InventoryUnavailable("storage_volume_ambiguous")
        by_letter[letter] = (size, drive_type)
    return by_letter


def _associated(number, disk, partitions, volumes, unique):
    if not unique or disk["offline"] is not False or disk["clustered"] is not False:
        return None
    local = [part for (disk_no, _), part in partitions.items() if disk_no == number]
    if disk["partition_count"] != len(local) or sum(size for size, _ in local) > disk["size"]:
        return None
    entries = []
    for partition_size, letter in local:
        if letter is None:
            continue
        size, kind = volumes.get(letter, (None, None))
        if size is None or kind not in (2, 3) or size > partition_size:
            return None
        entries.append({"drive_letter": letter, "size_bytes": size})
    return sorted(entries, key=lambda row: row["drive_letter"])


def _physical_medium(disk, physical_rows, unique):
    identity = disk["identity"]
    if (disk["bus"] not in _DIRECT_CANDIDATES or not unique or identity is None
            or identity[0] not in _STRONG_ID_FORMATS or disk["model"] is None):
        return None
    # Never map PhysicalDisk.DeviceId to Disk.Number (different namespaces).
    # Require one matching strong UniqueId format/value, exact model, size,
    # direct bus and a complete source row. Model/name alone is insufficient.
    matches = [row for row in physical_rows if _identity_key(_id(row)) == _identity_key(identity)]
    if len(matches) != 1 or _id(matches[0]) != identity:
        return None
    row = matches[0]
    if (_str(row.get("Model")) != disk["model"] or _int(row.get("Size"), 1, _MAX_BYTES) != disk["size"]
            or _int(row.get("BusType"), 0, 65535) != disk["bus"] or row.get("IsPartial") is not False):
        return None
    return _MEDIA.get(_int(row.get("MediaType"), 0, 65535))


def read_storage_inventory(*, query=query_inventory, clock=time.monotonic):
    """Report stable MSFT_Disk objects, or no enhanced results.

    Recheck the complete disk observation after optional media/volume reads.
    Require consistent partition and drive-letter volume observations on both
    sides as well. The bracket is not atomic; no IDs are exposed or persisted.
    A timeout/failure of optional evidence leaves the corresponding field
    unavailable; a disk identity change rejects the enhanced scan entirely.
    """
    deadline = clock() + _SCAN_BUDGET_SECONDS

    def check_deadline():
        if clock() >= deadline:
            raise InventoryUnavailable("storage_scan_timed_out")

    def read(kind):
        check_deadline()
        rows = _read(query, kind)
        # The in-flight bounded call may overrun the aggregate budget; never
        # present such a result (especially a late final bracket) as fresh.
        check_deadline()
        return rows

    try:
        before = _disks(read("storage_disks"))
        if not before:
            return [], "no_instances"
        physical = []
        physical_reason = None
        try:
            if any(disk["bus"] in _DIRECT_CANDIDATES and disk["identity"] for disk in before.values()):
                physical = read("storage_physical")
        except (InventoryUnavailable, OSError, RuntimeError, ValueError, TypeError):
            physical_reason = "physical_media_unverified"

        associated = None
        association_reason = None
        try:
            partitions = _partitions(read("storage_partitions"))
            volumes = _volumes(read("storage_volumes"))
            if (partitions == _partitions(read("storage_partitions"))
                    and volumes == _volumes(read("storage_volumes"))
                    and all(disk_no in before for disk_no, _ in partitions)):
                associated = (partitions, volumes)
            else:
                association_reason = "storage_volume_association_changed"
        except (InventoryUnavailable, OSError, RuntimeError, ValueError, TypeError):
            association_reason = "storage_volume_association_unverified"
        after = _disks(read("storage_disks"))
        if before != after:
            raise InventoryUnavailable("storage_disk_changed")
        identity_counts = Counter(_identity_key(disk["identity"]) for disk in after.values())
        result = []
        for number, disk in sorted(after.items()):
            unique = disk["identity"] is not None and identity_counts[_identity_key(disk["identity"])] == 1
            medium = _physical_medium(disk, physical, unique)
            media_reason = ("array_or_virtual_members_unknown" if disk["bus"] in _ARRAY_VIRTUAL | _REMOTE
                            else physical_reason or "physical_media_unverified")
            entries = _associated(number, disk, *associated, unique) if associated is not None else None
            result.append({
                "model": _public_model(disk), "size": disk["size"], "bus": BUS.get(disk["bus"]),
                "scope": _scope(disk["bus"]), "medium": medium,
                "medium_reason": None if medium is not None else media_reason,
                "lettered_volumes": entries,
                "volume_reason": None if entries is not None else association_reason or "storage_volume_association_unverified",
            })
        check_deadline()
        return result, None
    except InventoryUnavailable as error:
        return [], str(error) if str(error) in _REASONS else "provider_failed"
    except (OSError, RuntimeError, ValueError, TypeError):
        return [], "provider_failed"
