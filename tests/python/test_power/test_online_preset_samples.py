"""No writes: fixed source data, strict native evidence, and local visibility."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.power import settings
from core.power.online_preset_samples import BALANCED, BATTERY_TIMERS, TIMER_ROWS, list_samples
from desktop.app.api import PlanApi
from desktop.power.online_preset_sample_preview import preview


def snapshot(transform=lambda raw: raw):
    first = support.query_output({"ac": 150, "dc": 120}).replace(support.PLAN_B, BALANCED)
    second = support.query_output({"ac": 300, "dc": 240}).split("\n", 1)[1]
    second = second.replace(support.GROUP, TIMER_ROWS[1][0][0]).replace(support.RANGE, TIMER_ROWS[1][0][1])
    raw = transform(first + second)
    return {"PlanId": BALANCED, "SettingsError": "", "Settings": settings.parse_settings(raw), "RawOutput": raw}


class OnlinePresetSampleTests(unittest.TestCase):
    def test_pinned_public_catalog_and_fixed_preview_scope(self):
        samples = list_samples()
        self.assertEqual(len(samples), 5)
        self.assertEqual([row["id"] for row in samples if row["preview"]], [BATTERY_TIMERS])
        self.assertEqual(len({source.split("/")[4] for row in samples for source in row["sources"]}), 4)
        self.assertTrue(all(source.startswith("https://github.com/") for row in samples for source in row["sources"]))
        read = Mock()
        for sample, side in (("boinc-worker-priority", "ac"), (BATTERY_TIMERS, "both"), (BALANCED, "dc")):
            self.assertEqual(preview(sample, side, read_inventory=read), {"status": "invalid_request"})
        read.assert_not_called()

    def test_both_sides_exact_native_units_bounds_and_inventory(self):
        stable = {BALANCED: ("Private owner name", True)}
        read_inventory = Mock(side_effect=(stable, stable, stable, stable))
        read_settings = Mock(return_value=snapshot())
        for side, values in (("ac", [(150, 600), (300, 0)]), ("dc", [(120, 300), (240, 240)])):
            result = preview(BATTERY_TIMERS, side, read_inventory=read_inventory, read_settings=read_settings)
            self.assertEqual(set(result), {"status", "plan_id", "supply", "rows"})
            self.assertEqual(result["status"], "preview_only")
            self.assertEqual(result["supply"], side)
            self.assertEqual([(row["before"], row["after"]) for row in result["rows"]], values)
            self.assertTrue(all(row["unit"] == "s" for row in result["rows"]))
            self.assertNotIn("Private", str(result))
        self.assertEqual([call.args for call in read_settings.call_args_list], [(BALANCED, True)] * 2)
        not_balanced = Mock(return_value={support.PLAN_B: ("Balanced", True)})
        read_settings.reset_mock()
        self.assertEqual(preview(BATTERY_TIMERS, "ac", read_inventory=not_balanced, read_settings=read_settings),
                         {"status": "balanced_missing"})
        read_settings.assert_not_called()
        changed = Mock(side_effect=[stable, {BALANCED: ("Changed", True)}])
        read_settings.return_value = snapshot()
        self.assertEqual(preview(BATTERY_TIMERS, "ac", read_inventory=changed, read_settings=read_settings),
                         {"status": "inventory_changed"})

    def test_wrong_header_missing_side_duplicate_unit_or_out_of_range_never_project_partial(self):
        stable = {BALANCED: ("Balanced", True)}
        for transform in (
                lambda raw: raw.replace(BALANCED, support.PLAN_B, 1),
                lambda raw: raw + f"Power Scheme GUID: {BALANCED}\n",
                lambda raw: raw.replace("Unit: Seconds", "Unit: Minutes", 1),
                lambda raw: raw.replace("Unit: Seconds", "Unit: Seconds\n Possible Setting Unit: Seconds", 1),
                lambda raw: raw.replace("Current DC Power Setting Index", "Unknown DC", 1),
                lambda raw: raw.replace("0x00000e10", "0x00000190", 1),
                lambda raw: raw.replace("Increment: 0x00000005", "Increment: 0x00000028", 1)):
            with self.subTest(transform=transform):
                found = preview(BATTERY_TIMERS, "ac", read_inventory=lambda: stable,
                                read_settings=lambda *_: snapshot(transform))
                self.assertEqual(found, {"status": "parameters_unverified"})

    def test_native_visibility_epoch_refuses_hidden_or_stale_preview(self):
        api = SimpleNamespace(_visible_desktop_epoch=Mock(side_effect=(None, 3, 4)))
        with patch("desktop.power.online_preset_sample_preview.preview", return_value={"status": "preview_only"}) as call:
            run = PlanApi.preview_online_preset_sample_locally
            self.assertEqual(run(api, BATTERY_TIMERS, "ac"), {"status": "unavailable"})
            call.assert_not_called()
            self.assertEqual(run(api, BATTERY_TIMERS, "ac"), {"status": "unavailable"})
            call.assert_called_once_with(BATTERY_TIMERS, "ac")
