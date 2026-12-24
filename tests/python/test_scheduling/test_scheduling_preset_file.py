"""Portable CPU preset exchange carries behavior, never native application authority."""

import json
import unittest

import support
from core.scheduling import cpu_topology, scheduling_preset_file as files
from core.scheduling.scheduling_presets import PresetUnavailable, topology_key


def topology(first_class=0):
    return cpu_topology._response(
        groups=[{"group_id": 0, "logical_processor_count": 3, "processor_numbers": [0, 1, 3]}],
        cores=[{"core_index": 0, "smt": True, "efficiency_class": first_class,
                "logical_processors": [{"group_id": 0, "processor_number": n} for n in (0, 1)]},
               {"core_index": 1, "smt": False, "efficiency_class": 1,
                "logical_processors": [{"group_id": 0, "processor_number": 3}]}],
    )


def record(kind="affinity", snapshot=None):
    return {"id": "f" * 32, "name": "专注", "app": "editor.exe", "kind": kind,
            "processors": [] if kind == "priority" else [3], "executable": "e" * 64,
            "topology": topology_key(snapshot or topology())[0]}


class PortableSchedulingPresetTests(unittest.TestCase):
    def test_each_kind_exports_only_draft_and_group_zero_coordinates(self):
        native = topology()
        for kind in ("affinity", "cpu_sets", "priority"):
            with self.subTest(kind=kind):
                saved = record(kind, native)
                raw = files.encode_file(saved, native)
                parsed = files.parse_file(raw)
                self.assertEqual((parsed["kind"], parsed["name"], parsed["app"], parsed["processors"]),
                                 (kind, saved["name"], saved["app"], saved["processors"]))
                for private in (saved["id"], saved["executable"], saved["topology"]):
                    self.assertNotIn(private.encode(), raw)
                self.assertEqual(parsed["topology"], {"active_processors": [0, 1, 3], "cores": [
                    {"processors": [0, 1], "efficiency_class": 0},
                    {"processors": [3], "efficiency_class": 1},
                ]})
        with self.assertRaisesRegex(PresetUnavailable, "incompatible_topology"):
            files.encode_file(record(snapshot=native), topology(5))

    def test_invalid_version_duplicate_opaque_authority_and_partial_topology_are_refused(self):
        raw = files.encode_file(record(), topology())
        bad = [
            raw.replace(b'"file_version":1', b'"file_version":1,"file_version":1'),
            raw.replace(b'"file_version":1', b'"file_version":true'),
            raw.replace(b'"processors":[3],"topology"', b'"processors":[0,1,3],"topology"'),
            raw.replace(b'"active_processors":[0,1,3]', b'"active_processors":[0,3]'),
        ]
        base = files.parse_file(raw)
        bad.extend(json.dumps({**base, field: value}, ensure_ascii=False).encode("utf-8") for field, value in (
            ("executable", "e" * 64), ("id", "f" * 32), ("app", r"C:\private\editor.exe"),
            ("processors", [0, True]), ("processors", [4]), ("format", "PowerPlanManager.personal-draft"),
        ))
        for candidate in bad:
            with self.subTest(candidate=candidate), self.assertRaisesRegex(PresetUnavailable, "invalid_file"):
                files.parse_file(candidate)
