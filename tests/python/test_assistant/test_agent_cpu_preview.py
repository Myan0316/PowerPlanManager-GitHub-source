import json
import unittest
from unittest.mock import Mock

import support
from core.assistant.agent_cpu_preview import preview_cpu_policy
from core.scheduling.cpu_topology import get_cpu_topology
from test_scheduling.test_cpu_topology import core, groups


def topology(*, changed=False, multigroup=False):
    if multigroup:
        raw = groups([0, 2], [1]) + core(0, [0, 2]) + core(1, [1])
    else:
        raw = groups([0, 2, 5]) + core(0, [0, 2], 1 if changed else 2) + core(0, [5])
    return get_cpu_topology(read_records=lambda: raw)


def draft(kind="affinity", processors=None):
    return {"schema_version": 1, "kind": kind, "topology": topology(),
            "processors": ([0, 5] if processors is None else processors)}


class AgentCpuPreviewTests(unittest.TestCase):
    def test_supported_proposals_are_topology_only_and_never_mutate(self):
        for kind, processors, priority in (("affinity", [0, 5], None), ("cpu_sets", [2], None),
                                           ("priority", [], "below_normal")):
            with self.subTest(kind=kind):
                evidence = topology()
                original = json.dumps(evidence)
                read = Mock(return_value=evidence)
                result = preview_cpu_policy(json.dumps(draft(kind, processors)), read)
                self.assertEqual(result, {"status": "preview_only", "reason": None, "kind": kind,
                                          "group_id": 0, "processors": processors, "priority": priority,
                                          "local_confirmation": "required", "system_write": False,
                                          "saved": False, "target_checked": False})
                read.assert_called_once_with()
                self.assertEqual(json.dumps(evidence), original)

    def test_invalid_or_private_inputs_never_read_topology(self):
        extra = dict(draft(), pid=100)
        private = draft()
        private["topology"]["cores"][0]["image_path"] = r"C:\Private\game.exe"
        contradictory = draft()
        contradictory["topology"]["cores"][0]["logical_processors"][-1]["processor_number"] = 5
        read = Mock(side_effect=AssertionError("must reject before reading"))
        invalid = [json.dumps(value) for value in (extra, private, contradictory, draft(processors=[True]),
                   draft(processors=[5, 0]), draft(processors=[0, 0]), draft(processors=[64]),
                   draft("priority", [0]), draft("affinity", []), draft("realtime"))]
        invalid += [json.dumps(draft())[:-1] + ', "kind": "affinity"}', "[" * 2000,
                    " " * 16385, json.dumps(draft(processors=[float("nan")]))]
        for raw in invalid:
            with self.subTest(raw=raw[:40]), self.assertRaisesRegex(ValueError, "invalid_cpu_policy_draft"):
                preview_cpu_policy(raw, read)
        read.assert_not_called()

    def test_fresh_change_unavailability_or_inactive_coordinate_blocks(self):
        for current, processors, reason in (
            (topology(changed=True), [5], "topology_changed"),
            (topology(multigroup=True), [5], "topology_unsupported_or_unverified"),
            ({"status": "unavailable"}, [5], "topology_unavailable"),
            (topology(), [1], "processor_not_active"),
        ):
            with self.subTest(reason=reason):
                read = Mock(return_value=current)
                result = preview_cpu_policy(json.dumps(draft(processors=processors)), read)
                read.assert_called_once_with()
                self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
                self.assertEqual(result["processors"], [])
                self.assertIs(result["system_write"], False)
                self.assertIs(result["target_checked"], False)
        result = preview_cpu_policy(json.dumps(draft()), Mock(side_effect=OSError(r"C:\Private")))
        self.assertEqual(result["reason"], "topology_unavailable")
        self.assertNotIn("Private", json.dumps(result))
