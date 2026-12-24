import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import cpu_set_map, process_default_cpu_sets as defaults


def mapping(*rows):
    return {"status": "available", "source": cpu_set_map.SOURCE, "schema_version": 1, "reason": None,
            "scope": "system_home_processor_snapshot",
            "rows": [{"cpu_set_id": key, "group_id": group, "processor_number": index}
                     for key, group, index in rows]}


class ProcessDefaultCpuSetsTests(unittest.TestCase):
    def test_current_defaults_of_exact_handle_accept_reordering_and_same_index_in_two_groups(self):
        first = mapping((18, 1, 4), (2, 0, 4), (33, 0, 7))
        second = mapping((33, 0, 7), (2, 0, 4), (18, 1, 4))
        trace = []
        ids = iter(((18, 2), (2, 18)))
        maps = iter((first, second))

        def read_ids(handle):
            trace.append(handle)
            return next(ids)

        def read_map():
            trace.append("map")
            return next(maps)

        self.assertEqual(defaults.observe_defaults(99, read_ids=read_ids, read_mapping=read_map),
                         {"status": "available", "selection": "selected",
                          "coordinates": [{"group_id": 0, "processor_number": 4},
                                          {"group_id": 1, "processor_number": 4}]})
        self.assertEqual(trace, [99, "map", "map", 99])

    def test_empty_is_only_reported_from_two_explicit_empty_successes(self):
        no_map = Mock()
        for observations, wanted in (
                ([(), ()], {"status": "available", "selection": "unselected", "coordinates": []}),
                ([(), (1,)], {"status": "unavailable"}),
                ([(), OSError("do not expose a native message")], {"status": "unavailable"}),
                ([[]], {"status": "unavailable"})):
            read_ids = Mock(side_effect=observations)
            self.assertEqual(defaults.observe_defaults(99, read_ids=read_ids, read_mapping=no_map), wanted)
        no_map.assert_not_called()

    def test_id_change_repetition_unknown_mapping_or_any_map_drift_is_unavailable(self):
        one = mapping((1, 0, 1), (2, 0, 2))
        for ids1, ids2, maps in (
                ((1,), (2,), [one, one]),
                ((1,), (), [one, one]),
                ((1, 1), (1,), [one, one]),
                ((True,), (1,), [one, one]),
                ((99,), (99,), [one, one]),
                ((1,), (1,), [one, mapping((1, 0, 1), (2, 1, 2))]),
                ((1,), (1,), [one, mapping((1, 0, 2), (2, 0, 1))]),
                ((1,), (1,), [mapping((1, 0, 1), (2, 0, 1))]),
                ((1,), (1,), [one, {"status": "unavailable"}]),
                ((1,), (1,), [one, OSError("mapping not available")])):
            with self.subTest(ids1=ids1, ids2=ids2, maps=maps):
                self.assertEqual(defaults.observe_defaults(99, read_ids=Mock(side_effect=[ids1, ids2]),
                                 read_mapping=Mock(side_effect=maps)), {"status": "unavailable"})

    def test_only_native_bounded_read_fills_uint32_buffer(self):
        for ok, reported, wanted in ((1, 2, (123, 456)), (1, 0, ()), (0, 0, None),
                                     (0, 4097, None), (1, 4097, None), (1, None, None)):
            with self.subTest(ok=ok, count=reported):
                def native(handle, buffer, capacity, count):
                    self.assertEqual((handle, capacity, len(buffer)), (77, 4096, 4096))
                    buffer[0], buffer[1] = 123, 456
                    if reported is not None:
                        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32)).contents.value = reported
                    return ok

                export = Mock(side_effect=native)
                with patch.object(defaults, "os", SimpleNamespace(name="nt")), patch.object(
                        ctypes, "WinDLL", return_value=SimpleNamespace(GetProcessDefaultCpuSets=export), create=True):
                    reader = defaults._windows_reader()
                    if wanted is None:
                        with self.assertRaises(OSError):
                            reader(77)
                    else:
                        self.assertEqual(reader(77), wanted)
                self.assertEqual(export.call_count, 1)

    def test_platform_or_missing_native_export_never_claims_empty(self):
        with patch.object(defaults, "os", SimpleNamespace(name="posix")):
            self.assertEqual(defaults.observe_defaults(77), {"status": "unavailable"})
        with patch.object(defaults, "os", SimpleNamespace(name="nt")), patch.object(
                ctypes, "WinDLL", return_value=SimpleNamespace(), create=True):
            self.assertEqual(defaults.observe_defaults(77), {"status": "unavailable"})
