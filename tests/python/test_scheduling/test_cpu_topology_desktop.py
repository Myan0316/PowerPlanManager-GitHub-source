"""Verify the visible desktop topology endpoint is a one-shot local read."""

import ctypes
import unittest
from unittest.mock import patch

import support

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app.api import PlanApi
from test_scheduling.test_cpu_selection_preview import snapshot


class DesktopTopologyTests(unittest.TestCase):
    def test_local_bridge_uses_shared_read_only_provider_without_external_gate(self):
        api = object.__new__(PlanApi)
        fixture = {"status": "unavailable", "reason": "native_query_failed"}
        with patch("core.assistant.read_queries.ReadOnlyQueries") as queries, \
                patch("core.common.app_settings.read_settings", side_effect=AssertionError("external gate read")), \
                patch("core.power.power_plans.list_plans", side_effect=AssertionError("power state read")):
            queries.return_value.get_cpu_topology.return_value = fixture
            self.assertIs(api.get_cpu_topology(), fixture)
            with self.assertRaises(TypeError):
                api.get_cpu_topology("unexpected")
            queries.assert_called_once_with()
            queries.return_value.get_cpu_topology.assert_called_once_with()

    def test_coordinate_bridge_freshly_reads_the_local_topology_without_a_write_route(self):
        api = object.__new__(PlanApi)
        shown = snapshot()
        with (patch("core.assistant.read_queries.ReadOnlyQueries") as queries,
              patch("core.common.app_settings.read_settings", side_effect=AssertionError("settings read")),
              patch("core.power.power_plans.list_plans", side_effect=AssertionError("power state read"))):
            queries.return_value.get_cpu_topology.return_value = snapshot()
            self.assertEqual(api.preview_cpu_coordinates(shown, [[0, 0], [1, 0]]),
                             {"status": "verified", "reason": None, "count": 2})
            with self.assertRaises(TypeError):
                api.preview_cpu_coordinates(shown, [[0, 0]], pid=42)
            queries.assert_called_once_with()
            queries.return_value.get_cpu_topology.assert_called_once_with()
