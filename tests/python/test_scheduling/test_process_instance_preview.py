"""Exact-target preview is read-only, scoped, and stale evidence never grants writes."""
import copy
import ctypes as C
import json
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling import process_metrics as metrics
from core.scheduling.cpu_topology import _response
from core.scheduling.scheduling_presets import topology_key
from desktop.scheduling import process_instance_preview as preview


def topology():
    return _response(groups=[{"group_id": 0, "logical_processor_count": 4, "processor_numbers": [0, 1, 2, 3]}],
                     cores=[{"core_index": n, "smt": False, "efficiency_class": 0,
                             "logical_processors": [{"group_id": 0, "processor_number": n}]}
                            for n in range(4)])


class InstancePreviewTests(unittest.TestCase):
    def setUp(self):
        self.topology = topology()
        self.key = topology_key(self.topology)[0]
        self.version, self.rev = "a" * 32, "b" * 64
        self.now = 100
        self.one = metrics.InstanceObservation(7, 132123456789012345,
            metrics.ApplicationObservation(r"c:\one\same.exe", "private-sid", 2))
        self.two = metrics.InstanceObservation(8, 132123456789012346,
            metrics.ApplicationObservation(r"c:\two\same.exe", "private-sid", 2))
        self.tokens = {("1" * 32, self.version): self.one, ("2" * 32, self.version): self.two}
        self.lookup = Mock(side_effect=lambda token, ver: self.tokens.get((token, ver)))
        self.port = Mock()
        self.port.read.return_value = self.settings()
        self.read_topology = Mock(side_effect=lambda: copy.deepcopy(self.topology))
        self.group_revision = Mock(side_effect=lambda: self.rev)
        self.service = preview.ProcessInstancePreview(
            lookup=self.lookup, native=lambda: self.port, read_topology=self.read_topology,
            group_revision=self.group_revision, clock=lambda: self.now)

    def settings(self, mask=15, ids=(), eligible=None):
        return preview.OriginalSettings(self.key, mask, ((0, 100), (1, 205), (2, 900), (3, 1001)),
            ids, frozenset([100, 205, 900, 1001]) if eligible is None else eligible)

    def ref(self, n):
        return {"operation_token": str(n) * 32, "snapshot_version": self.version}

    def run_preview(self, targets=None, mode="affinity", selected=None, **kw):
        defaults = dict(revision=self.rev, allowed=lambda: True)
        defaults.update(kw)
        return self.service.preview([self.ref(1)] if targets is None else targets, mode,
            [0, 2] if selected is None else selected, self.key, **defaults)

    def test_exact_targets_same_name_frozen_receipt_and_private_fields(self):
        result = self.run_preview([self.ref(2), self.ref(1)])
        self.assertEqual(result["status"], "ready")
        self.assertFalse(result["write_available"])
        self.assertEqual([row["pid"] for row in result["targets"]], [8, 7])
        self.assertEqual(result["targets"][1]["creation_time"], str(self.one.creation))
        self.assertEqual(result["targets"][1]["original"], [0, 1, 2, 3])
        self.assertEqual(result["targets"][0]["requested"], [0, 2])
        encoded = json.dumps(result)
        self.assertNotIn("private-sid", encoded)
        self.assertNotIn(r"c:\\one", encoded)
        self.assertNotIn("1001", encoded)
        self.assertNotIn(result["preview_token"], [self.ref(1)["operation_token"], self.ref(2)["operation_token"]])
        receipt = self.service._receipt(result["preview_token"])
        self.assertEqual(receipt.targets[0].identity, self.two)
        self.assertEqual(receipt.targets[1].identity, self.one)
        self.assertEqual(receipt.target_count, 2)
        self.port.read.assert_any_call(self.one)
        self.port.read.assert_any_call(self.two)
        self.assertEqual(self.port.read.call_count, 2)
        self.now += 20
        self.assertIsNone(self.service._receipt(result["preview_token"]))

    def test_stale_invalid_duplicate_and_unknown_original_never_admitted(self):
        self.port.read.side_effect = OSError("private path")
        result = self.run_preview([self.ref(1), self.ref(3)])
        self.assertEqual(result["status"], "unverified")
        self.assertIsNone(result["preview_token"])
        self.assertEqual([row["reason"] for row in result["targets"]],
                         ["original_unavailable", "instance_unavailable"])
        self.assertIsNone(result["targets"][0]["original"])
        self.assertEqual(self.run_preview([self.ref(1), self.ref(1)])["reason"], "duplicate_target")
        self.tokens[("2" * 32, self.version)] = self.one
        self.assertEqual(self.run_preview([self.ref(1), self.ref(2)])["reason"], "duplicate_target")
        for invalid in ([], [True], [64], [1, 1], [[1, 0]]):
            self.assertEqual(self.run_preview(selected=invalid)["reason"], "invalid_request")
        self.assertEqual(self.run_preview([])["reason"], "invalid_request")
        self.assertEqual(self.run_preview(allowed=lambda: False)["reason"], "local_scope_required")

    def test_soft_unset_is_real_empty_and_unavailable_is_not_fallback(self):
        result = self.run_preview(mode="cpu_sets", selected=[2, 0])
        self.assertEqual(result["targets"][0]["original"], [])
        self.assertEqual(result["targets"][0]["status"], "previewed")
        self.port.read.return_value = self.settings(ids=(100, 900))
        result = self.run_preview(mode="cpu_sets")
        self.assertEqual(result["targets"][0]["status"], "unchanged")
        conflict = self.run_preview()
        self.assertEqual(conflict["targets"][0]["reason"], "other_mode_restriction")
        self.assertIsNone(conflict["preview_token"])
        self.port.read.return_value = self.settings(mask=7)
        result = self.run_preview(mode="cpu_sets")
        self.assertEqual(result["targets"][0]["reason"], "other_mode_restriction")
        self.port.read.return_value = self.settings(eligible=frozenset([100, 205, 1001]))
        result = self.run_preview(mode="cpu_sets")
        self.assertEqual(result["targets"][0]["reason"], "cpu_set_unavailable")
        self.assertIsNone(result["preview_token"])
        self.port.read.return_value = self.settings(mask=3)
        result = self.run_preview()
        self.assertEqual(result["targets"][0]["reason"], "outside_current_affinity")

    def test_individual_skip_shared_revision_topology_and_scope_fence(self):
        result = self.run_preview([self.ref(3), self.ref(2)])
        self.assertEqual(result["status"], "partial")
        receipt = self.service._receipt(result["preview_token"])
        self.assertEqual([target.index for target in receipt.targets], [1])
        self.assertEqual(receipt.target_count, 2)
        self.group_revision.side_effect = [self.rev, "e" * 64]
        self.assertEqual(self.run_preview()["reason"], "group_changed")
        self.group_revision.side_effect = lambda: self.rev
        def change(identity):
            self.topology["cores"][0]["efficiency_class"] = 2
            return self.settings()
        self.port.read.side_effect = change
        self.assertEqual(self.run_preview()["reason"], "topology_changed_or_unavailable")
        self.topology = topology()
        self.port.read.side_effect = lambda identity: self.settings()
        allowed = Mock(side_effect=[True, True, False])
        self.assertEqual(self.run_preview(allowed=allowed)["reason"], "local_scope_required")

    def test_pid_reuse_during_batch_and_cleanup_fence(self):
        def change(identity):
            if identity == self.two:
                self.tokens.pop(("1" * 32, self.version), None)
            return self.settings()
        self.port.read.side_effect = change
        result = self.run_preview([self.ref(1), self.ref(2)])
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["targets"][0]["original"])
        self.assertEqual(self.service._receipt(result["preview_token"]).targets[0].identity, self.two)
        self.port.read.side_effect = preview._CleanupUnconfirmed()
        self.assertEqual(self.run_preview([self.ref(2)])["reason"], "cleanup_unconfirmed")
        self.assertIsNone(self.service._receipt(result["preview_token"]))
        self.assertEqual(self.run_preview([self.ref(2)])["reason"], "cleanup_unconfirmed")

    def test_native_read_uses_same_query_handle_and_closes(self):
        port = object.__new__(preview._Native)
        port._api = Mock()
        port._api.open.return_value = 44
        port._same = Mock(side_effect=[True, True])
        port._affinity, port._read_ids, port._records = Mock(), Mock(), Mock()
        state = preview.sets._State((), 15, self.topology, ((0, 100), (1, 205), (2, 900), (3, 1001)))
        with patch.object(preview.sets, "_snapshot", return_value=(state, frozenset([100, 205, 900, 1001]))) as read:
            self.assertEqual(port.read(self.one), self.settings())
            read.assert_called_once_with(44, port._affinity, preview.cpu_topology.get_cpu_topology,
                                         port._read_ids, port._records)
        port._api.open.assert_called_once_with(metrics.PROCESS_QUERY_AND_WAIT, False, self.one.pid)
        self.assertEqual(port._same.call_count, 2)
        port._api.close.assert_called_once_with(44)
        port._same.side_effect = [False]
        port._api.close.return_value = False
        with self.assertRaises(preview._CleanupUnconfirmed):
            port.read(self.one)


    def test_same_target_uses_metrics_filetime_pointer_type(self):
        port = object.__new__(preview._Native)
        port._api = Mock()
        port._api.pid.return_value = self.one.pid
        port._api.wait.return_value = 0x102
        port._observer = Mock()
        port._observer.valid.return_value = True
        port._observer.target.return_value = self.one.application
        read_handles = []
        created = [self.one.creation]

        @C.CFUNCTYPE(C.c_int32, C.c_void_p, *([C.POINTER(metrics.FILETIME)] * 4))
        def times(handle, creation, exit_time, kernel, user):
            read_handles.append(handle)
            creation.contents.dwHighDateTime = created[0] >> 32
            creation.contents.dwLowDateTime = created[0] & 0xFFFFFFFF
            return 1

        port._api.times = times
        self.assertTrue(port._same(44, self.one))
        self.assertEqual(read_handles, [44, 44])
        port._observer.target.assert_called_once_with(44, self.one.pid, "same.exe")
        # PID reuse with matching name/path does not pass the creation fence.
        created[0] += 1
        self.assertFalse(port._same(44, self.one))
        self.assertEqual(read_handles, [44, 44, 44])
