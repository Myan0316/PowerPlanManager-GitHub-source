"""CPU layout uses verified membership, never label or index inference."""

from dataclasses import replace
import struct
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import cpu_architecture as architecture, cpu_set_map
from core.scheduling.cpu_model_catalog import CatalogSnapshot, lookup_cpu_model
from core.scheduling.cpu_topology import _Unavailable

MIB = 1024 * 1024


def _record(kind, body):
    return struct.pack("<II", kind, len(body) + 8) + body


def _mask(numbers):
    return sum(1 << n for n in numbers)


def _affinities(groups):
    return b"".join(struct.pack("<QH6x", _mask(nums), group) for group, nums in groups)


def _processor(kind, groups, *, efficiency=0):
    smt = int(kind == 0 and len(groups[0][1]) > 1)
    return _record(kind, struct.pack("<BB20xH", smt, efficiency, len(groups)) + _affinities(groups))


def _cache(groups, mib=4, *, count=None, level=3):
    return _record(2, struct.pack("<BBHII18xH", level, 8, 64, mib * MIB, 0,
                                  len(groups) if count is None else count) + _affinities(groups))


def _fixture(*cores):
    by_group = {}
    for group, numbers, _ in cores:
        by_group.setdefault(group, []).extend(numbers)
    groups = _record(4, struct.pack("<HH20x", len(by_group), len(by_group))
                     + b"".join(struct.pack("<BB38xQ", 64, len(nums), _mask(nums))
                                for _, nums in sorted(by_group.items())))
    return groups + b"".join(_processor(0, [(group, numbers)], efficiency=efficiency)
                             for group, numbers, efficiency in cores)


def _layout(data, vendor="amd", brand="AMD Ryzen 7 4800H with Radeon Graphics"):
    with patch.object(architecture, "read_cpu_identity", return_value=(vendor, brand)), \
         patch.object(architecture, "_read_windows_records", return_value=data) as read, \
         patch.object(cpu_set_map, "_windows_reader", side_effect=cpu_set_map._Unavailable("api_unavailable")):
        result = architecture.get_cpu_architecture()
    read.assert_called_once_with()
    return result


def _cpu_set(set_id, group, processor, flags=0):
    return struct.pack("<IIIHB4xB12x", 32, 0, set_id, group, processor, flags)


def _observed_inventory(before, after, data):
    with patch.object(architecture, "read_cpu_identity", return_value=("amd", "AMD Ryzen 7 4800H")), \
         patch.object(architecture, "_read_windows_records", side_effect=[before, after]) as read, \
         patch.object(cpu_set_map, "_windows_reader", return_value=lambda: data):
        result = architecture.get_cpu_architecture()
    assert read.call_count == 2
    return result


def _coordinates(rows):
    return {(p["group_id"], p["processor_number"]) for p in rows}


