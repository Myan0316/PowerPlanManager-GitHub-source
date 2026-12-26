"""Platform-independent acceptance fixtures for the Batch 1A core."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from core.power import read_power_settings
from core.assistant import read_queries
from core.assistant.read_queries import PlanInventory, ReadOnlyQueries


ACTIVE = "11111111-1111-4111-8111-111111111111"
INACTIVE = "22222222-2222-4222-8222-222222222222"


class ReadQueryTests(unittest.TestCase):
    def setUp(self):
        self.inventory = Mock(return_value=PlanInventory(
            ({"id": ACTIVE, "active": True, "name": "private plan"},
             {"id": INACTIVE, "active": False}), True))
        self.sample = Mock(return_value={"sampledAt": 10000, "cpu": 0,
                                        "thermal": 55, "power": "接通电源",
                                        "private": "device id"})
        self.reader = ReadOnlyQueries(read_inventory=self.inventory, read_sample=self.sample,
                                      clock=lambda: 10100, supported=True)

    def test_capabilities_has_no_side_effects(self):
        caps = self.reader.get_capabilities()
        self.assertEqual(set(caps["queries"]), {
            "get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings", "review_plan",
            "explain_setting", "preview_preset", "propose_preset", "get_cpu_topology",
            "preview_app_rules", "preview_cpu_policy"})
        self.assertEqual(caps["permission"], "read_only")
        self.assertEqual(caps["external_access"], "not_enabled")
        self.inventory.assert_not_called()
        self.sample.assert_not_called()

    def test_rule_preview_inventory_only_projects_complete_unique_evidence(self):
        rows = self.inventory.return_value.rows
        self.assertEqual(self.reader.read_rule_preview_inventory(), (
            {"id": ACTIVE, "active": True}, {"id": INACTIVE, "active": False}))
        self.inventory.assert_called_once_with()
        self.inventory.return_value = PlanInventory(rows, False)
        self.assertIsNone(self.reader.read_rule_preview_inventory())
        self.inventory.return_value = PlanInventory((rows[0], {**rows[1], "id": ACTIVE}), True)
        self.assertIsNone(self.reader.read_rule_preview_inventory())
        self.sample.assert_not_called()

    def test_topology_uses_only_the_validating_collector(self):
        with patch("core.scheduling.cpu_topology.get_cpu_topology", return_value={"status": "unavailable"}) as topology:
            self.assertTrue(self.reader.get_capabilities()["queries"]["get_cpu_topology"]["available"])
            topology.assert_not_called()
            self.assertEqual(self.reader.get_cpu_topology(), {"status": "unavailable"})
            topology.assert_called_once_with()
        self.inventory.assert_not_called()
        self.sample.assert_not_called()

    def test_verified_os_state_does_not_imply_a_live_desktop_session(self):
        data = self.reader.get_power_state()
        self.assertEqual(data["active_plan_id"], ACTIVE)
        self.assertEqual(data["observed_at_ms"], 10100)
        self.assertTrue(data["complete"])
        self.assertEqual(data["rule_state"]["status"], "unavailable")
        self.assertIsNone(data["restore_strategy"])
        self.assertNotIn("private plan", json.dumps(data))
        self.assertEqual(self.reader.get_power_state(), data)
        self.assertEqual(self.inventory.call_count, 2)
        self.sample.assert_not_called()

    def test_partial_or_ambiguous_inventory_does_not_supply_active_id(self):
        for inventory in (
            PlanInventory(({"id": ACTIVE, "active": True},), False),
            PlanInventory(({"id": ACTIVE, "active": True}, {"id": INACTIVE, "active": True}), True),
            PlanInventory(({"id": ACTIVE, "active": True}, {"id": ACTIVE, "active": False}), True),
            PlanInventory(({"id": ACTIVE, "active": "yes"},), True),
        ):
            with self.subTest(inventory=inventory):
                self.inventory.return_value = inventory
                data = self.reader.get_power_state()
                self.assertEqual(data["status"], "partial")
                self.assertIsNone(data["active_plan_id"])
                self.assertFalse(data["complete"])

    def settings_reader(self, rows):
        snapshot = Mock(return_value={"PlanId": ACTIVE, "Settings": rows, "SettingsError": "",
                                       "RawOutput": "private raw text"})
        return (ReadOnlyQueries(read_inventory=self.inventory, read_power_settings=snapshot,
                                clock=lambda: 10100, supported=True), snapshot)

    def test_settings_redact_dynamic_names_and_preserve_verified_zero(self):
        group, setting = next(iter(read_power_settings.CATALOG))
        verified = {"GroupId": group, "SettingId": setting, "AcValue": 100, "DcValue": 0,
                    "Choices": [], "Min": 0, "Max": 100, "Increment": 1, "Name": "private name"}
        unknown = {**verified, "SettingId": INACTIVE}
        reader, snapshot = self.settings_reader([verified, unknown])
        data = reader.list_power_settings()
        snapshot.assert_called_once_with(ACTIVE)
        self.assertEqual(self.inventory.call_count, 2)
        self.assertEqual((data["status"], data["plan_id"], data["observed_at_ms"], data["omitted_count"]),
                         ("available", ACTIVE, 10100, 1))
        row, = data["settings"]
        self.assertEqual((row["ac_value"], row["dc_value"], row["unit"]), (100, 0, "%"))
        self.assertEqual(row["allowed_values"], {"kind": "range", "minimum": 0, "maximum": 100, "step": 1})
        self.assertFalse(row["writable"])
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn(INACTIVE, json.dumps(data))

    def test_settings_expose_only_verified_enum_and_local_labels(self):
        group, setting = list(read_power_settings.CATALOG)[-1]
        base = {"GroupId": group, "SettingId": setting, "AcValue": 1, "DcValue": 0,
                "Choices": [{"Value": 0, "Name": "external"}, {"Value": 1, "Name": "external"}]}
        reader, snapshot = self.settings_reader([base])
        row, = reader.list_power_settings()["settings"]
        self.assertEqual(row["allowed_values"], {"kind": "enum", "choices":
                         [{"value": 0, "label": "禁用"}, {"value": 1, "label": "启用"}]})
        for choices in ([{"Value": True}, {"Value": 0}], [{"Value": 3}, {"Value": 0}], []):
            with self.subTest(choices=choices):
                snapshot.return_value["Settings"] = [{**base, "Choices": choices}]
                row, = reader.list_power_settings()["settings"]
                self.assertIsNone(row["allowed_values"])
                self.assertIsNone(row["ac_value"])
                self.assertFalse(row["writable"])

    def test_settings_partial_metadata_stays_unverified(self):
        one, two = list(read_power_settings.CATALOG)[:2]
        base = {"GroupId": one[0], "SettingId": one[1], "AcValue": 100, "DcValue": 0,
                "Choices": [], "Min": 0, "Max": 100, "Increment": 1}
        reader, _ = self.settings_reader([base, {**base, "SettingId": two[1],
                                                  "MetadataError": "private detail"}])
        data = reader.list_power_settings()
        self.assertEqual(data["reason"], "some_values_unverified")
        invalid = next(row for row in data["settings"] if row["setting_id"] == two[1])
        self.assertIsNone(invalid["dc_value"])
        self.assertIsNone(invalid["allowed_values"])
        self.assertNotIn("private", json.dumps(data))

    def test_settings_reject_ambiguous_inventory_and_plan_change(self):
        reader, snapshot = self.settings_reader([])
        previous = self.inventory.return_value
        self.inventory.return_value = PlanInventory(previous.rows, False)
        self.assertEqual(reader.list_power_settings()["reason"], "incomplete_inventory")
        snapshot.assert_not_called()
        self.inventory.side_effect = [previous, PlanInventory(({"id": INACTIVE, "active": True},), True)]
        data = reader.list_power_settings()
        self.assertEqual(data["reason"], "active_plan_changed_or_unverified")
        self.assertEqual(data["settings"], [])
        self.assertIsNone(data["plan_id"])

    def test_explicit_settings_scope_can_read_an_inactive_plan_without_using_live_active_id(self):
        group, setting = next(iter(read_power_settings.CATALOG))
        row = {"GroupId": group, "SettingId": setting, "AcValue": 100, "DcValue": 0,
               "Choices": [], "Min": 0, "Max": 100, "Increment": 1}
        reader, snapshot = self.settings_reader([row])
        snapshot.return_value["PlanId"] = INACTIVE
        data = reader.list_power_settings(INACTIVE)
        snapshot.assert_called_once_with(INACTIVE)
        self.assertEqual((data["status"], data["scope"], data["plan_id"]),
                         ("available", "selected_plan_allowlist", INACTIVE))
        self.assertEqual(data["settings"][0]["dc_value"], 0)

    def test_explicit_settings_scope_blocks_unknown_malformed_and_removed_plan(self):
        reader, snapshot = self.settings_reader([])
        self.assertEqual(reader.list_power_settings("/setactive")["reason"], "invalid_plan_id")
        self.inventory.assert_not_called()
        absent = "33333333-3333-4333-8333-333333333333"
        self.assertEqual(reader.list_power_settings(absent)["reason"], "plan_not_found")
        snapshot.assert_not_called()
        original = self.inventory.return_value
        self.inventory.side_effect = [original, PlanInventory((original.rows[0],), True)]
        snapshot.return_value["PlanId"] = INACTIVE
        result = reader.list_power_settings(INACTIVE)
        self.assertEqual(result["reason"], "selected_plan_disappeared_or_unverified")
        self.assertEqual(result["settings"], [])

    def test_review_distinguishes_verified_conflict_tradeoff_and_evidence_gap(self):
        rows = []
        for (group, setting), (_, _, unit, choices) in read_power_settings.CATALOG.items():
            if choices is not None:
                continue
            ac, dc = ((90, 20) if setting.startswith("893dee8e") else
                      (85, 95) if setting.startswith("bc5038f7") else
                      (300, 0) if setting.startswith("3c0bc021") else (120, 180))
            rows.append({"GroupId": group, "SettingId": setting, "AcValue": ac, "DcValue": dc,
                         "Choices": [], "Min": 0, "Max": 100 if unit == "%" else 1000, "Increment": 1})
        reader, snapshot = self.settings_reader(rows)
        report = reader.review_plan()
        self.assertEqual(report["plan_id"], ACTIVE)
        self.assertEqual([(entry["code"], entry["side"]) for entry in report["conflicts"]],
                         [("processor_min_above_max", "ac")])
        self.assertEqual(report["conflicts"][0]["values"], {"minimum": 90, "maximum": 85, "unit": "%"})
        self.assertEqual([(entry["code"], entry["side"]) for entry in report["tradeoffs"]],
                         [("sleep_timer_shorter_than_display", "ac")])
        self.assertIn("噪声", "".join(report["limitations"]))
        self.assertNotIn("private raw", json.dumps(report))
        snapshot.return_value["Settings"] = rows[1:]
        missing = reader.review_plan()
        self.assertEqual(missing["conflicts"], [])
        self.assertIn("缺少可核对的处理器上下限", "".join(missing["limitations"]))

    def test_settings_reject_wrong_plan_or_duplicate_rows(self):
        group, setting = next(iter(read_power_settings.CATALOG))
        row = {"GroupId": group, "SettingId": setting}
        reader, snapshot = self.settings_reader([row, row])
        self.assertEqual(reader.list_power_settings()["reason"], "unverified_settings")
        snapshot.return_value.update(PlanId=INACTIVE, Settings=[row])
        self.assertEqual(reader.list_power_settings()["reason"], "unverified_settings")

    def test_preserves_zero_and_separates_thermal_zone_from_cpu(self):
        snapshot = self.reader.get_sensor_snapshot()
        rows = {row["target"]: row for row in snapshot["metrics"] if row["metric"] != "mean_frequency"
                and row["metric"] != "peak_frequency"}
        self.assertEqual(rows["cpu.total"]["value"], 0)
        self.assertEqual(rows["system.thermal_zone"]["value"], 55)
        self.assertIsNone(rows["cpu.package"]["value"])
        self.assertEqual(rows["system.power"]["value"], "ac")
        self.assertNotIn("device id", json.dumps(snapshot))
        self.sample.assert_called_once_with()
        self.inventory.assert_not_called()

    def test_cold_snapshot_and_bad_readings_are_not_zero(self):
        self.sample.return_value = {"sampledAt": 10000, "cold": True,
                                    "mean": float("nan"), "battery": True}
        snapshot = self.reader.get_sensor_snapshot()
        self.assertEqual(snapshot["status"], "unavailable")
        self.assertEqual(snapshot["metrics"][0]["reason"], "warmup")
        self.assertTrue(all(row["value"] is None for row in snapshot["metrics"]))
        json.dumps(snapshot, allow_nan=False)

    def test_stale_or_future_sample_does_not_leak_current_reading(self):
        self.sample.return_value["sampledAt"] = 5099
        self.assertEqual(self.reader.get_sensor_snapshot(),
                         {"status": "stale", "reason": "sample_expired",
                          "observed_at_ms": 5099, "metrics": []})
        self.sample.return_value["sampledAt"] = 10101
        self.assertEqual(self.reader.get_sensor_snapshot()["reason"], "invalid_sample_time")

    def test_platform_and_permissions_fail_closed(self):
        blocked = ReadOnlyQueries(read_inventory=self.inventory, read_sample=self.sample, supported=False)
        self.assertEqual(blocked.get_power_state()["reason"], "unsupported_platform")
        self.assertEqual(blocked.get_sensor_snapshot()["reason"], "unsupported_platform")
        self.inventory.assert_not_called()
        self.sample.assert_not_called()
        self.inventory.side_effect = PermissionError("secret path")
        self.sample.side_effect = OSError("device name")
        self.assertEqual(self.reader.get_power_state()["reason"], "permission_denied")
        self.assertEqual(self.reader.get_sensor_snapshot()["reason"], "read_failed")

    def test_invalid_injected_providers_cannot_emit_raw_values(self):
        self.inventory.return_value = None
        self.assertEqual(self.reader.get_power_state()["reason"], "invalid_inventory")
        self.inventory.return_value = PlanInventory(({"id": ACTIVE, "active": True},), True)
        invalid_clock = ReadOnlyQueries(read_inventory=self.inventory, read_sample=self.sample,
                                        clock=lambda: "private string", supported=True)
        self.assertEqual(invalid_clock.get_power_state()["reason"], "invalid_observation_time")
        self.assertEqual(invalid_clock.get_sensor_snapshot()["reason"], "invalid_sample_time")

    def test_thermal_only_and_fresh_monitor_are_distinct(self):
        self.sample.return_value = {"sampledAt": 10000, "thermal": 55}
        rows = [row for row in self.reader.get_sensor_snapshot()["metrics"] if row["status"] == "available"]
        self.assertEqual([row["target"] for row in rows], ["system.thermal_zone"])
        self.sample.return_value = {"sampledAt": 10000, "cold": True, "power": "使用电池"}
        rows = {row["target"]: row for row in self.reader.get_sensor_snapshot()["metrics"]
                if row["metric"] in ("temperature", "utilization", "power_source")}
        self.assertEqual(rows["cpu.total"]["reason"], "warmup")
        self.assertEqual(rows["system.thermal_zone"]["reason"], "warmup")
        self.assertEqual(rows["system.power"]["value"], "battery")

    def test_native_monitor_lifecycle_closes_even_on_error(self):
        with patch("core.monitoring.hardware.Monitor") as provider:
            monitor = provider.return_value
            monitor.close.return_value = None
            self.assertIs(read_queries._local_sample(), monitor.sample.return_value)
            monitor.close.assert_called_once_with()
            monitor.reset_mock()
            monitor.sample.side_effect = OSError
            with self.assertRaises(OSError):
                read_queries._local_sample()
            monitor.close.assert_called_once_with()

    def test_local_monitor_release_failure_is_fenced_until_exact_owner_closes(self):
        old, new = Mock(), Mock()
        old.sample.return_value = {"sampledAt":10000,"power":"接通电源"}
        old.close.side_effect = [OSError("private device handle"), False, None]
        new.sample.return_value = {"sampledAt":10000,"power":"使用电池"}
        new.close.return_value = None
        reader = ReadOnlyQueries(supported=True, clock=lambda:10000)
        with (patch.object(read_queries, "_pending_local_monitor", None),
              patch("core.monitoring.hardware.Monitor", side_effect=[old, new]) as provider):
            for _ in range(2):
                result = reader.get_sensor_snapshot()
                self.assertEqual(result, {"status":"unavailable","reason":"provider_release_pending",
                                          "observed_at_ms":None,"metrics":[]})
                self.assertIs(read_queries._pending_local_monitor, old)
                self.assertEqual(provider.call_count, 1)
                old.sample.assert_called_once_with()
            result = reader.get_sensor_snapshot()
            self.assertTrue(any(row.get("value") == "battery" for row in result["metrics"]))
            self.assertEqual(old.close.call_count, 3)
            self.assertEqual(provider.call_count, 2)
            new.sample.assert_called_once_with()
            new.close.assert_called_once_with()
            self.assertIsNone(read_queries._pending_local_monitor)

    def test_failed_sampling_retains_owner_if_cleanup_also_fails(self):
        reader = ReadOnlyQueries(supported=True, clock=lambda:10000)
        with (patch.object(read_queries, "_pending_local_monitor", None),
              patch("core.monitoring.hardware.Monitor") as provider):
            monitor = provider.return_value
            monitor.sample.side_effect = PermissionError("private path")
            monitor.close.side_effect = OSError("private handle")
            self.assertEqual(reader.get_sensor_snapshot()["reason"], "provider_release_pending")
            self.assertIs(read_queries._pending_local_monitor, monitor)
            self.assertEqual(reader.get_sensor_snapshot()["reason"], "provider_release_pending")
            provider.assert_called_once_with()
            monitor.sample.assert_called_once_with()
            self.assertEqual(monitor.close.call_count, 2)

    def test_concurrent_local_sample_returns_busy_without_opening_monitor(self):
        reader = ReadOnlyQueries(supported=True, clock=lambda:10000)
        with patch("core.monitoring.hardware.Monitor") as provider:
            self.assertTrue(read_queries._local_sample_lock.acquire(blocking=False))
            try:
                self.assertEqual(reader.get_sensor_snapshot()["reason"], "sensor_sample_busy")
                provider.assert_not_called()
            finally:
                read_queries._local_sample_lock.release()


if __name__ == "__main__":
    unittest.main()
