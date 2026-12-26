"""ABI/identity/field fixtures for desktop read-only display and memory facts."""

import ctypes as C
import json
import unittest

from core.monitoring import display_inventory as d
from core.monitoring import hardware_inventory as inv
from core.monitoring import physical_memory as mem


def fill(array, value):
    raw = value.encode("utf-16-le")
    units = (C.c_uint16 * (len(raw)//2)).from_buffer_copy(raw)
    for index, unit in enumerate(units):
        array[index] = unit


def display_fixture(target_id=4, source_id=5, primary=True):
    p = d.PathInfo()
    p.flags = 1
    p.source.adapter = d.Luid(1,2)
    p.source.id, p.source.mode_index = source_id,0
    p.target.adapter = d.Luid(1,2)
    p.target.id, p.target.mode_index, p.target.available = target_id,1,1
    p.target.technology=5
    p.target.refresh=d.Rational(60000,1001)
    source=d.Mode(kind=1,id=source_id,adapter=d.Luid(1,2))
    source.data.source=d.SourceMode(1920,1080,0,d.Point(0 if primary else 1920,0))
    target=d.Mode(kind=2,id=target_id,adapter=d.Luid(1,2))
    target.data.target.signal.active=d.Region(1920,1080)
    target.data.target.signal.v_sync=d.Rational(60,1)
    n=d.TargetName()
    n.header.kind=2; n.header.size=C.sizeof(d.TargetName); n.header.adapter=d.Luid(1,2); n.header.id=target_id
    n.flags=5; n.technology=5; n.edid_manufacturer=0x1234; n.edid_product=1
    fill(n.friendly,"Example Display")
    fill(n.device_path,r"\\?\DISPLAY#MODEL#SECRET-SERIAL")
    return p,[source,target],n


class DisplayFacts(unittest.TestCase):
    def test_windows_abi_and_active_path_current_timing(self):
        self.assertEqual([C.sizeof(s) for s in (d.PathInfo,d.Mode,d.TargetName,d.DeviceHeader)],
                         [72,64,420,20])
        p,m,n=display_fixture()
        rows=d.project_displays([p],m,{d._key(p.target):n})
        self.assertEqual(rows[0]["current_resolution"],"1920 × 1080")
        self.assertAlmostEqual(rows[0]["current_refresh_rate"],59.94005994)
        self.assertEqual(rows[0]["signal_refresh_rate"],60)
        self.assertIs(rows[0]["primary"],True)
        self.assertIs(rows[0]["edid_identity"],True)
        self.assertEqual(rows[0]["model"],"Example Display")
        self.assertIsNone(rows[0]["physical_size"])
        self.assertNotIn("SECRET",json.dumps(rows))
        value=inv.scan_category("monitors",displays=lambda:rows)
        self.assertEqual(value["status"],"partial")
        self.assertEqual(value["devices"][0]["fields"]["current_resolution"]["value"],"1920 × 1080")
        service=inv.HardwareInventory(reader=lambda category: inv.scan_category(category,displays=lambda:rows))
        service.scan("monitors")
        share=service.summary_preview()["categories"][0]["devices"][0]
        self.assertNotIn("model",share)  # EDID free-form name may carry device-specific text.
        self.assertEqual(share["current_resolution"]["value"],"1920 × 1080")

    def test_unknown_edid_and_wrong_mode_never_guessed(self):
        p,m,n=display_fixture()
        n.flags=1  # no valid EDID association
        p.source.mode_index=1  # wrong mode kind and endpoint
        p.target.refresh=d.Rational(60,0)
        row=d.project_displays([p],m,{d._key(p.target):n})[0]
        self.assertIsNone(row["model"])
        self.assertIsNone(row["edid_identity"])
        self.assertIsNone(row["current_resolution"])
        self.assertIsNone(row["current_refresh_rate"])
        self.assertIsNone(row["primary"])

    def test_duplicate_or_clone_identity_not_used_to_infer_primary(self):
        p,m,n=display_fixture()
        q,m2,n2=display_fixture(target_id=6, source_id=5)
        q.source.mode_index=0; q.target.mode_index=2
        with self.assertRaisesRegex(d.DisplayUnavailable,"display_mapping_unconfirmed"):
            d.project_displays([p,q],m+[m2[1]],{d._key(p.target):n,d._key(q.target):n2})
        fill(n2.device_path,r"\\?\DISPLAY#OTHER#SECOND")
        rows=d.project_displays([p,q],m+[m2[1]],{d._key(p.target):n,d._key(q.target):n2})
        self.assertEqual(len(rows),2)
        self.assertTrue(all(row["primary"] is None for row in rows))

    def test_native_failure_no_invented_size_or_rows(self):
        def unavailable():
            raise d.DisplayUnavailable("permission_denied")
        value=inv.scan_category("monitors",displays=unavailable)
        self.assertEqual(value["reason"],"permission_denied")
        self.assertEqual(value["devices"],[])
        self.assertEqual(value["status"],"unavailable")


class MemoryFacts(unittest.TestCase):
    def test_memory_status_reads_verified_physical_values_and_timestamp(self):
        self.assertEqual(C.sizeof(mem.MemoryStatus),64)
        def fill_status(ptr):
            row=C.cast(ptr,C.POINTER(mem.MemoryStatus)).contents
            row.load,row.total,row.available=43,32*1024**3,18*1024**3
            return 1
        result=mem.read_memory(read=fill_status,clock=lambda:123)
        self.assertEqual(result["utilization"],43)
        self.assertEqual(result["observed_at_ms"],123)
        self.assertEqual(result["available"],18*1024**3)
        value=inv.scan_category("memory",query=lambda _:[],memory=lambda:result)
        self.assertEqual(value["summary"]["os_visible_capacity"]["value"],32*1024**3)
        self.assertEqual(value["summary"]["memory_load_at_scan"]["observed_at_ms"],123)

    def test_unfilled_or_failed_memory_status_unavailable(self):
        for result in (mem.read_memory(read=lambda _:0),mem.read_memory(read=lambda _:1)):
            self.assertEqual(result["status"],"unavailable")
            self.assertIsNone(result["utilization"])
            self.assertIsNone(result["observed_at_ms"])


if __name__=="__main__":
    unittest.main()
