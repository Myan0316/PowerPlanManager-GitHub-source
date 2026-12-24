import copy
import unittest
from unittest.mock import Mock

import support
from core.scheduling.cpu_selection_preview import preview_cpu_coordinates


def snapshot():
    return {
        "schema_version": 1, "source": "windows.get_logical_processor_information_ex", "status": "available",
        "reason": None, "physical_core_count": 2, "logical_processor_count": 2, "smt_active": False,
        "groups": [{"group_id": g, "logical_processor_count": 1, "processor_numbers": [0]} for g in range(2)],
        "cores": [{"core_index": g, "efficiency_class": 0, "smt": False,
                   "logical_processors": [{"group_id": g, "processor_number": 0}]} for g in range(2)],
        "ccd": {"status": "unknown", "reason": "not_proven"},
        "core_type": {"status": "unknown", "reason": "not_proven"},
    }


class CpuSelectionPreviewTests(unittest.TestCase):
    def test_rechecks_exact_two_group_coordinates_with_no_write_ticket(self):
        read = Mock(return_value=snapshot())
        shown = snapshot()
        self.assertEqual(preview_cpu_coordinates(shown, [[0, 0], [1, 0]], read=read),
                         {"status": "verified", "reason": None, "count": 2})
        read.assert_called_once_with()
        self.assertEqual(shown, snapshot())

    def test_invalid_input_has_no_reads_and_inactive_coordinate_is_rejected(self):
        read = Mock(return_value=snapshot())
        for selection in ([], [[0, 0]] * 4097, [[0, 0], [0, 0]], [[0, 64]], [[-1, 0]],
                          [[0, "0"]], [[True, 0]], [[0, 0, 42]], {"pid": 42, "selected": [[0, 0]]}):
            self.assertEqual(preview_cpu_coordinates(snapshot(), selection, read=read)["reason"], "invalid_selection")
        read.assert_not_called()
        self.assertEqual(preview_cpu_coordinates(snapshot(), [[0, 1]], read=read)["reason"], "invalid_selection")
        read.assert_called_once_with()

    def test_keeps_selected_coordinates_but_fails_when_other_core_view_changes(self):
        shown = snapshot()
        for update in (
            lambda s: s["cores"].reverse(),  # mapping to displayed core indices changed
            lambda s: s["groups"][1]["processor_numbers"].append(1),
            lambda s: s["cores"][1]["logical_processors"][0].update(group_id=0),
            lambda s: s["cores"][1].update(efficiency_class=5),
            lambda s: s.update(smt_active=0),  # bool must not compare equal to 0
        ):
            fresh = copy.deepcopy(shown)
            update(fresh)
            self.assertEqual(preview_cpu_coordinates(shown, [[0, 0]], read=lambda: fresh),
                             {"status": "unverified", "reason": "topology_changed"})
        self.assertEqual(preview_cpu_coordinates(shown, [[0, 0]], read=lambda: {"status": "unavailable"}),
                         {"status": "unverified", "reason": "topology_unavailable"})


if __name__ == "__main__":
    unittest.main()
