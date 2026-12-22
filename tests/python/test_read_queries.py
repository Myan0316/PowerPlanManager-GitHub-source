"""Platform-independent acceptance fixtures for the Batch 1A core."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from core import read_queries
from core.read_queries import PlanInventory, ReadOnlyQueries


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
            "get_capabilities", "get_power_state", "get_sensor_snapshot"})
        self.assertEqual(caps["permission"], "read_only")
        self.assertEqual(caps["external_access"], "not_enabled")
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
        with patch("core.hardware.Monitor") as provider:
            monitor = provider.return_value
            self.assertIs(read_queries._local_sample(), monitor.sample.return_value)
            monitor.close.assert_called_once_with()
            monitor.reset_mock()
            monitor.sample.side_effect = OSError
            with self.assertRaises(OSError):
                read_queries._local_sample()
            monitor.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
