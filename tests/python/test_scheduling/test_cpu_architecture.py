import struct
import unittest

from core.scheduling.cpu_architecture import (
    classify_cpu_architecture,
    parse_l3_cache_domains,
)


def _topo(cores, logical_count):
    return {
        "status": "available",
        "physical_core_count": len(cores),
        "logical_processor_count": logical_count,
        "smt_active": any(c["smt"] for c in cores),
        "cores": cores,
    }


def _core(idx, lps, eff=0):
    return {
        "core_index": idx,
        "smt": len(lps) > 1,
        "efficiency_class": eff,
        "logical_processors": [{"group_id": 0, "processor_number": lp} for lp in lps],
    }


class CpuArchitectureTests(unittest.TestCase):
    def test_intel_hybrid_p_and_e_cores(self):
        cores = [
            _core(0, [0, 1], eff=1),
            _core(1, [2, 3], eff=1),
            _core(2, [4], eff=0),
            _core(3, [5], eff=0),
        ]
        res = classify_cpu_architecture(
            _topo(cores, 6),
            vendor="intel",
            brand="Intel(R) Core(TM) i7-14700K",
        )
        self.assertEqual(res["vendor"], "intel")
        self.assertEqual(res["layout_kind"], "intel_hybrid")
        self.assertFalse(res["is_x3d"])
        self.assertEqual(len(res["sections"]), 2)
        self.assertEqual(res["sections"][0]["id"], "pcore")
        self.assertEqual(len(res["sections"][0]["cores"]), 2)
        self.assertEqual(res["sections"][1]["id"], "ecore")
        self.assertEqual(len(res["sections"][1]["cores"]), 2)

    def test_amd_x3d_multi_ccd_distinction(self):
        cores = [_core(i, [2 * i, 2 * i + 1], eff=0) for i in range(16)]
        l3_domains = [
            (0, tuple(range(0, 16))),
            (0, tuple(range(16, 32))),
        ]
        res = classify_cpu_architecture(
            _topo(cores, 32),
            vendor="amd",
            brand="AMD Ryzen 9 7950X3D 16-Core Processor",
            l3_domains=l3_domains,
        )
        self.assertEqual(res["vendor"], "amd")
        self.assertEqual(res["layout_kind"], "amd_multi_ccd")
        self.assertTrue(res["is_x3d"])
        self.assertEqual(len(res["sections"]), 2)
        self.assertEqual(res["sections"][0]["id"], "ccd0")
        self.assertIn("3D V-Cache", res["sections"][0]["label"])
        self.assertEqual(res["sections"][1]["id"], "ccd1")
        self.assertIn("高频", res["sections"][1]["label"])

    def test_uniform_amd_single_ccd(self):
        cores = [_core(i, [2 * i, 2 * i + 1], eff=0) for i in range(8)]
        res = classify_cpu_architecture(
            _topo(cores, 16),
            vendor="amd",
            brand="AMD Ryzen 7 7800X3D 8-Core Processor",
            l3_domains=[(0, tuple(range(0, 16)))],
        )
        self.assertEqual(res["layout_kind"], "uniform")
        self.assertTrue(res["is_x3d"])
        self.assertEqual(len(res["sections"]), 1)
        self.assertIn("3D V-Cache", res["sections"][0]["label"])

    def test_amd_x3d_asymmetric_l3_vcache_detection(self):
        cores = [_core(i, [2 * i, 2 * i + 1], eff=0) for i in range(16)]
        l3_domains = [
            (0, tuple(range(0, 16)), 96 * 1024 * 1024),
            (0, tuple(range(16, 32)), 32 * 1024 * 1024),
        ]
        res = classify_cpu_architecture(
            _topo(cores, 32),
            vendor="amd",
            brand="AMD Ryzen 9 9950X3D 16-Core Processor",
            l3_domains=l3_domains,
        )
        self.assertEqual(res["layout_kind"], "amd_multi_ccd")
        self.assertTrue(res["is_x3d"])
        self.assertIn("3D V-Cache", res["sections"][0]["label"])
        self.assertIn("96MB L3", res["sections"][0]["label"])
        self.assertIn("32MB L3", res["sections"][1]["label"])

    def test_parse_l3_cache_domains(self):
        # Build 64-bit Windows 56-byte RelationCache (2) records:
        # Level @ +8, CacheSize @ +12, GroupCount @ +38, Mask @ +40, Group @ +48
        def cache_rec(level, mask, cache_bytes=32 * 1024 * 1024, group_id=0):
            buf = bytearray(56)
            struct.pack_into("<II", buf, 0, 2, 56)
            buf[8] = level
            struct.pack_into("<I", buf, 12, cache_bytes)
            struct.pack_into("<H", buf, 38, 1)
            struct.pack_into("<QH", buf, 40, mask, group_id)
            return bytes(buf)

        raw = cache_rec(1, 0x3, 32768) + cache_rec(3, 0x00FF) + cache_rec(3, 0xFF00)
        domains = parse_l3_cache_domains(raw)
        self.assertEqual(
            domains,
            [
                (0, tuple(range(0, 8)), 32 * 1024 * 1024),
                (0, tuple(range(8, 16)), 32 * 1024 * 1024),
            ],
        )


if __name__ == "__main__":
    unittest.main()
