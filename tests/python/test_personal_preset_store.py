"""Personal presets never execute a power operation, even when reloaded."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.personal_preset_store import (
    FOLDER, MAX_FILE_BYTES, MAX_PRESETS, PersonalPresetError, PersonalPresetStore, review_personal_preset,
)
from core.read_power_settings import CATALOG, project
from desktop.api import PlanApi


DISPLAY, SLEEP = tuple(CATALOG)[2:4]


def item(key, value):
    return dict(group_id=key[0], setting_id=key[1], unit=CATALOG[key][2], value=value)


def draft(*changes):
    return dict(schema_version=1, plan_id=support.PLAN_A, supply="dc", changes=list(changes))


def baseline(dc_display=120):
    rows, _ = project([
        {"GroupId": group, "SettingId": setting, "Min": 0, "Max": 600, "Increment": 5,
         "AcValue": 150, "DcValue": value, "Choices": []}
        for (group, setting), value in ((DISPLAY, dc_display), (SLEEP, 300))
    ])
    return dict(status="available", reason=None, plan_id=support.PLAN_A, settings=rows, observed_at_ms=100)


class PersonalPresetStoreTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": temp}))
        self.path = Path(temp) / "PowerPlanManager" / FOLDER
        self.store = PersonalPresetStore()
        self.draft = draft(item(DISPLAY, 180))

    def test_empty_read_creates_nothing_then_saved_entry_can_be_loaded_after_restart(self):
        self.assertEqual(self.store.list(), {"status": "ready", "items": []})
        self.assertFalse(self.path.exists())
        saved = self.store.save("午休 · DC", self.draft)
        reopened = PersonalPresetStore()
        self.assertEqual(reopened.load(saved["id"]), {"id": saved["id"], "name": "午休 · DC", "draft": self.draft})
        self.assertEqual(reopened.list(), {"status": "ready", "items": [{
            "id": saved["id"], "name": "午休 · DC", "plan_id": support.PLAN_A, "supply": "dc", "count": 1,
        }]})
        self.assertEqual(len(list(self.path.glob("*.json"))), 1)
        self.assertEqual(list(self.path.glob("*.tmp")), [])
        self.assertFalse((self.path.parent / "settings.json").exists())

    def test_case_and_unicode_equivalent_names_never_replace_old_bytes(self):
        saved = self.store.save(" CafÉ ", self.draft)
        path = self.path / (saved["id"] + ".json")
        before = path.read_bytes()
        with self.assertRaisesRegex(PersonalPresetError, "name_exists"):
            self.store.save("cafe\u0301", draft(item(DISPLAY, 200)))
        self.assertEqual(path.read_bytes(), before)

    def test_bad_inputs_no_directories_or_writes(self):
        for name in ("", "x" * 61, "secret\ntext", "\u202e"):
            with self.subTest(name=repr(name)), self.assertRaisesRegex(PersonalPresetError, "invalid_name"):
                self.store.save(name, self.draft)
        for payload in (dict(self.draft, confirmed=True), dict(self.draft, supply="both"),
                        draft(item(DISPLAY, True)), draft(dict(item(DISPLAY, 180), instruction="not data"))):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.store.save("测试", payload)
        for identifier in ("../../settings", "bad.json", "", []):
            with self.subTest(identifier=identifier), self.assertRaisesRegex(PersonalPresetError, "unavailable"):
                self.store.load(identifier)
        self.assertFalse(self.path.exists())

    def test_limit_and_malformed_files_fail_closed_without_rewrite(self):
        for n in range(MAX_PRESETS):
            result = self.store.save(f"预设 {n}", self.draft)
        with self.assertRaisesRegex(PersonalPresetError, "store_full"):
            self.store.save("再新增", self.draft)
        path = self.path / (result["id"] + ".json")
        for corrupted in (b'{"version":1,"version":1}', b"x" * (MAX_FILE_BYTES + 1)):
            path.write_bytes(corrupted)
            self.assertEqual(self.store.list()["status"], "partial")
            with self.assertRaises(ValueError):
                self.store.load(result["id"])
            self.assertEqual(path.read_bytes(), corrupted)

    def test_declined_or_failed_publish_has_no_visible_new_preset(self):
        with patch("core.personal_preset_store.os.fsync", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                self.store.save("失败", self.draft)
        self.assertEqual(self.store.list(), {"status": "ready", "items": []})
        self.assertEqual(list(self.path.glob("*.tmp")), [])

    def test_second_writer_cannot_race_count_or_same_name(self):
        with self.store._writer():
            with self.assertRaisesRegex(PersonalPresetError, "busy"):
                PersonalPresetStore().save("未保存", self.draft)
        self.assertEqual(self.store.list()["items"], [])

    @unittest.skipIf(os.name == "nt", "symlink creation privileges vary on Windows")
    def test_redirected_folder_and_record_are_never_followed(self):
        other = self.path.parent.parent / "other"
        other.mkdir()
        self.path.parent.mkdir()
        self.path.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(PersonalPresetError, "store_unavailable"):
            self.store.save("未保存", self.draft)
        self.assertEqual(list(other.iterdir()), [])
        self.path.unlink()
        saved = self.store.save("本机预设", self.draft)
        preset = self.path / (saved["id"] + ".json")
        elsewhere = other / "fixture"
        elsewhere.write_bytes(preset.read_bytes())
        preset.unlink()
        preset.symlink_to(elsewhere)
        self.assertEqual(self.store.list(), {"status": "partial", "items": []})


class PersonalPresetDesktopTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": temp}))
        self.api = PlanApi.__new__(PlanApi)
        import threading
        self.api._lock = threading.Lock()
        self.api._desktop_visibility_lock = threading.Lock()
        self.api._desktop_visibility_epoch = 0
        self.api._closing = False
        self.api._desktop_visible = True
        self.api._priority_inspector = Mock()
        self.api._grant = None
        self.api._monitor_issued_session = 0
        self.api._monitor = None
        self.token = self.enterContext(patch("desktop.api.elevation.is_process_elevated", return_value=False))
        self.api.list_draft_parameters_locally = Mock(return_value=baseline())
        self.confirm = Mock(return_value=True)
        self.enterContext(patch("desktop.api.webview.windows", [
            SimpleNamespace(create_confirmation_dialog=self.confirm)
        ]))
        self.payload = json.dumps(draft(item(DISPLAY, 180), item(SLEEP, 300)))

    def test_reconfirmed_effective_side_only_and_save_load_are_inactive(self):
        with patch("desktop.api.power_plans.activate", side_effect=AssertionError("must never apply")), \
                patch("desktop.api.execute", side_effect=AssertionError("must never invoke a write helper")):
            saved = self.api.save_personal_preset_locally(self.payload, "只调整电池")
            self.assertEqual(saved["status"], "saved")
            self.assertEqual(self.api.list_personal_presets_locally()["items"][0]["count"], 1)
            self.assertEqual(self.api.load_personal_preset_locally(saved["id"]), {
                "status": "draft_only", "draft": draft(item(DISPLAY, 180)),
            })
        self.assertEqual(self.api.list_draft_parameters_locally.call_count, 2)
        self.assertEqual(self.confirm.call_count, 1)
        self.assertIn("仅使用电池", self.confirm.call_args.args[1])
        self.assertIn("不创建、启用或更改", self.confirm.call_args.args[1])

    def test_confirmation_cancel_or_changed_read_never_publishes(self):
        self.confirm.return_value = False
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "取消"), {"status": "cancelled"})
        self.confirm.return_value = True
        self.api.list_draft_parameters_locally.side_effect = [baseline(), baseline(100)]
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "变化"), {"status": "preview_required"})
        self.assertEqual(PersonalPresetStore().list()["items"], [])

    def hide_and_show(self):
        self.api._display_changed(False)
        self.api._display_changed(True)

    def test_native_confirmation_from_hidden_then_visible_round_cannot_save(self):
        store = PersonalPresetStore()
        def stale_confirmation(*args):
            self.hide_and_show()
            return True

        self.confirm.side_effect = stale_confirmation
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "确认已过期"), {"status": "unavailable"})
        self.assertEqual(self.api.list_draft_parameters_locally.call_count, 1)
        self.assertFalse(store.directory.exists())
        self.assertEqual(store.list()["items"], [])

        self.confirm.side_effect = None
        saved = self.api.save_personal_preset_locally(self.payload, "新一轮")
        self.assertEqual(saved["status"], "saved")
        self.assertEqual([item["name"] for item in store.list()["items"]], ["新一轮"])

    def test_preflight_read_and_boundary_publish_are_fenced_by_same_display_epoch(self):
        def interrupted_read(_):
            self.hide_and_show()
            return baseline()

        self.api.list_draft_parameters_locally.side_effect = interrupted_read
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "未请求确认"),
                         {"status": "unavailable"})
        self.confirm.assert_not_called()
        self.assertFalse(PersonalPresetStore().directory.exists())

        disk_sync = os.fsync
        self.api.list_draft_parameters_locally.side_effect = None
        def interrupted_stage(fd):
            disk_sync(fd)
            self.hide_and_show()

        store = PersonalPresetStore()
        with patch("core.personal_preset_store.os.fsync", side_effect=interrupted_stage):
            self.assertEqual(self.api.save_personal_preset_locally(self.payload, "暂存后过期"),
                             {"status": "unavailable"})
        self.assertEqual(store.list()["items"], [])
        self.assertEqual(list(store.directory.glob("*.json")), [])
        self.assertEqual(list(store.directory.glob("*.tmp")), [])

    def test_local_list_or_load_never_returns_a_hidden_round_receipt(self):
        saved = PersonalPresetStore().save("已保存", draft(item(DISPLAY, 180)))
        def delayed_list(store):
            self.hide_and_show()
            return {"status": "ready", "items": [{"private": "not to be returned"}]}
        def delayed_load(store, key):
            self.hide_and_show()
            return {"draft": draft(item(DISPLAY, 180))}

        with patch.object(PersonalPresetStore, "list", delayed_list):
            self.assertEqual(self.api.list_personal_presets_locally(), {"status": "unavailable"})
        with patch.object(PersonalPresetStore, "load", delayed_load):
            self.assertEqual(self.api.load_personal_preset_locally(saved["id"]), {"status": "unavailable"})

    def test_invalid_and_unavailable_are_not_native_confirmations(self):
        for raw in ("", json.dumps(dict(draft(item(DISPLAY, 180)), execute=True))):
            self.assertEqual(self.api.save_personal_preset_locally(raw, "故障"), {"status": "unavailable"})
        self.api._desktop_visible = False
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "隐藏"), {"status": "unavailable"})
        self.assertEqual(self.api.list_personal_presets_locally(), {"status": "unavailable"})
        self.assertEqual(self.api.load_personal_preset_locally("a" * 64), {"status": "unavailable"})
        self.confirm.assert_not_called()
        self.api.list_draft_parameters_locally.assert_not_called()

    def test_elevated_or_unknown_token_cannot_access_local_storage(self):
        self.token.return_value = True
        self.assertEqual(self.api.list_personal_presets_locally(), {"status": "unavailable"})
        self.assertEqual(self.api.load_personal_preset_locally("a" * 64), {"status": "unavailable"})
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "不可保存"), {"status": "unavailable"})
        self.token.side_effect = OSError("bad token")
        self.assertEqual(self.api.save_personal_preset_locally(self.payload, "不可保存"), {"status": "unavailable"})
        self.assertFalse(PersonalPresetStore().directory.exists())
        self.confirm.assert_not_called()

    def test_review_noop_never_asks_to_save(self):
        with self.assertRaisesRegex(PersonalPresetError, "preview_required"):
            review_personal_preset(json.dumps(draft(item(DISPLAY, 120))), self.api.list_draft_parameters_locally)
