"""Portable local-storage fixtures; no native query or disk writes."""

import json
import unittest
from copy import deepcopy

import support
from core.monitoring import hardware_inventory as inventory, storage_inventory as storage
from core.monitoring.hardware_inventory_windows import _script, InventoryUnavailable

GIB = 1024**3


def disk(number=0, bus=17, *, identity="private-disk-unique", model="Test Drive", size=200*GIB, partitions=2):
    return {"Number": number, "Model": model, "Size": size, "BusType":bus, "NumberOfPartitions": partitions,
            "IsOffline":False, "IsClustered":False, "UniqueId":identity, "UniqueIdFormat":8}


def physical(row, *, media=4):
    return {"Model":row["Model"], "Size":row["Size"], "BusType":row["BusType"],
            "UniqueId":row["UniqueId"], "UniqueIdFormat": row["UniqueIdFormat"], "MediaType":media, "IsPartial":False}


def part(disk_no, index, size, letter=None):
    return {"DiskNumber":disk_no, "PartitionNumber":index, "Size":size, "DriveLetter":letter}


def volume(letter, size, drive_type=3):
    return {"DriveLetter":letter, "Size":size, "DriveType":drive_type}


class StorageInventoryTests(unittest.TestCase):
    def test_fixed_query_namespace_and_properties_do_not_read_raw_paths_or_serials(self):
        for kind, klass in (
            ("storage_disks", "MSFT_Disk"), ("storage_partitions", "MSFT_Partition"),
            ("storage_volumes", "MSFT_Volume"), ("storage_physical", "MSFT_PhysicalDisk"),
        ):
            script = _script(kind)
            self.assertIn(r"-Namespace root\Microsoft\Windows\Storage -ClassName " + klass, script)
            for forbidden in ("SerialNumber", "AccessPaths", "FileSystemLabel", "ObjectId", "DeviceId"):
                self.assertNotIn(forbidden, script)
        self.assertIn("[string]$_.DriveLetter", _script("storage_partitions"))

    def test_verified_same_object_disk_bus_media_and_lettered_volume(self):
        row = disk()
        results = {
            "storage_disks":[row], "storage_physical":[physical(row)],
            "storage_partitions":[part(0, 1, 1*GIB), part(0, 2, 198*GIB, "c")],
            "storage_volumes":[volume("C", 197*GIB), volume("Z", 1*GIB, drive_type=4)],
        }
        seen = []
        def query(kind):
            seen.append(kind)
            return deepcopy(results[kind])
        result, reason = storage.read_storage_inventory(query=query)
        self.assertIsNone(reason)
        self.assertEqual(seen, ["storage_disks","storage_physical","storage_partitions","storage_volumes",
                                "storage_partitions","storage_volumes","storage_disks"])
        self.assertEqual((result[0]["bus"], result[0]["medium"]), ("NVMe", "SSD"))
        self.assertEqual(result[0]["lettered_volumes"], [{"drive_letter":"C","size_bytes":197*GIB}])
        self.assertNotIn(row["UniqueId"], json.dumps(result))

    def test_array_virtual_and_remote_never_infer_underlying_media(self):
        for bus, expected in ((8,"RAID"), (14,"Virtual (system reserved)"), (15,"File-backed virtual"),
                              (16,"Storage Spaces"), (9,"iSCSI")):
            with self.subTest(bus=bus):
                row = disk(bus=bus, partitions=1)
                def query(kind):
                    if kind == "storage_physical":
                        raise AssertionError("do not probe physical members")
                    return {"storage_disks":[row], "storage_partitions":[part(0,1,GIB,"C")],
                            "storage_volumes":[volume("C",GIB)]}[kind]
                observed, reason = storage.read_storage_inventory(query=query)
                self.assertIsNone(reason)
                self.assertEqual(observed[0]["bus"], expected)
                self.assertIsNone(observed[0]["medium"])
                self.assertEqual(observed[0]["medium_reason"], "array_or_virtual_members_unknown")
                self.assertEqual(observed[0]["lettered_volumes"], [{"drive_letter":"C","size_bytes":GIB}])

    def test_no_guess_from_ambiguous_identifier_or_volume_association(self):
        row = disk(partitions=1)
        baseline = {"storage_disks":[row], "storage_physical":[physical(row)],
                    "storage_partitions":[part(0,1,GIB,"C")], "storage_volumes":[volume("C",GIB)]}
        for changed, medium, associated in (
            ({"storage_physical":[physical(row)|{"UniqueId":"different"}]}, None, [{"drive_letter":"C","size_bytes":GIB}]),
            ({"storage_physical":[physical(row),physical(row)]}, None, [{"drive_letter":"C","size_bytes":GIB}]),
            ({"storage_physical":[physical(row)|{"IsPartial":True}]}, None, [{"drive_letter":"C","size_bytes":GIB}]),
            ({"storage_volumes":[volume("C",2*GIB)]}, "SSD", None),
            ({"storage_volumes":[volume("C",GIB),volume("C",GIB)]}, "SSD", None),
            ({"storage_partitions":[part(0,1,GIB,"C"),part(0,2,GIB,"D")]}, "SSD", None),
        ):
            with self.subTest(changed=list(changed)):
                results = baseline | changed
                observed, _ = storage.read_storage_inventory(query=lambda kind: results[kind])
                self.assertEqual(observed[0]["medium"], medium)
                self.assertEqual(observed[0]["lettered_volumes"], associated)
        duplicated = disk(1, partitions=0)
        results = baseline | {"storage_disks":[row, duplicated]}
        records, _ = storage.read_storage_inventory(query=lambda kind: results[kind])
        self.assertTrue(all(item["medium"] is None and item["lettered_volumes"] is None for item in records))

    def test_case_equivalent_identifier_duplicates_and_model_cannot_leak_identity(self):
        for fmt in (2, 3):
            with self.subTest(fmt=fmt):
                row = disk(identity="00ABCDEF12345678", partitions=1) | {"UniqueIdFormat":fmt}
                row["Model"] = "Private token: " + row["UniqueId"].lower()
                baseline = {"storage_disks":[row], "storage_physical":[physical(row)],
                            "storage_partitions":[part(0,1,GIB,"C")], "storage_volumes":[volume("C",GIB)]}
                observed, _ = storage.read_storage_inventory(query=lambda kind: baseline[kind])
                self.assertIsNone(observed[0]["model"])
                self.assertEqual(observed[0]["medium"], "SSD")
                self.assertNotIn(row["UniqueId"].lower(), json.dumps(observed).lower())
                for physical_rows in (
                    [physical(row), physical(row)|{"UniqueId":row["UniqueId"].lower()}],
                    [physical(row)|{"UniqueId":row["UniqueId"].lower()}],
                ):
                    results = baseline | {"storage_physical":physical_rows}
                    observed, _ = storage.read_storage_inventory(query=lambda kind: results[kind])
                    self.assertIsNone(observed[0]["medium"])
                duplicate = disk(1, identity=row["UniqueId"].lower(), partitions=0) | {"UniqueIdFormat":fmt}
                results = baseline | {"storage_disks":[row, duplicate]}
                observed, _ = storage.read_storage_inventory(query=lambda kind: results[kind])
                self.assertTrue(all(item["medium"] is None and item["lettered_volumes"] is None for item in observed))

    def test_late_final_disk_bracket_rejects_stale_projection(self):
        row = disk(partitions=1)
        baseline = {"storage_disks":[row], "storage_physical":[physical(row)],
                    "storage_partitions":[part(0,1,GIB,"C")], "storage_volumes":[volume("C",GIB)]}
        now = [0]
        disk_calls = [0]
        def query(kind):
            now[0] += 1
            if kind == "storage_disks":
                disk_calls[0] += 1
                if disk_calls[0] == 2:
                    now[0] = storage._SCAN_BUDGET_SECONDS + 1
            return baseline[kind]
        self.assertEqual(storage.read_storage_inventory(query=query, clock=lambda:now[0]),
                         ([], "storage_scan_timed_out"))
        self.assertEqual(disk_calls[0], 2)

    def test_disk_hotplug_or_volume_remapping_disables_projection(self):
        row = disk(partitions=1)
        calls = {}
        def query(kind):
            calls[kind] = calls.get(kind,0)+1
            if kind=="storage_disks":
                return [row] if calls[kind]==1 else [row|{"UniqueId":"replacement"}]
            return {"storage_physical":[physical(row)], "storage_partitions":[part(0,1,GIB,"C")],
                    "storage_volumes":[volume("C",GIB)]}[kind]
        self.assertEqual(storage.read_storage_inventory(query=query), ([], "storage_disk_changed"))
        calls.clear()
        def changed_volume(kind):
            calls[kind] = calls.get(kind,0)+1
            return {"storage_disks":[row], "storage_physical":[physical(row)],
                    "storage_partitions":[part(0,1,GIB,"C")],
                    "storage_volumes":[volume("C",GIB if calls[kind]==1 else GIB//2)]}[kind]
        observed, _ = storage.read_storage_inventory(query=changed_volume)
        self.assertEqual(observed[0]["medium"], "SSD")
        self.assertIsNone(observed[0]["lettered_volumes"])

    def test_public_share_redacts_drive_letters_and_raw_identity_and_keeps_basic_fallback(self):
        row = disk(partitions=1)
        results = {"storage_disks":[row], "storage_physical":[physical(row)],
                   "storage_partitions":[part(0,1,GIB,"X")], "storage_volumes":[volume("X",GIB)]}
        service = inventory.HardwareInventory(reader=lambda category: inventory.scan_category(category,
            query=lambda kind: results[kind], clock=lambda:10))
        local = service.scan("disks")["categories"][0]["devices"][0]["fields"]
        self.assertEqual(local["associated_volumes"]["volume_entries"], [{"drive_letter":"X","size_bytes":GIB}])
        self.assertEqual(local["actual_bus"]["source"], "windows.storage.MSFT_Disk.BusType")
        self.assertEqual(local["associated_volume_capacity"]["value"], GIB)
        self.assertIsNone(local["health"]["value"])
        self.assertIsNone(local["temperature"]["value"])
        share = service.summary_preview()["categories"][0]["devices"][0]
        self.assertNotIn("associated_volumes", share)
        self.assertEqual(share["associated_volume_count"]["value"], 1)
        self.assertEqual(share["associated_volume_capacity"]["value"], GIB)
        self.assertNotIn(row["UniqueId"], json.dumps(local))
        self.assertNotIn(row["UniqueId"], json.dumps(share))
        self.assertNotIn("X:", json.dumps(share))
        def query(kind):
            if kind=="storage_disks":
                raise InventoryUnavailable("permission_denied")
            return [{"Model":"Legacy disk","Size":GIB,"InterfaceType":"SCSI"}]
        fallback = inventory.scan_category("disks", query=query)
        self.assertEqual(fallback["devices"][0]["fields"]["model"]["value"], "Legacy disk")
        self.assertIsNone(fallback["summary"]["actual_bus"]["value"])
        self.assertEqual(fallback["reason"], "permission_denied")
