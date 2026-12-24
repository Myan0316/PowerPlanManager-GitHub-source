"""Critical native-boundary decisions tested without Windows writes."""

from contextlib import nullcontext
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import support
from core.scheduling import scheduling_preset_file as files
from core.scheduling.scheduling_presets import PresetUnavailable
from desktop.scheduling.scheduling_preset_files import SchedulingPresetFiles
from test_scheduling.test_scheduling_preset_file import record, topology


class SchedulingPresetFileFlowTests(unittest.TestCase):
    def setUp(self):
        self.visible, self.policy = True, False
        self.confirm = Mock(return_value=True)
        self.api = SimpleNamespace(
            _priority_view_gate=lambda: ("epoch", lambda: self.visible),
            _desktop_visibility_lock=Lock(), _exclusive=nullcontext,
            _scheduling_policy_blocks_handoff=lambda: self.policy,
            _native_rule_session_confirmation=self.confirm,
        )
        self.existing = {**record(), "name": "其他预设"}
        self.store = SimpleNamespace(path="checked-store", reviewed=Mock(return_value=(b"original", [self.existing])),
                                     save=Mock(side_effect=self.save), _lock=nullcontext)
        self.portable = files.encode_file(record("cpu_sets"), topology())
        self.ports = SimpleNamespace(choose=Mock(return_value="native-selection"),
                                     read=Mock(side_effect=self.read), write=Mock(side_effect=self.write))
        self.native_topology = Mock(side_effect=topology)
        self.session = SchedulingPresetFiles(self.api, store=lambda: self.store, ordinary=lambda: True,
                                             ports=self.ports, read_topology=self.native_topology,
                                             clock=lambda: 100)
        self.result, self.retained = None, None

    def read(self, path, *, maximum):
        return nullcontext(SimpleNamespace(stamp=(1,),
                           data=self.portable if path == "native-selection" else b"original"))

    def write(self, path, raw, publication):
        self.assertEqual(path, "native-selection")
        with publication():
            self.result = files.parse_file(raw)
        return {"status": "exported"}

    def save(self, before, rows, *, publish_guard):
        self.assertEqual(before, b"original")
        with publish_guard():
            self.retained = rows
        return {"status": "saved", "revision": "2" * 64}

    def test_export_never_changes_store_and_import_appends_new_unbound_row(self):
        result = self.session.export_file(self.existing["id"], "revision")
        self.assertEqual((result["status"], self.result["name"]), ("exported", self.existing["name"]))
        self.store.save.assert_not_called()
        self.confirm.assert_not_called()
        output = self.session.import_file("revision")
        self.assertEqual(output, {"status": "imported", "revision": "2" * 64})
        self.assertEqual(self.retained[0], self.existing)
        entry = self.retained[1]
        self.assertNotEqual(entry["id"], self.existing["id"])
        self.assertNotIn("executable", entry)
        self.assertEqual((entry["name"], entry["kind"], entry["processors"]), ("专注", "cpu_sets", [3]))
        self.assertIn("不会启用自动调度", self.confirm.call_args.args[1])

    def test_policy_blocks_before_picker_and_hidden_confirmation_cannot_publish(self):
        self.policy = True
        with self.assertRaisesRegex(PresetUnavailable, "policy_active"):
            self.session.import_file("revision")
        self.ports.choose.assert_not_called()
        self.policy = False

        def hide(*_):
            self.visible = False
            return True

        self.confirm.side_effect = hide
        with self.assertRaisesRegex(PresetUnavailable, "unavailable"):
            self.session.import_file("revision")
        self.store.save.assert_not_called()

    def test_source_or_native_topology_changed_after_confirmation_never_appends(self):
        def change_source(*_):
            self.portable += b" "
            return True

        self.confirm.side_effect = change_source
        with self.assertRaisesRegex(PresetUnavailable, "changed"):
            self.session.import_file("revision")
        self.assertIsNone(self.retained)
        self.confirm.side_effect = None
        self.native_topology.side_effect = [topology(), topology(7)]
        with self.assertRaisesRegex(PresetUnavailable, "incompatible_topology"):
            self.session.import_file("revision")
        self.assertIsNone(self.retained)
