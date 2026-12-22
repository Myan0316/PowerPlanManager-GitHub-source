import json
import unittest
from unittest.mock import Mock

import support
from core.preset_draft import DraftFormatError, preview_draft
from core.read_power_settings import CATALOG, project


class PastedDraftTests(unittest.TestCase):
    def setUp(self):
        self.minimum, self.maximum, self.display, self.sleep, self.usb = tuple(CATALOG)
        settings = []
        for (group, setting) in (self.minimum, self.maximum, self.display, self.sleep):
            cpu = (group, setting) in (self.minimum, self.maximum)
            current = 20 if (group, setting) == self.minimum else 90 if cpu else 120
            settings.append({"GroupId": group, "SettingId": setting, "Min": 0,
                             "Max": 100 if cpu else 600, "Increment": 5,
                             "AcValue": current, "DcValue": current, "Choices": []})
        settings.append({"GroupId": self.usb[0], "SettingId": self.usb[1],
                         "AcValue": 0, "DcValue": 1, "Choices": [{"Value": 0}, {"Value": 1}]})
        rows, _ = project(settings)
        self.read = Mock(return_value={"status": "available", "reason": None, "plan_id": support.PLAN_A,
                                       "settings": rows, "observed_at_ms": 100})

    def draft(self, key, value, **extra):
        return {"schema_version": 1, "plan_id": support.PLAN_A, "supply": "ac",
                "changes": [{"group_id": key[0], "setting_id": key[1], "value": value,
                             "unit": CATALOG[key][2]}], **extra}

    def preview(self, draft):
        return preview_draft(json.dumps(draft), self.read)

    def test_good_draft_shows_delta_without_mutating_baseline(self):
        baseline = self.read.return_value["settings"]
        before = json.dumps(baseline)
        result = self.preview(self.draft(self.maximum, 75))
        self.read.assert_called_once_with(support.PLAN_A)
        self.assertEqual(result["status"], "preview_only")
        self.assertEqual(result["supply"], "ac")
        self.assertEqual(result["changes"], [{"input_index": 0, "name": "最大处理器状态", "before": 90, "after": 75, "unit": "%"}])
        self.assertEqual(json.dumps(baseline), before)

    def test_preview_indexes_refer_to_original_draft_even_when_first_row_is_unchanged(self):
        draft = self.draft(self.minimum, 20)
        draft["changes"].extend(self.draft(self.maximum, 75)["changes"])
        draft["changes"].extend(self.draft(self.display, 180)["changes"])
        result = self.preview(draft)
        self.assertEqual([item["input_index"] for item in result["changes"]], [1, 2])
        del draft["changes"][1]
        display = next(row for row in self.read.return_value["settings"] if row["setting_id"] == self.display[1])
        display["ac_value"] = 125
        revised = self.preview(draft)
        self.assertEqual(revised["changes"], [
            {"input_index": 1, "name": "关闭显示器", "before": 125, "after": 180, "unit": "s"},
        ])
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(display["dc_value"], 120)

    def test_out_of_range_step_conflict_and_noop_stay_blocked(self):
        for value, message in ((110, "步长"), (77, "步长"), (10, "最低值高于最高值"), (90, "没有实际变化")):
            with self.subTest(value=value):
                result = self.preview(self.draft(self.maximum, value))
                self.assertEqual(result["status"], "blocked")
                self.assertTrue(any(message in item for item in result["issues"]))
        self.assertEqual(self.preview(self.draft(self.usb, 2))["status"], "blocked")
        self.assertEqual(self.preview(self.draft(self.usb, 1))["status"], "preview_only")

    def test_incomplete_sibling_and_wrong_base_cannot_be_previews(self):
        self.read.return_value["settings"] = [row for row in self.read.return_value["settings"]
                                            if row["setting_id"] != self.minimum[1]]
        detail = self.preview(self.draft(self.maximum, 75))
        self.assertEqual(detail["status"], "blocked")
        self.assertIn("处理器上下限需要一起核对", detail["issues"][0])
        self.read.return_value["plan_id"] = support.PLAN_B
        self.assertEqual(self.preview(self.draft(self.usb, 1))["changes"], [])

    def test_malformed_and_apply_like_input_never_queries_system(self):
        input_data = self.draft(self.maximum, 75)
        row = input_data["changes"][0]
        for candidate in ({**input_data, "confirmed": True}, {**input_data, "schema_version": True},
                          {**input_data, "supply": "both"}, {**input_data, "changes": [row, row]},
                          {**input_data, "changes": [{**row, "unit": "s"}]},
                          {**input_data, "changes": [{**row, "value": True}]},
                          {**input_data, "changes": [{**row, "setting_id": support.PLAN_B}]},
                          {**input_data, "changes": [{**row, "note": "run command"}]}):
            with self.subTest(candidate=candidate), self.assertRaises(DraftFormatError):
                self.preview(candidate)
        for raw in ('{"schema_version":1,"schema_version":2}', '"' + 'a' * 8192 + '"', 'NaN', '[' * 3000):
            with self.subTest(raw=raw[:20]), self.assertRaises(DraftFormatError):
                preview_draft(raw, self.read)
        self.read.assert_not_called()
