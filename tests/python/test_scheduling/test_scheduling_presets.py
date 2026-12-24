from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import support
from core.scheduling.scheduling_presets import PresetUnavailable, SchedulingPresetStore
from desktop.scheduling.local_scheduling_presets import SchedulingPresets


class SchedulingPresetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SchedulingPresetStore(Path(self.temp.name) / "PowerPlanManager")
        self.visible = True
        self.evidence = {"status": "available", "topology": "a" * 64,
                         "app": "editor.exe", "allowed": [0, 3], "priority": "normal"}
        inspector = SimpleNamespace(observe_scheduling_preset_target=Mock(side_effect=lambda *_a, **_kw: self.evidence))
        self.confirm = Mock(return_value=True)
        self.session = SchedulingPresets(SimpleNamespace(
            _priority_view_gate=lambda: ("local-epoch", lambda: self.visible),
            _exclusive=nullcontext, _desktop_visibility_lock=Lock(),
            _priority_inspector=inspector, _native_rule_session_confirmation=self.confirm),
            store=lambda: self.store, ordinary=lambda: True)

    def request(self):
        snapshot = self.session.target("view", 2)
        self.assertNotIn("topology", snapshot)
        return {"id": None, "name": "专注", "processors": [3], "kind": "affinity", "snapshot": snapshot["snapshot"]}

    def test_create_review_edit_and_delete_explicit_local_choice(self):
        first = self.session.save("view", 2, "empty", self.request())
        initial = self.session.list()
        row = initial["items"][0]
        self.assertEqual(initial["revision"], first["revision"])
        self.assertEqual((row["app"], row["processors"]), ("editor.exe", [3]))
        self.assertNotIn("topology", row)
        review = self.session.review("view", 2, row["id"], first["revision"])
        self.assertEqual((review["status"], review["selection"]), ("reviewed", "manual_only"))
        proof = {"id": row["id"], "revision": first["revision"]}
        self.assertEqual(self.session.affinity_source("view", 2, [0, 3], [0], proof), "a" * 64)
        with self.assertRaisesRegex(PresetUnavailable, "target_changed"):
            self.session.affinity_source("view", 2, [3], [3], proof)
        update = {**self.request(), "id": row["id"], "kind": "priority", "processors": []}
        edited = self.session.save("view", 2, first["revision"], update)
        self.assertEqual(self.session.list()["items"][0], {**row, "kind": "priority", "processors": []})
        with self.assertRaisesRegex(PresetUnavailable, "changed"):
            self.session.affinity_source("view", 2, [0, 3], [3], proof)
        with self.assertRaisesRegex(PresetUnavailable, "changed"):
            self.session.remove(row["id"], first["revision"])
        self.confirm.assert_not_called()
        self.assertEqual(self.session.remove(row["id"], edited["revision"])["status"], "saved")
        self.confirm.assert_called_once()
        self.assertEqual(self.session.list()["items"], [])

    def test_same_numbered_but_changed_topology_and_wrong_program_are_rejected(self):
        request = self.request()
        self.evidence["topology"] = "b" * 64  # Identical displayed processor numbers are not enough.
        with self.assertRaisesRegex(PresetUnavailable, "target_changed"):
            self.session.save("view", 2, "empty", request)
        self.assertFalse(self.store.path.exists())
        result = self.session.save("view", 2, "empty", self.request())
        identifier = self.session.list()["items"][0]["id"]
        self.evidence["app"] = "another.exe"
        with self.assertRaisesRegex(PresetUnavailable, "target_changed"):
            self.session.review("view", 2, identifier, result["revision"])
        self.evidence["app"] = "editor.exe"
        self.evidence["allowed"] = [0]
        with self.assertRaisesRegex(PresetUnavailable, "incompatible"):
            self.session.review("view", 2, identifier, result["revision"])

    def test_visibility_change_during_native_delete_prompt_preserves_bytes(self):
        result = self.session.save("view", 2, "empty", self.request())
        identifier = self.session.list()["items"][0]["id"]
        old = self.store.path.read_bytes()

        def native_confirmation(*args):
            self.visible = False
            return True

        self.confirm.side_effect = native_confirmation
        with self.assertRaisesRegex(PresetUnavailable, "unavailable"):
            self.session.remove(identifier, result["revision"])
        self.assertEqual(self.store.path.read_bytes(), old)
