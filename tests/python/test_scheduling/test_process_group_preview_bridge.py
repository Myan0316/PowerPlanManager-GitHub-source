"""Read-only bridge freezes exact selected/whole scope and validates current evidence."""
from copy import deepcopy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import support
from core.scheduling.cpu_topology import _response
from core.scheduling.scheduling_presets import topology_key
from core.scheduling.process_metrics import InstanceObservation, ApplicationObservation
from desktop.scheduling.process_group_preview_bridge import ProcessGroupPreviewBridge


class PreviewBridgeTests(unittest.TestCase):
    def setUp(self):
        self.visible = True
        self.now = 100
        self.group, self.revision, self.session = "legacy_group", "a" * 64, "b" * 32
        self.arch = {"status": "available", "snapshot_id": "c" * 64, "selection_scope": "group0"}
        self.raw = _response(groups=[{"group_id": 0, "logical_processor_count": 2, "processor_numbers": [0, 1]}],
                             cores=[{"core_index": n, "smt": False, "efficiency_class": 0,
                                     "logical_processors": [{"group_id": 0, "processor_number": n}]}
                                    for n in (0, 1)])
        app = ApplicationObservation(r"c:\one\same.exe", "private", 2)
        self.one, self.two = InstanceObservation(7, 1001, app), InstanceObservation(8, 1002, app)
        self.version = "d" * 32
        self.ids = {("1" * 32, self.version): self.one, ("2" * 32, self.version): self.two}
        self.sampler, self.store, self.service = Mock(), Mock(), Mock()
        self.sampler._observed_instance.side_effect = lambda t, v: self.ids.get((t, v))
        self.sampler._current_observed_instances.return_value = frozenset((self.one, self.two))
        self.config = {"status": "ready", "revision": self.revision, "session_revision": self.session,
                       "groups": [{"id": self.group}], "members": {"7:1001": self.group, "8:1002": self.group}}
        self.store.load.side_effect = lambda: deepcopy(self.config)
        self.service._receipt.return_value = SimpleNamespace(deadline=self.now + 20)
        self.service.preview.return_value = {"status": "ready", "preview_token": "e" * 32,
                                             "targets": [], "write_available": False}
        self.bridge = ProcessGroupPreviewBridge(
            visible=lambda: self.visible, sampler=lambda: self.sampler, store=lambda: self.store,
            read_architecture=lambda: (deepcopy(self.arch), deepcopy(self.raw)),
            make_preview=lambda **kw: self.service, clock=lambda: self.now)
        self.view = self.bridge.open()["view"]

    def ref(self, n, key):
        return {"operation_token": str(n) * 32, "snapshot_version": self.version, "instance_key": key}

    def request(self, **changes):
        return {"purpose": "whole_group", "group_id": self.group,
                "targets": [self.ref(1, "7:1001"), self.ref(2, "8:1002")],
                "mode": "cpuset", "cores": [1], "snapshot_id": self.arch["snapshot_id"],
                "revision": self.revision, "session_revision": self.session,
                "visible_instance_keys": ["7:1001"], **changes}

    def test_whole_group_includes_hidden_and_uses_server_raw_key(self):
        result = self.bridge.preview(self.view, self.request())
        self.assertEqual((result["target_count"], result["hidden_count"]), (2, 1))
        self.assertFalse(result["write_available"])
        evidence = self.bridge._receipt(self.view, result["preview_token"])
        self.assertEqual(evidence.session_revision, self.session)
        self.assertEqual(evidence.keys, ("7:1001", "8:1002"))
        self.assertEqual(evidence.hidden_count, 1)
        args, kwargs = self.service.preview.call_args
        self.assertEqual(args, ([{"operation_token": "1" * 32, "snapshot_version": self.version},
                                 {"operation_token": "2" * 32, "snapshot_version": self.version}],
                                "cpu_sets", [1], topology_key(self.raw)[0]))
        self.assertNotEqual(args[3], self.arch["snapshot_id"])
        self.assertEqual(kwargs["revision"], self.revision)
        self.assertTrue(kwargs["allowed"]())
        self.store.refresh_members.assert_called_with(self.sampler._current_observed_instances())
        self.service.preview.reset_mock()
        self.assertEqual(self.bridge.preview(self.view, self.request(
            targets=[self.ref(1, "7:1001")]))["reason"], "target_scope_changed")
        self.service.preview.assert_not_called()

    def test_selected_scope_never_expands_and_mismatched_token_rejected(self):
        result = self.bridge.preview(self.view, self.request(purpose="selected",
            targets=[self.ref(1, "7:1001")]))
        self.assertEqual(result["target_count"], 1)
        self.assertEqual(len(self.service.preview.call_args.args[0]), 1)
        result = self.bridge.preview(self.view, self.request(purpose="selected",
            targets=[self.ref(2, "7:1001")]))
        self.assertEqual(result["reason"], "target_scope_changed")
        self.ids.clear()
        # Stale opaque token passes through only as unverified native row.
        self.service.preview.return_value = {"status": "unverified", "preview_token": None,
                                              "targets": [], "write_available": False}
        result = self.bridge.preview(self.view, self.request(purpose="selected",
            targets=[self.ref(1, "7:1001")]))
        self.assertEqual(result["status"], "unverified")

    def test_mandatory_revisions_scope_topology_and_expiry(self):
        for change in ({"session_revision": None}, {"revision": None}, {"targets": []},
                       {"cores": [True]}, {"purpose": "whole_group", "group_id": None}):
            self.assertEqual(self.bridge.preview(self.view, self.request(**change))["reason"],
                             "invalid_request")
        self.assertEqual(self.bridge.preview(self.view, self.request(snapshot_id="f" * 64))["reason"],
                         "topology_changed_or_unavailable")
        self.config["session_revision"] = "f" * 32
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"],
                         "configuration_or_members_changed")
        self.config["session_revision"] = self.session
        self.visible = False
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"], "local_scope_required")
        self.visible = True
        self.now += 60
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"], "local_scope_required")
        self.service.preview.assert_not_called()

    def test_late_scope_or_membership_change_rejects_result_and_stale_close_safe(self):
        old = self.view
        self.view = self.bridge.open()["view"]
        self.bridge.close(old)
        self.assertEqual(self.bridge.preview(self.view, self.request())["status"], "ready")
        def changed(*args, **kwargs):
            self.config["session_revision"] = "f" * 32
            return {"status": "ready", "preview_token": "e" * 32, "targets": []}
        self.service.preview.side_effect = changed
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"],
                         "configuration_or_members_changed")
        self.config["session_revision"] = self.session
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"], "local_scope_required")
        self.view = self.bridge.open()["view"]
        def close_during(*args, **kwargs):
            self.bridge.close()
            self.assertFalse(kwargs["allowed"]())
            return {"status": "ready", "preview_token": "e" * 32, "targets": []}
        self.service.preview.side_effect = close_during
        self.assertEqual(self.bridge.preview(self.view, self.request())["reason"], "local_scope_required")

    def test_private_receipt_fenced_by_route_and_expiry(self):
        token = self.bridge.preview(self.view, self.request())["preview_token"]
        self.assertIsNotNone(self.bridge._receipt(self.view, token))
        self.now += 20
        self.assertIsNone(self.bridge._receipt(self.view, token))
        self.now -= 20
        self.bridge.close(self.view)
        self.assertIsNone(self.bridge._receipt(self.view, token))


    def test_group_change_during_second_topology_read_invalidates_preview(self):
        reads = 0

        def changing_topology():
            nonlocal reads
            reads += 1
            if reads == 2:
                self.config["session_revision"] = "f" * 32
            return deepcopy(self.arch), deepcopy(self.raw)

        self.bridge._read_architecture = changing_topology
        result = self.bridge.preview(self.view, self.request())
        self.assertEqual(reads, 2)
        self.assertEqual(result["reason"], "configuration_or_members_changed")
        self.assertIsNone(result["preview_token"])
        self.assertIsNone(self.bridge._receipt(self.view, "e" * 32))
