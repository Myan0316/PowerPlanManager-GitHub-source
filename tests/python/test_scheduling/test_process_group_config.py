"""Draft configuration integrity, migration, compare revisions and session membership."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import support
from core.scheduling.process_group_config import ProcessGroupStore
from core.scheduling.process_metrics import ApplicationObservation, InstanceObservation


class ProcessGroupConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "process_groups.json"
        self.store = ProcessGroupStore(self.path)

    def create(self, name="测试分组"):
        result = self.store.edit(self.store.load()["revision"], "create", {"name": name})
        self.assertEqual(result["status"], "ready")
        self.assertIs(result["saved"], True)
        return result

    def test_create_rename_scheme_delete_and_empty_reload(self):
        initial = self.store.load()
        self.assertEqual(initial["status"], "missing")
        self.assertEqual(initial["groups"], [])
        self.assertFalse(self.path.exists())
        made = self.create("  Cafe\u0301  ")
        key = made["affected_id"]
        self.assertEqual(made["groups"][0], {
            "id": key, "name": "Café", "mode": "cpuset", "prio": "unchanged", "cores": [],
            "needs_review": True, "topology_snapshot_id": None})
        renamed = self.store.edit(made["revision"], "rename", {"id": key, "name": "日常"})
        stamp = "a"*64
        scheme = self.store.edit(renamed["revision"], "save_scheme", {
            "id": key, "mode": "affinity", "prio": "unchanged", "cores": [65, 1],
            "topology_snapshot_id": stamp})
        self.assertEqual(scheme["groups"][0]["cores"], [1, 65])
        self.assertEqual(scheme["groups"][0]["topology_snapshot_id"], stamp)
        self.assertEqual(self.store.export_config()["config"]["groups"], scheme["groups"])
        deleted = self.store.edit(scheme["revision"], "delete", {"id": key,
                                  "expected_session_revision": scheme["session_revision"]})
        self.assertEqual(deleted["groups"], [])
        loaded = ProcessGroupStore(self.path).load()
        self.assertEqual(loaded["status"], "ready")
        self.assertEqual(loaded["groups"], [])
        self.assertEqual(loaded["revision"], deleted["revision"])

    def test_invalid_name_duplicate_and_lost_updates_preserve_file(self):
        made = self.create("Café")
        before = self.path.read_bytes()
        for name in ("", "所有进程", "ALL", "CAFÉ", "Cafe\u0301", "x"*33, "a\x00b"):
            self.assertEqual(self.store.edit(made["revision"], "create", {"name": name})["status"], "invalid")
        self.assertEqual(self.path.read_bytes(), before)
        other = ProcessGroupStore(self.path).edit(made["revision"], "rename",
                                                  {"id": made["affected_id"], "name": "其他"})
        self.assertEqual(other["status"], "ready")
        self.assertEqual(self.store.edit(made["revision"], "delete", {"id": made["affected_id"],
                                     "expected_session_revision": made["session_revision"]})["status"], "conflict")
        self.assertEqual(self.store.load()["groups"][0]["name"], "其他")
        restored = self.store.edit(other["revision"], "rename", {"id": made["affected_id"], "name": "Café"})
        self.assertNotEqual(restored["revision"], made["revision"])  # ABA does not resurrect stale consent
        self.assertEqual(self.store.edit(made["revision"], "delete", {"id": made["affected_id"],
                                     "expected_session_revision": made["session_revision"]})["status"], "conflict")
        self.assertNotIn("revision_id", self.store.export_config()["config"])

    def test_legacy_migration_preserves_unresolved_names_and_all_core_numbers(self):
        legacy = {"optimizing": True, "assignments": {"same.exe": "g1"}, "groups": [
            {"id": "g1", "name": "旧分组", "mode": "cpuset", "prio": "normal", "cores": [1, 64, 150], "topology_snapshot_id": "b"*64}]}
        raw = json.dumps(legacy).encode()
        self.path.write_bytes(raw)
        loaded = self.store.load()
        self.assertEqual(loaded["legacy_assignments"], {"same.exe": "g1"})
        self.assertEqual(loaded["members"], {})
        self.assertEqual(loaded["groups"][0]["cores"], [1, 64, 150])
        self.assertTrue(loaded["groups"][0]["needs_review"])
        self.assertEqual(loaded["groups"][0]["topology_snapshot_id"], "b"*64)
        self.assertEqual(self.path.read_bytes(), raw)
        deleted = self.store.edit(loaded["revision"], "delete", {"id": "g1",
                                  "expected_session_revision": loaded["session_revision"]})
        self.assertEqual(deleted["legacy_assignments"], {})
        self.assertEqual(json.loads(self.path.read_text())["schema_version"], 2)
        self.assertEqual(self.store.load()["groups"], [])

    def test_malformed_or_oversized_existing_data_not_replaced(self):
        for raw in (b"{", b'{"groups":[],"groups":[]}', b" "* (256 * 1024 + 1),
                    b'{"optimizing":true,"groups":[],"assignments":{"a.exe":"gone"}}'):
            self.path.write_bytes(raw)
            loaded = self.store.load()
            self.assertEqual(loaded["status"], "unavailable")
            self.assertIsNone(loaded["revision"])
            self.assertNotEqual(self.store.edit("missing", "create", {"name": "new"})["status"], "ready")
            self.assertEqual(self.path.read_bytes(), raw)
        self.path.unlink()
        made = self.create()
        before = self.path.read_bytes()
        with patch("core.scheduling.process_group_config.os.replace", side_effect=OSError("locked")):
            result = self.store.edit(made["revision"], "rename", {"id": made["affected_id"], "name": "new"})
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_import_rejects_dangling_ref_bad_topology_and_credentials(self):
        made = self.create()
        config = self.store.export_config()["config"]
        for field, value in (("cores", [1, -1]), ("cores", [True]), ("cores", [2, 2]),
                             ("topology_snapshot_id", "bad"), ("operation_token", "secret")):
            bad = json.loads(json.dumps(config))
            bad["groups"][0][field] = value
            self.assertEqual(self.store.import_config(made["revision"], bad)["status"], "invalid")
        bad = {**config, "legacy_assignments": {"same.exe": "gone"}}
        self.assertEqual(self.store.import_config(made["revision"], bad)["status"], "invalid")
        replaced = self.store.import_config(made["revision"], config)
        self.assertEqual(replaced["status"], "ready")
        self.assertTrue(replaced["saved"])

    def test_transient_membership_exact_instance_and_delete(self):
        made = self.create()
        app = ApplicationObservation(r"c:\same.exe", "sid", 2)
        one, two = InstanceObservation(7, 123456789012345678, app), InstanceObservation(8, 99, app)
        live = {one, two}
        key = f"{one.pid}:{one.creation}"
        target = {"instance_key": key, "operation_token": "token", "snapshot_version": "snapshot"}
        resolve = lambda token, version: one if (token, version) == ("token", "snapshot") else None
        before = self.path.read_bytes()
        moved = self.store.move(made["revision"], made["session_revision"], made["affected_id"],
                               [target], resolve, lambda: live)
        self.assertEqual(moved["members"], {key: made["affected_id"]})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(ProcessGroupStore(self.path).load()["members"], {})
        self.assertNotIn("members", self.store.export_config()["config"])
        self.assertEqual(self.store.move(made["revision"], made["session_revision"], None,
                                        [target], resolve, lambda: live)["status"], "conflict")
        forged = {**target, "instance_key": "8:99"}
        self.assertEqual(self.store.move(made["revision"], moved["session_revision"], None,
                                        [forged], resolve, lambda: live)["status"], "invalid")
        live.remove(one)
        pruned = self.store.refresh_members(live)
        self.assertEqual(pruned["members"], {})
        self.assertNotEqual(pruned["session_revision"], moved["session_revision"])
        self.assertEqual(self.store.move(made["revision"], pruned["session_revision"], None,
                                        [target], resolve, lambda: live)["status"], "invalid")
        live.add(one)
        moved2 = self.store.move(made["revision"], pruned["session_revision"], made["affected_id"],
                                [target], resolve, lambda: live)
        self.assertTrue(moved2["moved"])
        # A confirmation captured before a member move is stale even
        # though no persisted configuration changed.
        stale = self.store.edit(made["revision"], "delete", {
            "id": made["affected_id"], "expected_session_revision": made["session_revision"]}, current=lambda: live)
        self.assertEqual(stale["status"], "conflict")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.load()["members"], moved2["members"])
        # A loss of verified membership after the confirmation is also
        # detected without waiting for another renderer polling cycle.
        live.remove(one)
        stale = self.store.edit(made["revision"], "delete", {
            "id": made["affected_id"], "expected_session_revision": moved2["session_revision"]}, current=lambda: live)
        self.assertEqual(stale["status"], "conflict")
        self.assertEqual(self.path.read_bytes(), before)
        refreshed = self.store.load()
        live.add(one)
        current_member = self.store.move(made["revision"], refreshed["session_revision"], made["affected_id"],
                                         [target], resolve, lambda: live)
        deleted = self.store.edit(made["revision"], "delete", {
            "id": made["affected_id"], "expected_session_revision": current_member["session_revision"]}, current=lambda: live)
        self.assertEqual(deleted["members"], {})
        self.assertEqual(deleted["groups"], [])


class DesktopGroupConfigBridgeTests(unittest.TestCase):
    def test_bridge_requires_revisions_and_exposes_only_session_members(self):
        import ctypes
        from unittest.mock import Mock
        if not hasattr(ctypes, "WinDLL"):
            self.skipTest("Requires Windows bindings or the mocked-Windows runner.")
        from desktop.app.api import PlanApi
        with tempfile.TemporaryDirectory() as directory:
            api = object.__new__(PlanApi)
            path = Path(directory) / "groups.json"
            api._process_group_config_store = ProcessGroupStore(path)
            initial = api.load_process_groups()
            made = api.edit_process_groups(initial["revision"], "create", {"name": "组"})
            with self.assertRaisesRegex(RuntimeError, "修订号"):
                api.save_process_groups({"groups": []})
            app = ApplicationObservation(r"c:\same.exe", "sid", 2)
            exact = InstanceObservation(10, 123, app)
            sampler = api._process_metrics_sampler = Mock()
            sampler._current_observed_instances.return_value = {exact}
            sampler._observed_instance.return_value = exact
            sampler.sample.return_value = {"status": "available", "processes": []}
            moved = api.move_process_group_instances(
                made["revision"], made["session_revision"], made["affected_id"],
                [{"instance_key": "10:123", "operation_token": "token", "snapshot_version": "snapshot"}])
            self.assertTrue(moved["moved"])
            self.assertEqual(api.list_process_metrics()["group_members"], moved["members"])
            self.assertNotIn("members", api.export_process_groups()["config"])
            sampler._current_observed_instances.return_value = set()
            denied = api.edit_process_groups(made["revision"], "delete", {
                "id": made["affected_id"], "expected_session_revision": moved["session_revision"]})
            self.assertEqual(denied["status"], "conflict")
            self.assertEqual(api.list_process_metrics()["group_members"], {})