class CpuArchitectureTests(unittest.TestCase):
    def test_renoir_l3_membership_matches_ccx_without_postulating_two_dies(self):
        # Deliberately interleave the two complexes across logical numbers.
        a = (0, 2, 4, 6, 8, 10, 12, 14)
        b = (1, 3, 5, 7, 9, 11, 13, 15)
        topology = _fixture(*[(0, (n, n + 8), 0) for n in range(8)])
        package = _processor(3, [(0, range(16))])
        die = _processor(5, [(0, range(16))])
        left, right = _cache([(0, a)]), _cache([(0, b)])
        res = _layout(topology + package + die + right + left)
        self.assertEqual((res["layout_kind"], res["classification_status"]), ("amd_ccx", "confirmed"))
        self.assertEqual(res["logical_count"], 16)
        self.assertEqual(res["processor_groups"], [0])
        self.assertEqual(res["selection_scope"], "group0")
        self.assertEqual(res["relationships"]["ccx"]["status"], "confirmed")
        self.assertEqual(res["relationships"]["ccd"]["status"], "unknown")
        self.assertEqual(len(res["relationships"]["die"]["sections"]), 1)
        self.assertEqual([sec["short_label"] for sec in res["sections"]], ["CCX 0", "CCX 1"])
        for section, expected in zip(res["sections"], (a, b)):
            self.assertEqual(_coordinates(section["logical_processors"]), {(0, n) for n in expected})
            self.assertEqual([c["processors"][0] for c in section["cores"]], list(expected[:4]))
            self.assertEqual((section["cache_bytes"], section["partition_kind"]), (4 * MIB, "ccx"))
        self.assertEqual(res["snapshot_id"], _layout(topology + die + left + package + right)["snapshot_id"])

    def test_renoir_without_exact_sku_package_or_complete_smt_stays_l3_only(self):
        records = _fixture(*[(0, (2 * n, 2 * n + 1), 0) for n in range(8)])
        package = _processor(3, [(0, range(16))])
        caches = _cache([(0, range(8))]) + _cache([(0, range(8, 16))])
        variants = (
            _layout(records + caches),
            _layout(records + package + caches, brand="AMD Ryzen 7 4800HS with Radeon Graphics"),
            _layout(_fixture(*[(0, (n,), 0) for n in range(8)])
                    + _processor(3, [(0, range(8))])
                    + _cache([(0, range(4))]) + _cache([(0, range(4, 8))])),
        )
        for res in variants:
            with self.subTest(res=res["model_specification"]["status"]):
                self.assertEqual(res["layout_kind"], "l3_domains")
                self.assertEqual(res["relationships"]["ccx"]["status"], "unknown")
                self.assertEqual(res["relationships"]["ccd"]["status"], "unknown")
                self.assertTrue(all(sec["partition_kind"] == "l3_cache" for sec in res["sections"]))
        self.assertFalse(variants[-1]["smt_active"])
        self.assertEqual(variants[-1]["logical_count"], 8)
        self.assertEqual(variants[-1]["model_specification"]["logical_processor_count"], 16)

    def test_split_siblings_duplicate_and_partial_l3_cannot_drop_cores(self):
        base = _fixture((0, (0, 1), 0), (0, (2, 3), 0))
        good_domain = _cache([(0, [0, 1])])
        for records, status in (
            (good_domain, "partial"),
            (good_domain + good_domain + _cache([(0, [2, 3])]), "conflict"),
            (_cache([(0, [0, 2])]) + _cache([(0, [1, 3])]), "conflict"),
            (_cache([(0, [0, 1])]) + _cache([(0, [2, 3, 4])]), "conflict"),
        ):
            with self.subTest(status=status, records=len(records)):
                res = _layout(base + records)
                self.assertEqual(res["layout_kind"], "uniform")
                self.assertEqual(res["relationships"]["l3_cache"]["status"], status)
                self.assertEqual(res["relationships"]["l3_cache"]["sections"], [])
                self.assertEqual(res["sections"][0]["partition_kind"], "physical_core")
                self.assertEqual(_coordinates(res["sections"][0]["logical_processors"]), {(0, n) for n in range(4)})

    def test_dual_ccd_requires_native_die_membership_not_cache_size_or_brand(self):
        brand = "AMD Ryzen 9 9950X3D 16-Core Processor"
        topology = _fixture(*[(0, (2 * i, 2 * i + 1), 0) for i in range(16)])
        package = _processor(3, [(0, range(32))])
        low, high = range(16), range(16, 32)
        # Keep higher cache capacity in the *second* domain to catch index-based guesses.
        caches = _cache([(0, low)], mib=32) + _cache([(0, high)], mib=96)
        unproven = _layout(topology + package + caches, brand=brand)
        self.assertEqual(unproven["layout_kind"], "l3_domains")
        self.assertEqual(unproven["relationships"]["ccd"]["status"], "unknown")
        # A valid but differently partitioned native die inventory isn't sufficient either.
        mismatched = _processor(5, [(0, range(8))]) + _processor(5, [(0, range(8, 32))])
        conflicted = _layout(topology + package + mismatched + caches, brand=brand)
        self.assertEqual(conflicted["layout_kind"], "uniform")
        self.assertEqual(conflicted["relationships"]["l3_cache"]["reason"], "cache_crosses_dies")
        self.assertEqual(conflicted["relationships"]["ccd"]["status"], "unknown")
        dies = _processor(5, [(0, low)]) + _processor(5, [(0, high)])
        confirmed = _layout(topology + package + dies + caches, brand=brand)
        self.assertEqual(confirmed["layout_kind"], "amd_multi_ccd")
        self.assertEqual(confirmed["relationships"]["ccd"]["status"], "confirmed")
        self.assertTrue(confirmed["is_x3d"])  # Model fact, not a region label.
        self.assertEqual([sec["cache_bytes"] for sec in confirmed["sections"]], [32 * MIB, 96 * MIB])
        self.assertNotIn("V-Cache", str(confirmed["sections"]))
        self.assertNotIn("高频", str(confirmed["sections"]))

    def test_ccd_capacities_must_match_catalog_as_an_unordered_multiset(self):
        topology = _fixture(*[(0, (2 * i, 2 * i + 1), 0) for i in range(16)])
        package = _processor(3, [(0, range(32))])
        low, high = range(16), range(16, 32)
        dies = _processor(5, [(0, low)]) + _processor(5, [(0, high)])
        for model, wrong, expected in (
            ("9950X", (16, 48), (32, 32)),
            ("9950X3D", (64, 64), (96, 32)),
        ):
            brand = f"AMD Ryzen 9 {model} 16-Core Processor"
            for capacities, want in ((wrong, "l3_domains"), (expected, "amd_multi_ccd")):
                with self.subTest(model=model, capacities=capacities):
                    caches = _cache([(0, low)], mib=capacities[0]) + _cache([(0, high)], mib=capacities[1])
                    res = _layout(topology + package + dies + caches, brand=brand)
                    self.assertEqual(res["layout_kind"], want)
                    self.assertEqual(res["relationships"]["ccd"]["status"],
                                     "confirmed" if want == "amd_multi_ccd" else "unknown")
                    self.assertEqual([sec["cache_bytes"] for sec in res["sections"]],
                                     [size * MIB for size in capacities])

    def test_l3_domains_crossing_confirmed_packages_or_dies_are_conflicted(self):
        topology = _fixture(*[(0, (2 * i, 2 * i + 1), 0) for i in range(4)])
        low, high = range(4), range(4, 8)
        crossed = (_cache([(0, [0, 1, 4, 5])]) + _cache([(0, [2, 3, 6, 7])]))
        for kind, expected in ((3, "cache_crosses_packages"), (5, "cache_crosses_dies")):
            with self.subTest(kind=kind):
                parents = _processor(kind, [(0, low)]) + _processor(kind, [(0, high)])
                res = _layout(topology + parents + crossed, brand="AMD Unknown Model")
                self.assertEqual(res["classification_status"], "conflict")
                self.assertEqual(res["layout_kind"], "uniform")
                self.assertEqual(res["relationships"]["l3_cache"]["status"], "conflict")
                self.assertEqual(res["relationships"]["l3_cache"]["reason"], expected)
                self.assertEqual(res["relationships"]["l3_cache"]["sections"], [])
                self.assertEqual(_coordinates(res["sections"][0]["logical_processors"]), {(0, n) for n in range(8)})
                self.assertEqual(res["relationships"]["package" if kind == 3 else "die"]["status"], "confirmed")

    def test_multigroup_membership_preserves_overlapping_numbers_and_disables_legacy_selection(self):
        topology = _fixture((0, (0, 63), 0), (1, (0, 63), 0), (1, (1,), 0))
        package = _processor(3, [(1, [0, 1, 63]), (0, [0, 63])])
        shared_cache = _cache([(1, [0, 63]), (0, [0, 63])], mib=32)
        other_cache = _cache([(1, [1])], mib=16)
        res = _layout(topology + shared_cache + package + other_cache, vendor="other", brand="Other processor")
        self.assertEqual(res["model_specification"]["status"], "outside_scope")
        self.assertEqual(res["selection_scope"], "read_only")
        self.assertEqual(res["selection_reason"], "unsupported_processor_group_scope")
        self.assertEqual(res["processor_groups"], [0, 1])
        self.assertEqual(res["logical_count"], 5)
        first, second = res["sections"]
        self.assertEqual(_coordinates(first["logical_processors"]), {(0, 0), (0, 63), (1, 0), (1, 63)})
        self.assertEqual(_coordinates(second["logical_processors"]), {(1, 1)})
        self.assertTrue(all(c["processors"] == [] and c["logical_processors"]
                            for sec in res["sections"] for c in sec["cores"]))

    def test_cache_parser_accepts_single_legacy_affinity_and_rejects_invalid_array(self):
        single = _cache([(0, [0, 1])], count=0)
        multi = _cache([(1, [63]), (0, [0, 1])])
        self.assertEqual(architecture.parse_l3_cache_domains(_cache([(0, [0])], level=1) + single),
                         [(((0, 0), (0, 1)), 4 * MIB)])
        self.assertEqual(architecture.parse_l3_cache_domains(multi), [(((0, 0), (0, 1), (1, 63)), 4 * MIB)])
        for bad in (multi[:-1], multi + b"a", _cache([(0, [2])], count=2),
                    _cache([(0, [2]), (1, [2])], count=0), _cache([(0, [0]), (0, [1])]),
                    _cache([(0, [])])):
            with self.subTest(bad=bad[:20]):
                self.assertEqual(architecture.parse_l3_cache_domains(single + bad), [])

    def test_malformed_l3_keeps_valid_physical_topology(self):
        raw = _fixture((0, (0, 1), 0), (0, (2, 3), 0)) + _cache([(0, [0, 1])], count=2)
        res = _layout(raw)
        self.assertEqual(res["relationships"]["l3_cache"]["status"], "conflict")
        self.assertEqual(res["layout_kind"], "uniform")
        self.assertEqual(res["status"], "available")

    def test_intel_efficiency_classes_do_not_infer_product_core_types(self):
        topology = _fixture(*(
            [(0, (2 * i, 2 * i + 1), 9) for i in range(6)]
            + [(0, (i,), 3) for i in range(12, 20)]
            + [(0, (i,), 1) for i in range(20, 22)]
        ))
        intel = _layout(topology, vendor="intel", brand="Intel(R) Core(TM) Ultra 7 155H")
        self.assertEqual(intel["model_specification"]["core_types"], {"p": 6, "e": 8, "lp_e": 2})
        self.assertEqual(intel["core_type"]["status"], "unknown")
        self.assertEqual(intel["layout_kind"], "efficiency_classes")
        self.assertEqual([s["efficiency_class"] for s in intel["sections"]], [9, 3, 1])
        self.assertTrue(all("效率类别" in s["short_label"] for s in intel["sections"]))
        unknown = _layout(topology, vendor="unknown", brand="Intel(R) Core(TM) Ultra 7 155H")
        self.assertEqual(unknown["vendor"], "unknown")
        self.assertEqual(unknown["layout_kind"], "uniform")
        self.assertEqual(unknown["core_type"]["status"], "unknown")

    def test_catalog_scope_and_non_smt_example(self):
        self.assertEqual(lookup_cpu_model("intel", "12th Gen Intel(R) Core(TM) i7-12700H")["core_types"],
                         {"p": 6, "e": 8})
        self.assertEqual(lookup_cpu_model("amd", "AMD Ryzen™ 7 4800H")["sku"], "Ryzen 7 4800H")
        self.assertEqual(lookup_cpu_model("intel", "Intel Core Ultra 7 258V Laptop")["status"], "unknown_model")
        topology = _fixture(*[(0, (i,), i // 4) for i in range(8)])
        res = _layout(topology, vendor="intel", brand="Intel(R) Core(TM) Ultra 7 258V")
        self.assertEqual(res["model_specification"]["core_types"], {"p": 4, "lp_e": 4})
        self.assertFalse(res["smt_active"])
        self.assertEqual(res["core_type"]["status"], "unknown")

    def test_cpu_set_inventory_covers_actual_group_coordinates_without_eligibility(self):
        raw = _fixture((0, (0, 63), 0), (1, (0,), 0))
        data = _cpu_set(17, 1, 0, 0x02) + _cpu_set(99, 0, 63, 0x08) + _cpu_set(42, 0, 0, 0x05)
        res = _observed_inventory(raw, raw, data)
        inventory = res["cpu_sets"]
        self.assertEqual(inventory["status"], "available")
        self.assertEqual(inventory["source"], cpu_set_map.SOURCE)
        self.assertEqual(inventory["target_availability"], "unknown")
        self.assertEqual(inventory["state_scope"], "system_no_target")
        self.assertEqual(inventory["rows"], [
            {"cpu_set_id": 42, "group_id": 0, "processor_number": 0,
             "parked": True, "allocated": False, "real_time": False},
            {"cpu_set_id": 99, "group_id": 0, "processor_number": 63,
             "parked": False, "allocated": False, "real_time": True},
            {"cpu_set_id": 17, "group_id": 1, "processor_number": 0,
             "parked": False, "allocated": True, "real_time": False},
        ])
        self.assertEqual(res["selection_scope"], "read_only")
        self.assertEqual(res["cpuid"]["status"], "unknown")

    def test_structure_version_tracks_mapping_but_not_transient_cpu_set_flags(self):
        raw = _fixture((0, (0, 1), 0))
        plain = _observed_inventory(raw, raw, _cpu_set(7, 0, 0) + _cpu_set(3, 0, 1))
        parked = _observed_inventory(raw, raw, _cpu_set(7, 0, 0, 1) + _cpu_set(3, 0, 1))
        changed = _observed_inventory(raw, raw, _cpu_set(8, 0, 0) + _cpu_set(3, 0, 1))
        self.assertEqual(plain["snapshot_id"], parked["snapshot_id"])
        self.assertNotEqual(plain["cpu_set_observation_id"], parked["cpu_set_observation_id"])
        self.assertNotEqual(plain["snapshot_id"], changed["snapshot_id"])

    def test_cpu_set_mismatch_and_full_topology_change_discard_all_mapping_and_legacy_selection(self):
        raw = _fixture((0, (0, 1), 0), (0, (2, 3), 0))
        changed_core = _fixture((0, (0, 2), 0), (0, (1, 3), 0))
        changed_domain = raw + _cache([(0, [0, 1])]) + _cache([(0, [2, 3])])
        data = b"".join(_cpu_set(100 + i, 0, i) for i in range(4))
        for after, records, reason in (
            (raw, data[:-32], "cpu_set_topology_mismatch"),
            (changed_core, data, "topology_changed"),
            (changed_domain, data, "topology_changed"),
            (b"", data, "topology_unavailable"),
        ):
            with self.subTest(reason=reason):
                res = _observed_inventory(raw, after, records)
                self.assertEqual(res["cpu_sets"]["reason"], reason)
                self.assertEqual(res["cpu_sets"]["rows"], [])
                self.assertEqual(res["selection_scope"], "read_only")
                self.assertEqual(res["selection_reason"], reason)
                self.assertTrue(all(not core["processors"] for sec in res["sections"] for core in sec["cores"]))

    def test_native_unavailability_is_read_only_and_does_not_retry(self):
        with patch.object(architecture, "_read_windows_records", side_effect=_Unavailable("native_query_failed")) as read:
            res = architecture.get_cpu_architecture()
        read.assert_called_once_with()
        self.assertEqual((res["status"], res["reason"]), ("unavailable", "native_query_failed"))
        self.assertEqual(res["selection_scope"], "read_only")
        self.assertEqual(res["sections"], [])
        self.assertIsNone(res["snapshot_id"])


    def test_private_paired_topology_is_same_latest_bracket_on_change(self):
        before = _fixture((0, (0, 1), 0), (0, (2, 3), 0))
        after = _fixture((0, (0, 2), 0), (0, (1, 3), 0))
        data = b"".join(_cpu_set(100 + i, 0, i) for i in range(4))
        with patch.object(architecture, "_read_windows_records", side_effect=[before, after]), \
                patch.object(architecture, "read_cpu_identity", return_value=("unknown", "")), \
                patch.object(architecture.cpu_set_map, "_windows_reader", return_value=lambda: data):
            projection, paired = architecture._get_cpu_architecture_with_topology()
        self.assertEqual(projection["selection_scope"], "read_only")
        self.assertEqual(paired, architecture.get_cpu_topology(read_records=lambda: after))


    def test_paired_projection_preserves_optional_catalog_and_invalidates_catalog_drift(self):
        raw = _fixture((0, (0, 1), 0), (0, (2, 3), 0))
        data = b"".join(_cpu_set(100 + i, 0, i) for i in range(4))
        store = Mock()
        old = CatalogSnapshot(version="fixture-old")
        new = replace(old, version="fixture-new", models=(
            replace(old.models[0], architecture="fixture-new-spec"), *old.models[1:]))
        with patch.object(architecture, "_read_windows_records", return_value=raw), \
                patch.object(architecture, "read_cpu_identity", return_value=("amd", "AMD Ryzen 7 4800H")), \
                patch.object(architecture.cpu_set_map, "_windows_reader", return_value=lambda: data):
            store.load.return_value = (old, None)
            projection, paired = architecture._get_cpu_architecture_with_topology(catalog_store=store)
            public = architecture.get_cpu_architecture(catalog_store=store)
            self.assertEqual(public, projection)
            self.assertEqual(projection["catalog_version"], "fixture-old")
            self.assertEqual(projection["model_specification"]["architecture"], old.models[0].architecture)
            self.assertEqual(paired, architecture.get_cpu_topology(read_records=lambda: raw))
            store.load.side_effect = [(old, None), (new, None)]
            changed, latest = architecture._get_cpu_architecture_with_topology(catalog_store=store)
        self.assertEqual(changed["catalog_version"], "fixture-new")
        self.assertEqual(changed["model_specification"]["architecture"], "fixture-new-spec")
        self.assertEqual(changed["selection_scope"], "read_only")
        self.assertNotEqual(changed["snapshot_id"], projection["snapshot_id"])
        self.assertEqual(latest, paired)


if __name__ == "__main__":
    unittest.main()
