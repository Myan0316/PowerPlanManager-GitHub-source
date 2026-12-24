"""Versioned import evidence, temporary files and the actual read-only route."""
import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.common import paths
from core.rules.rule_book import DraftRuleStore
from core.rules.rule_draft_backup import MAX_BYTES, InvalidBackup, parse_backup, prepare_backup, preview_migration
from test_rules.test_rule_draft_backup import book

A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


class BackupImportCoreTests(unittest.TestCase):
    def test_strict_schema_duplicate_keys_and_unknown_versions_are_rejected(self):
        data = prepare_backup(book(), "complete").payload
        obj = json.loads(data)
        variants = [b"x" * (MAX_BYTES + 1), data.replace(b'"version": 1', b'"version": 1, "version": 1', 1),
                    b'{"format":"PowerPlanManager.RuleDraftBackup"}', b"\xff", b"[" * 1500]
        for raw in variants:
            with self.subTest(raw=raw[:40]), self.assertRaisesRegex(InvalidBackup, "invalid_backup"):
                parse_backup(raw)
        for version in (True, 2, "1"):
            with self.subTest(version=version), self.assertRaisesRegex(InvalidBackup, "unsupported_backup_version"):
                parse_backup(json.dumps({**obj, "version": version}).encode())
        obj["drafts"]["rules"][0]["enabled"] = True
        with self.assertRaisesRegex(InvalidBackup, "invalid_backup"):
            parse_backup(json.dumps(obj).encode())

    def test_redacted_file_cannot_smuggle_paths_free_text_or_instructions(self):
        original = prepare_backup(book(), "redacted").payload
        for field, value in (("name", r"C:\Users\Private\data"),
                             ("matches", [{"kind": "path", "value": r"C:\Private\app.exe"}]),
                             ("command", "run-me")):
            obj = json.loads(original)
            obj["drafts"]["rules"][0][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(InvalidBackup, "invalid_backup"):
                parse_backup(json.dumps(obj).encode())

    def test_migration_never_outputs_source_names_or_paths_and_reports_separate_findings(self):
        data = json.loads(prepare_backup(book(), "complete").payload)
        data["drafts"]["rules"][1].update(target=C, restore="plan", restore_plan=A)
        result = preview_migration(parse_backup(json.dumps(data).encode()), book(), {A, B})
        self.assertTrue(result["read_only"])
        self.assertFalse(result["persisted"] or result["activation_available"])
        _, second = result["rows"]
        self.assertEqual((second["target_state"], second["restore_state"], second["path_count"]), ("missing", "verified", 1))
        self.assertEqual(second["issues"], ["paths_unverified", "target_missing", "local_id_conflict", "local_name_conflict"])
        rendered = json.dumps(result).lower()
        self.assertNotIn("private", rendered)
        self.assertNotIn(".exe", rendered)
        self.assertFalse(any(row["enabled"] for row in result["rows"]))

    def test_redacted_projection_only_lists_the_files_actually_present_and_unknown_is_not_match(self):
        backup = parse_backup(prepare_backup(book(), "redacted").payload)
        empty = type(backup.book)(4, ())
        good = preview_migration(backup, empty, {A, B})
        self.assertEqual((good["scope"], good["rule_count"], good["can_review_count"]), ("redacted", 1, 1))
        unknown = preview_migration(backup, None, None)
        self.assertEqual((unknown["can_review_count"], unknown["rows"][0]["target_state"]), (0, "unverified"))
        self.assertIn("local_drafts_unverified", unknown["rows"][0]["issues"])

    def test_complete_path_copy_strips_binding_and_rejects_unreviewable_literal(self):
        from core.rules.rule_draft_backup import path_rule_copy
        from core.rules.rule_preview import Match

        local = book(paths_only=True)
        original = local.rules[0]
        exact = original.matches[-1]
        bound = Match.bound(exact.path, exact.path, "a" * 64)
        local = replace(local, rules=(replace(original, matches=(*original.matches[:-1], bound)),))
        backup = parse_backup(prepare_backup(local, "complete").payload)
        self.assertEqual(path_rule_copy(backup, original.order, {A, B}), original)
        self.assertIsNone(prepare_backup(local, "redacted").payload)
        for path in ("c:\\private\\\u202eother\\game.exe", "c:\\private\\\u2028other\\game.exe"):
            changed = replace(original, matches=(Match.exact(path),))
            unsafe = replace(backup, book=replace(backup.book, rules=(changed,)))
            self.assertIsNone(path_rule_copy(unsafe, original.order, {A, B}))
        self.assertIsNone(path_rule_copy(replace(backup, scope="redacted"), original.order, {A, B}))

    def test_noncanonical_raw_path_remains_preview_only_even_with_plan_mapping(self):
        from core.rules.rule_draft_backup import path_rule_copy

        payload = json.loads(prepare_backup(book(), "complete").payload)
        first, edited = payload["drafts"]["rules"]
        survivor = {**edited, "id": C, "order": 7, "name": "独立路径草稿"}
        # Raw file order may differ from the parsed book order.
        payload["drafts"]["rules"] = [survivor, edited, first]
        edited.update(target=C)
        for value in (r"C:\Games\Render.EXE", r"c:\Ä\render.exe"):
            with self.subTest(value=value):
                edited["matches"] = [{"kind": "path", "value": value}]
                backup = parse_backup(json.dumps(payload).encode())
                self.assertNotEqual(backup.book.rules[1].matches[0].path, value)
                self.assertEqual(backup.literal_path_orders, frozenset({7}))
                self.assertIsNone(path_rule_copy(backup, 2, {A, B, C}))
                self.assertIsNone(path_rule_copy(backup, 2, {A, B}, reviewed_plan_replacements={"target": A}))
                self.assertEqual(path_rule_copy(backup, 7, {A, B}), backup.book.rules[2])
                result = preview_migration(backup, type(backup.book)(4, ()), {A, B})
                self.assertEqual(result["rows"][1]["issues"],
                                 ["paths_unverified", "path_spelling_changed", "target_missing"])
                self.assertNotIn("render.exe", repr(result).lower())
                self.assertNotIn("games", repr(result).lower())

    def test_names_conflicting_inside_a_complete_backup_are_not_marked_ready(self):
        data = json.loads(prepare_backup(book(), "complete").payload)
        for rule, alias in zip(data["drafts"]["rules"], ("LocalName", "LOCALNAME")):
            rule.update(name=alias, matches=[{"kind":"name","value":"game.exe"}])
        backup = parse_backup(json.dumps(data).encode())
        result = preview_migration(backup, type(backup.book)(4, ()), {A, B})
        self.assertEqual(result["can_review_count"], 0)
        self.assertEqual([row["issues"] for row in result["rows"]], [["backup_name_conflict"]] * 2)
        self.assertNotIn("localname", repr(result).lower())


@unittest.skipUnless(hasattr(ctypes, "WinDLL"), "requires Windows bindings or simulated bridge")
class DesktopBackupImportTests(unittest.TestCase):
    def setUp(self):
        from desktop.app import api as api_module
        from desktop.rules import rule_draft_backup_import as importer
        self.api_module = api_module
        self.importer = importer
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "profile")}))
        self.file = self.tmp / "user.selected.backup.json"
        allowed = json.loads(prepare_backup(book(), "complete").payload)
        allowed["drafts"]["rules"][0]["name"] = "游戏草稿"
        self.payload = json.dumps(allowed, ensure_ascii=False).encode("utf-8")
        self.file.write_bytes(self.payload)
        self.picker = Mock(return_value=[str(self.file)])
        self.confirm = Mock()
        fake_window = SimpleNamespace(create_file_dialog=self.picker, create_confirmation_dialog=self.confirm)
        self.enterContext(patch.object(api_module, "webview", SimpleNamespace(
            windows=[fake_window], FileDialog=SimpleNamespace(OPEN=2))))
        self.enterContext(patch.object(importer, "_local_disk", return_value=True))
        self.plans = [{"id": A, "name": "日常", "active": True}, {"id": B, "name": "游戏", "active": False}]
        self.inventory = self.enterContext(patch.object(api_module.power_plans, "list_plans", return_value=self.plans))
        self.scan = self.enterContext(patch.object(api_module.processes, "process_names"))
        self.write = self.enterContext(patch.object(api_module.power_plans, "activate"))
        self.execute = self.enterContext(patch.object(api_module, "execute"))
        self.api = api_module.PlanApi()
        self.draft = paths.data_directory() / "auto-rule-drafts.json"

    def tearDown(self):
        for port in (self.scan, self.write, self.execute, self.confirm):
            port.assert_not_called()

    def test_local_native_picks_exact_one_file_and_previews_without_creating_rules(self):
        with patch.object(self.importer, "_read_selected", wraps=self.importer._read_selected) as read:
            result = self.api.preview_rule_draft_backup_import()
        self.picker.assert_called_once_with(2, allow_multiple=False, file_types=("独立规则草稿备份 (*.json)",))
        expected = self.file.parent.resolve(strict=True) / self.file.name
        self.assertTrue(expected.samefile(self.file))
        self.assertEqual([call.args for call in read.call_args_list], [(expected,), (expected,)])
        self.assertEqual((result["status"], result["can_review_count"], result["needs_review_count"], result["persisted"]),
                         ("preview_ready", 1, 1, False))
        self.assertEqual(self.inventory.call_count, 2)
        self.assertNotIn(str(self.tmp), repr(result))
        self.assertEqual(self.file.read_bytes(), self.payload)
        self.assertFalse(self.draft.exists())

    def test_native_picker_short_parent_alias_expands_without_changing_leaf_or_reads(self):
        alias = self.tmp / "RUNNER~1"
        chosen = alias / self.file.name
        self.picker.return_value = [str(chosen)]
        expected = self.file.parent.resolve(strict=True) / self.file.name
        original_resolve = Path.resolve
        calls = []

        def resolve(path, *, strict=False):
            if path == alias:
                calls.append(strict)
                return expected.parent
            return original_resolve(path, strict=strict)

        with patch.object(Path, "resolve", autospec=True, side_effect=resolve), \
                patch.object(self.importer, "_read_selected", wraps=self.importer._read_selected) as read:
            result = self.api.preview_rule_draft_backup_import()
        self.assertEqual(result["status"], "preview_ready")
        self.assertTrue(expected.samefile(self.file))
        self.assertEqual(calls, [True])
        self.assertEqual([call.args for call in read.call_args_list], [(expected,), (expected,)])
        self.picker.assert_called_once_with(2, allow_multiple=False, file_types=("独立规则草稿备份 (*.json)",))

    def test_cancel_hidden_or_invalid_never_reaches_inventory_or_draft_reads(self):
        def hide():
            self.api._display_changed(False)
            self.api._display_changed(True)

        with patch.object(DraftRuleStore, "read") as drafts:
            self.picker.return_value = []
            self.assertEqual(self.api.preview_rule_draft_backup_import()["status"], "cancelled")
            self.picker.side_effect = lambda *_a, **_k: hide() or [str(self.file)]
            self.assertEqual(self.api.preview_rule_draft_backup_import()["reason"], "visible_local_window_required")
            self.picker.side_effect = None
            self.picker.return_value = [str(self.file)]
            self.file.write_bytes(self.payload.replace(b'"version": 1', b'"version": 2', 1))
            self.assertEqual(self.api.preview_rule_draft_backup_import()["reason"], "unsupported_backup_version")
            self.file.write_bytes(b"x" * (MAX_BYTES + 1))
            self.assertEqual(self.api.preview_rule_draft_backup_import()["reason"], "backup_file_unverified")
            drafts.assert_not_called()
        self.inventory.assert_not_called()

    def test_backup_replaced_during_plan_check_or_window_hidden_discards_projection(self):
        def mutate():
            self.file.write_bytes(self.payload + b" ")
            return self.plans

        self.inventory.side_effect = mutate
        self.assertEqual(self.api.preview_rule_draft_backup_import()["reason"], "backup_changed")
        self.file.write_bytes(self.payload)

        def hide():
            self.api._display_changed(False)
            self.api._display_changed(True)
            return self.plans

        self.inventory.side_effect = hide
        self.assertEqual(self.api.preview_rule_draft_backup_import()["reason"], "visible_local_window_required")
        self.assertFalse(self.draft.exists())

    def test_motion_in_plan_inventory_and_existing_drafts_never_assumed_compatible(self):
        raw, _ = DraftRuleStore(self.draft).save(book(), expected=None)
        changed = [{**row, "active": not row["active"]} for row in self.plans]

        def change_drafts():
            self.draft.write_bytes(raw + b"\n")
            return changed

        self.inventory.side_effect = [self.plans, changed]
        first = self.api.preview_rule_draft_backup_import()
        self.assertFalse(first["inventory_verified"])
        self.assertEqual(first["rows"][0]["target_state"], "unverified")
        self.inventory.side_effect = change_drafts
        second = self.api.preview_rule_draft_backup_import()
        self.assertFalse(second["local_drafts_verified"])
        self.assertIn("local_drafts_unverified", second["rows"][0]["issues"])
        self.assertEqual(self.draft.read_bytes(), raw + b"\n")

    def offer(self):
        result = self.api.preview_rule_draft_backup_import()
        self.assertEqual(result["status"], "preview_ready", result)
        self.assertEqual([row["order"] for row in result["rows"] if row.get("editor_load_available")], [1])
        self.assertEqual(result["rows"][0]["local_label"], {"name": "游戏草稿", "filenames": ["game.exe"]})
        self.assertNotIn("local_label", result["rows"][1])
        self.assertNotIn("render.exe", repr(result))
        return result["load_review_id"]

    def test_explicit_selection_releases_only_one_exact_disabled_editor_payload(self):
        token = self.offer()
        loaded = self.api.load_rule_draft_from_backup(token, 1)
        self.assertRegex(loaded.pop("save_id"), r"^[0-9a-f]{32}$")
        self.assertEqual(loaded, {"status": "draft_ready", "read_only": True, "persisted": False,
                         "activation_available": False, "draft_name": "游戏草稿", "draft": {
                         "Enabled": False, "Processes": ["game.exe"], "TargetPlan": B, "Restore": "previous",
                         "RestorePlan": None, "CooldownSeconds": 8, "IntervalSeconds": 4}})
        self.assertEqual(self.inventory.call_count, 4)
        self.assertFalse(self.draft.exists())
        self.assertEqual(self.file.read_bytes(), self.payload)
        self.assertEqual(self.api.load_rule_draft_from_backup(token, 1)["reason"], "review_stale")
        self.assertEqual(self.inventory.call_count, 4)

    def test_explicit_missing_plan_mapping_pins_one_stopped_draft_across_load_and_save(self):
        missing_restore = "44444444-4444-4444-8444-444444444444"
        backup = json.loads(self.payload)
        backup["drafts"]["rules"][0].update(target=C, restore="plan", restore_plan=missing_restore)
        payload = json.dumps(backup).encode()
        self.file.write_bytes(payload)
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]

        def preview():
            note = self.api.preview_rule_draft_backup_import()
            self.assertEqual([row["order"] for row in note["rows"] if row.get("editor_mapping_available")], [1])
            self.assertEqual([(p["id"], p["name"]) for p in note["local_mapping_plans"]], [(A, "日常"), (B, "游戏")])
            self.assertEqual(note["rows"][0]["local_label"], {"name": "游戏草稿", "filenames": ["game.exe"]})
            self.assertFalse(self.draft.exists())
            return note["load_review_id"]

        for target, restore, single in ((C, A, {"target": B}), (B, missing_restore, {"restore_plan": A})):
            row = backup["drafts"]["rules"][0]
            row.update(target=target, restore_plan=restore)
            self.file.write_bytes(json.dumps(backup).encode())
            loaded = self.api.load_mapped_rule_draft_from_backup(preview(), 1, single)
            self.assertEqual((loaded["draft"]["TargetPlan"], loaded["draft"]["RestorePlan"]), (B, A))
        self.file.write_bytes(payload)

        choices = {"target": B, "restore_plan": A}
        # A partial or guessed map, extra fields and the original load route cannot authorize.
        for wrong in ({"target": B}, {**choices, "extra": A}, {**choices, "target": C}):
            self.assertEqual(self.api.load_mapped_rule_draft_from_backup(preview(), 1, wrong)["reason"],
                             "mapping_unverified")
        self.assertEqual(self.api.load_rule_draft_from_backup(preview(), 1)["reason"], "backup_rule_not_loadable")

        ticket = preview()
        self.inventory.return_value = [*self.plans, {"id": C, "name": "原目标返回", "active": False}]
        self.assertEqual(self.api.load_mapped_rule_draft_from_backup(ticket, 1, choices)["reason"], "inventory_changed")
        self.inventory.return_value = self.plans

        def load():
            draft = self.api.load_mapped_rule_draft_from_backup(preview(), 1, choices)
            self.assertEqual((draft["status"], draft["draft_name"]), ("draft_ready", "游戏草稿"))
            self.assertEqual(draft["draft"], {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": B,
                "Restore": "plan", "RestorePlan": A, "CooldownSeconds": 8, "IntervalSeconds": 4})
            self.assertFalse(self.draft.exists())
            return draft

        loaded = load()
        save = self.api.save_loaded_rule_draft_from_backup
        self.assertEqual(save(loaded["save_id"], loaded["draft_name"],
                              {**loaded["draft"], "Processes": ["other.exe"]})["reason"], "mapped_draft_changed")
        loaded = load()
        self.file.write_bytes(payload + b" ")
        self.assertEqual(save(loaded["save_id"], loaded["draft_name"], loaded["draft"])["reason"], "backup_changed")
        self.file.write_bytes(payload)
        loaded = load()
        self.inventory.return_value = [*self.plans, {"id": missing_restore, "name": "原恢复计划返回", "active": False}]
        self.assertEqual(save(loaded["save_id"], loaded["draft_name"], loaded["draft"])["reason"], "inventory_changed")
        self.inventory.return_value = self.plans

        ticket = preview()
        clock[0] = 119
        loaded = self.api.load_mapped_rule_draft_from_backup(ticket, 1, choices)
        clock[0] = 120
        self.assertEqual(save(loaded["save_id"], loaded["draft_name"], loaded["draft"])["reason"], "review_expired")

        loaded = load()
        self.assertEqual(save(loaded["save_id"], loaded["draft_name"], loaded["draft"])["status"], "saved")
        saved, = DraftRuleStore(self.draft).read()[1].rules
        self.assertEqual((saved.name, saved.enabled, saved.target, saved.restore_plan, saved.matches[0].name),
                         ("游戏草稿", False, B, A, "game.exe"))
        self.assertEqual(self.file.read_bytes(), payload)

    def test_full_path_or_wrong_row_can_never_use_a_good_ticket(self):
        token = self.offer()
        self.assertEqual(self.api.load_rule_draft_from_backup(token, 2)["reason"], "backup_rule_not_loadable")
        self.assertEqual(self.api.load_rule_draft_from_backup(token, 1)["reason"], "review_stale")
        self.assertEqual(self.inventory.call_count, 2)
        self.assertFalse(self.draft.exists())

    def batch_fixture(self):
        data = json.loads(self.payload)
        first, path = data["drafts"]["rules"]
        second = {**first, "id": "44444444-4444-4444-8444-444444444444", "name": "第二条",
                  "order": 5, "target": A, "matches": [{"kind": "name", "value": "render.exe"}]}
        data["drafts"]["rules"].append(second)
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.file.write_bytes(payload)
        local = parse_backup(self.payload).book
        local = replace(local, rules=(replace(local.rules[1], order=7),))
        raw, stored = DraftRuleStore(self.draft).save(local, expected=None)
        return raw, stored, payload

    def test_conditional_backup_requires_native_confirmation_and_preserves_exact_rule(self):
        raw, local, payload = self.batch_fixture()
        data = json.loads(payload)
        original = data["drafts"]["rules"][0]
        original.update(condition={"app_match": "foreground", "power": "battery"},
                        target=C, restore="plan", restore_plan=B)
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.file.write_bytes(payload)
        expected = parse_backup(payload).book.rules[0]

        def preview():
            result = self.api.preview_rule_draft_backup_import()
            row = result["rows"][0]
            self.assertEqual(row["condition"], original["condition"])
            self.assertTrue(row["conditional_mapping_available"])
            self.assertNotIn("editor_mapping_available", row)
            self.assertNotIn("local_label", result["rows"][1])
            self.assertFalse(self.api._unknown_state)
            return result["load_review_id"]

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True) as confirm:
            invalid = self.api.save_conditional_rule_draft_backup(preview(), 1, {"target": A, "restore_plan": A})
            self.assertEqual(invalid["reason"], "mapping_unverified")
            confirm.assert_not_called()
        self.assertEqual(self.draft.read_bytes(), raw)

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=False) as confirm:
            ticket = preview()
            self.assertEqual(self.api.save_conditional_rule_draft_backup(ticket, 1, {"target": A})["status"],
                             "cancelled")
            confirm.assert_called_once()
        self.assertEqual(self.draft.read_bytes(), raw)
        self.assertEqual(self.api.save_conditional_rule_draft_backup(ticket, 1, {"target": A})["reason"], "review_stale")

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True) as confirm:
            saved = self.api.save_conditional_rule_draft_backup(preview(), 1, {"target": A})
            confirm.assert_called_once()
            self.assertIn("应用在前台，仅电池", confirm.call_args.args[1])
            self.assertIn(f"{C} → {A}", confirm.call_args.args[1])
        self.assertEqual(saved, {"status": "saved", "persisted": True, "activation_available": False, "count": 1})
        value, stored = DraftRuleStore(self.draft).read()
        self.assertEqual(stored.rules[0], local.rules[0])
        created = stored.rules[1]
        self.assertNotEqual(created.id, expected.id)
        self.assertEqual(created, replace(expected, id=created.id, order=8, target=A))
        prefix, ending = raw.rsplit(b"]", 1)
        self.assertTrue(value.startswith(prefix) and value.endswith(b"]" + ending))
        self.assertEqual(self.file.read_bytes(), payload)

    def test_conditional_original_guid_append_rejects_lost_window_and_path_rows(self):
        data = json.loads(self.payload)
        data["drafts"]["rules"][0]["condition"] = {"app_match": "running", "power": "ac"}
        data["drafts"]["rules"][1]["condition"] = {"app_match": "foreground", "power": "any"}
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.file.write_bytes(payload)
        result = self.api.preview_rule_draft_backup_import()
        self.assertTrue(result["rows"][0]["conditional_save_available"])
        self.assertNotIn("conditional_save_available", result["rows"][1])
        self.assertEqual(self.api.save_conditional_rule_draft_backup(result["load_review_id"], 2)["reason"],
                         "backup_rule_not_loadable")

        def hide_and_show(*_):
            self.api._display_changed(False)
            self.api._display_changed(True)
            return True

        with patch.object(self.api, "_native_rule_session_confirmation", side_effect=hide_and_show):
            result = self.api.preview_rule_draft_backup_import()
            saved = self.api.save_conditional_rule_draft_backup(result["load_review_id"], 1)
            self.assertEqual(saved["reason"], "visible_local_window_required")
        self.assertFalse(self.draft.exists())
        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True):
            result = self.api.preview_rule_draft_backup_import()
            self.assertEqual(self.api.save_conditional_rule_draft_backup(result["load_review_id"], 1)["status"], "saved")
        _, stored = DraftRuleStore(self.draft).read()
        original = parse_backup(payload).book.rules[0]
        self.assertEqual(stored.rules[0], replace(original, id=stored.rules[0].id))
        self.assertEqual(self.file.read_bytes(), payload)

    def test_full_path_native_append_redacts_preview_and_keeps_condition_unbound(self):
        payload = json.loads(self.payload)
        path = payload["drafts"]["rules"][1]
        path.update(condition={"app_match": "foreground", "power": "battery"},
                    target=C, restore="plan", restore_plan=B)
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.file.write_bytes(data)
        original = parse_backup(data).book.rules[1]
        local = parse_backup(self.payload).book
        local = replace(local, rules=(replace(local.rules[0], order=7),))
        raw, stored = DraftRuleStore(self.draft).save(local, expected=None)

        def preview():
            view = self.api.preview_rule_draft_backup_import()
            row = view["rows"][1]
            self.assertTrue(row["path_mapping_available"])
            self.assertNotIn("local_label", row)
            self.assertNotIn("conditional_mapping_available", row)
            self.assertNotIn("private", repr(view).lower())
            self.assertNotIn("render.exe", repr(view).lower())
            return view["load_review_id"]

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=False) as confirm:
            self.assertEqual(self.api.save_path_rule_draft_backup(preview(), 2, {"target": A, "restore_plan": A})["reason"],
                             "mapping_unverified")
            confirm.assert_not_called()
            token = preview()
            self.assertEqual(self.api.save_path_rule_draft_backup(token, 2, {"target": A})["status"], "cancelled")
            confirm.assert_called_once()
        self.assertEqual(self.draft.read_bytes(), raw)
        self.assertEqual(self.api.save_path_rule_draft_backup(token, 2, {"target": A})["reason"], "review_stale")

        def hide_and_show(*_):
            self.api._display_changed(False)
            self.api._display_changed(True)
            return True

        with patch.object(self.api, "_native_rule_session_confirmation", side_effect=hide_and_show):
            saved = self.api.save_path_rule_draft_backup(preview(), 2, {"target": A})
            self.assertEqual(saved["reason"], "visible_local_window_required")
        self.assertEqual(self.draft.read_bytes(), raw)

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True) as confirm, \
                patch("desktop.rules.rule_path_binding.hold_picked_executable") as bind:
            saved = self.api.save_path_rule_draft_backup(preview(), 2, {"target": A})
            bind.assert_not_called()
            confirm.assert_called_once()
            prompt = confirm.call_args.args[1]
            self.assertIn(original.matches[-1].path, prompt)
            self.assertIn("文件名：render.exe", prompt)
            self.assertIn("应用在前台，仅电池", prompt)
            self.assertIn(f"{C} → {A}", prompt)
            self.assertIn("不会打开程序、绑定本机身份", prompt)
        self.assertEqual(saved, {"status": "saved", "persisted": True, "activation_available": False, "count": 1})
        value, book_after = DraftRuleStore(self.draft).read()
        old_row, created = book_after.rules
        self.assertEqual(old_row, stored.rules[0])
        self.assertNotEqual(created.id, original.id)
        self.assertEqual(created, replace(original, id=created.id, target=A, order=8))
        self.assertTrue(all(match.binding is None for match in created.matches))
        prefix, ending = raw.rsplit(b"]", 1)
        self.assertTrue(value.startswith(prefix) and value.endswith(b"]" + ending))
        self.assertEqual(self.file.read_bytes(), data)

    def test_noncanonical_raw_path_is_never_offered_or_dispatched(self):
        payload = json.loads(self.payload)
        edited = payload["drafts"]["rules"][1]
        edited["matches"] = [{"kind": "path", "value": r"C:\Private\Ä\Render.EXE"}]
        with patch.object(self.api, "_native_rule_session_confirmation") as confirm:
            for target, replacements in ((B, None), (C, {"target": A})):
                with self.subTest(target=target):
                    edited["target"] = target
                    self.file.write_bytes(json.dumps(payload).encode())
                    view = self.api.preview_rule_draft_backup_import()
                    self.assertEqual(view["status"], "preview_ready")
                    row = view["rows"][1]
                    self.assertIn("path_spelling_changed", row["issues"])
                    self.assertNotIn("path_save_available", row)
                    self.assertNotIn("path_mapping_available", row)
                    self.assertNotIn("private", repr(view).lower())
                    self.assertNotIn("render.exe", repr(view).lower())
                    # The safe filename row can have a ticket; it cannot speak for this row.
                    ticket = view["load_review_id"]
                    args = (ticket, 2) if replacements is None else (ticket, 2, replacements)
                    self.assertEqual(self.api.save_path_rule_draft_backup(*args)["reason"], "backup_rule_not_loadable")
                    self.assertFalse(self.draft.exists())
                    confirm.assert_not_called()

    def test_full_path_publication_unknown_does_not_replay_or_return_paths(self):
        from core.rules import rule_book as store_module

        # No mapping or condition is needed for a historical literal path rule.
        expected = parse_backup(self.payload).book.rules[1]
        view = self.api.preview_rule_draft_backup_import()
        self.assertTrue(view["rows"][1]["path_save_available"])
        ticket = view["load_review_id"]
        original_write = store_module._write_reviewed_value

        def publish(path, *args, **kwargs):
            original_write(path, *args, **kwargs)
            path.write_bytes(path.read_bytes() + b" ")

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True), \
                patch.object(store_module, "_write_reviewed_value", side_effect=publish):
            result = self.api.save_path_rule_draft_backup(ticket, 2)
        self.assertEqual(result["reason"], "draft_save_unconfirmed")
        self.assertIsNone(result["persisted"])
        self.assertNotIn("private", repr(result).lower())
        self.assertEqual(self.api.save_path_rule_draft_backup(ticket, 2)["reason"], "review_stale")
        _, stored = DraftRuleStore(self.draft).read()
        created, = stored.rules
        self.assertEqual(created, replace(expected, id=created.id, order=1))

    def test_conditional_publication_unknown_is_not_success_or_replayed(self):
        from contextlib import contextmanager
        from core.rules import rule_book as store_module

        payload = json.loads(self.payload)
        payload["drafts"]["rules"][0]["condition"] = {"app_match": "foreground", "power": "ac"}
        self.file.write_bytes(json.dumps(payload).encode())
        write = store_module._write_reviewed_value
        read = store_module._read
        lock = store_module._writer_lock

        for failure in ("different_bytes", "unreadable"):
            with self.subTest(failure=failure):
                self.draft.unlink(missing_ok=True)
                published = [False]
                locked = [False]
                post_reads = []

                @contextmanager
                def tracked_lock(path):
                    with lock(path):
                        locked[0] = True
                        try:
                            yield
                        finally:
                            locked[0] = False

                def publish(path, *args, **kwargs):
                    write(path, *args, **kwargs)
                    published[0] = True
                    if failure == "different_bytes":
                        # Same book, different exact bytes: not a verified publication.
                        path.write_bytes(path.read_bytes() + b" ")

                def readback(path):
                    if published[0]:
                        self.assertTrue(locked[0])
                        post_reads.append(path)
                        if failure == "unreadable":
                            raise OSError("fixture readback failure")
                    return read(path)

                result = self.api.preview_rule_draft_backup_import()
                ticket = result["load_review_id"]
                with patch.object(self.api, "_native_rule_session_confirmation", return_value=True) as confirm, \
                        patch.object(store_module, "_writer_lock", side_effect=tracked_lock), \
                        patch.object(store_module, "_write_reviewed_value", side_effect=publish), \
                        patch.object(store_module, "_read", side_effect=readback):
                    saved = self.api.save_conditional_rule_draft_backup(ticket, 1)
                    confirm.assert_called_once()
                    self.assertEqual(saved["reason"], "draft_save_unconfirmed")
                    self.assertIsNone(saved["persisted"])
                    self.assertIs(saved["read_only"], False)
                    self.assertEqual(post_reads, [self.draft])
                    self.assertEqual(self.api.save_conditional_rule_draft_backup(ticket, 1)["reason"], "review_stale")

                _, stored = DraftRuleStore(self.draft).read()
                self.assertEqual(len(stored.rules), 1)
                self.assertIs(stored.rules[0].enabled, False)
                self.assertEqual(stored.rules[0].condition.app_match, "foreground")

    def test_locally_confirmed_batch_appends_only_selected_exact_rules_atomically(self):
        raw, local, payload = self.batch_fixture()
        result = self.api.preview_rule_draft_backup_import()
        self.assertEqual(result["batch"], {"orders": [1, 5], "limit": 2, "interval_seconds": 4})
        self.assertEqual(result["rows"][-1]["local_label"], {"name": "第二条", "filenames": ["render.exe"]})
        self.assertNotIn("local_label", result["rows"][1])
        token = result["load_review_id"]

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True) as confirm:
            saved = self.api.save_rule_draft_backup_batch(token, [5, 1])
            self.assertIn("（1、5）追加 2 条", confirm.call_args.args[1])
            self.assertIn("4 秒", confirm.call_args.args[1])
            confirm.assert_called_once()
        self.assertEqual(saved, {"status": "saved", "persisted": True, "activation_available": False, "count": 2})
        value, stored = DraftRuleStore(self.draft).read()
        self.assertEqual(stored.rules[0], local.rules[0])
        self.assertEqual([(row.order, row.name, row.matches[0].name, row.enabled) for row in stored.rules[1:]],
                         [(8, "游戏草稿", "game.exe", False), (9, "第二条", "render.exe", False)])
        prefix, ending = raw.rsplit(b"]", 1)
        self.assertTrue(value.startswith(prefix) and value.endswith(b"]" + ending))
        self.assertEqual(self.file.read_bytes(), payload)
        self.assertEqual(self.api.save_rule_draft_backup_batch(token, [1, 5])["reason"], "review_stale")

    def test_batch_has_no_partial_save_on_bad_selection_cancel_or_evidence_change(self):
        raw, _, payload = self.batch_fixture()
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]

        def mutate():
            self.file.write_bytes(payload + b" ")
            return True

        def expire():
            clock[0] = 120
            return True

        for orders, confirmation, reason in (
                ([1, 2], None, "backup_batch_not_loadable"),
                ([1, 1], None, "backup_batch_not_loadable"),
                ([1, 5], lambda: False, "selection_cancelled"),
                ([1, 5], mutate, "backup_changed"),
                ([1, 5], expire, "review_expired")):
            with self.subTest(reason=reason):
                self.file.write_bytes(payload)
                clock[0] = 0
                ticket = self.api.preview_rule_draft_backup_import()["load_review_id"]
                with patch.object(self.api, "_native_rule_session_confirmation",
                                  side_effect=lambda *_: confirmation()) as confirm:
                    rejected = self.api.save_rule_draft_backup_batch(ticket, orders)
                    self.assertEqual(confirm.call_count, int(confirmation is not None))
                self.assertEqual(rejected["reason"], reason)
                self.assertIs(rejected["persisted"], False)
                self.assertEqual(self.draft.read_bytes(), raw)
                self.assertEqual(self.api.save_rule_draft_backup_batch(ticket, [1, 5])["reason"], "review_stale")
        self.file.write_bytes(payload)
        ticket = self.api.preview_rule_draft_backup_import()["load_review_id"]
        fsync = os.fsync

        def hide_after_flush(fd):
            fsync(fd)
            self.api._display_changed(False)
            self.api._display_changed(True)

        with patch.object(self.api, "_native_rule_session_confirmation", return_value=True), \
                patch.object(os, "fsync", side_effect=hide_after_flush):
            rejected = self.api.save_rule_draft_backup_batch(ticket, [1, 5])
        self.assertEqual(rejected["reason"], "visible_local_window_required")
        self.assertIs(rejected["persisted"], False)
        self.assertEqual(self.draft.read_bytes(), raw)
        self.assertFalse(list(self.draft.parent.glob("*.tmp")))

    def test_any_import_evidence_change_blocks_load_without_overwriting(self):
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]

        def hide_and_open():
            self.api._display_changed(False)
            self.api._display_changed(True)

        for reason, change in (("backup_changed", lambda: self.file.write_bytes(self.payload + b" ")),
                               ("inventory_changed", lambda: self.inventory.configure_mock(return_value=[
                                   {**row,"active": not row["active"]} for row in self.plans])),
                               ("drafts_changed", lambda: DraftRuleStore(self.draft).save(book(), expected=None)),
                               ("visible_local_window_required", hide_and_open),
                               ("review_expired", lambda: clock.__setitem__(0, 120))):
            with self.subTest(reason=reason):
                self.file.write_bytes(self.payload)
                self.inventory.return_value = self.plans
                self.draft.unlink(missing_ok=True)
                clock[0] = 0
                token = self.offer()
                change()
                before = self.draft.read_bytes() if self.draft.exists() else None
                result = self.api.load_rule_draft_from_backup(token, 1)
                self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
                self.assertNotIn("draft", result)
                self.assertFalse(result["persisted"])
                self.assertEqual(self.draft.read_bytes() if self.draft.exists() else None, before)
                self.assertEqual(self.api.load_rule_draft_from_backup(token, 1)["reason"], "review_stale")

    def test_initial_id_conflict_private_title_and_unrepresentable_hidden_fallback_are_read_only(self):
        for condition in ("id", "title", "fallback"):
            with self.subTest(condition=condition):
                self.draft.unlink(missing_ok=True)
                source = json.loads(self.payload)
                if condition == "id":
                    DraftRuleStore(self.draft).save(book(), expected=None)
                elif condition == "title":
                    source["drafts"]["rules"] = source["drafts"]["rules"][:1]
                    source["drafts"]["rules"][0]["name"] = r"C:\Private\old name"
                else:
                    source["drafts"]["rules"] = source["drafts"]["rules"][:1]
                    source["drafts"]["rules"][0]["restore_plan"] = C
                self.file.write_bytes(json.dumps(source).encode())
                view = self.api.preview_rule_draft_backup_import()
                self.assertEqual(view["can_review_count"], 0)
                self.assertNotIn("load_review_id", view)
                self.assertNotIn("local_label", view["rows"][0])
                self.assertIn("local_id_conflict" if condition == "id" else "editor_cannot_preserve",
                              view["rows"][0]["issues"])

    def test_cooperating_writer_after_last_backup_read_cannot_yield_a_load_receipt(self):
        token = self.offer()
        original = self.importer._read_selected

        def change_after_read(path):
            evidence = original(path)
            # A distinct store instance uses the same file lock protocol;
            # it is not a writer protected only by the PlanApi instance.
            DraftRuleStore(self.draft).save(book(), expected=None)
            return evidence

        with patch.object(self.importer, "_read_selected", side_effect=change_after_read):
            result = self.api.load_rule_draft_from_backup(token, 1)
        self.assertEqual(result["reason"], "drafts_changed")
        self.assertNotIn("draft", result)
        self.assertNotIn("save_id", result)
        self.assertEqual(DraftRuleStore(self.draft).read()[1], book())

    def _existing_at(self, order):
        row = {"id": "CAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA", "name": "旧草稿原样保留", "enabled": False,
               "order": order, "matches": [{"kind": "name", "value": "Old.EXE"}], "target": B,
               "restore": "previous", "restore_plan": None, "cooldown": 7}
        raw = (json.dumps({"rules": [row], "version": 1, "interval_seconds": 4},
                          ensure_ascii=False, indent=4) + "\n").encode()
        self.draft.parent.mkdir(parents=True, exist_ok=True)
        self.draft.write_bytes(raw)
        return raw

    def _save_loaded(self, loaded):
        return self.api.save_loaded_rule_draft_from_backup(loaded["save_id"], loaded["draft_name"], loaded["draft"])

    def test_explicit_migration_append_uses_only_queue_tail_and_preserves_existing_bytes(self):
        old_raw = self._existing_at(31)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        self.assertEqual(loaded["status"], "draft_ready")
        self.assertEqual(self.draft.read_bytes(), old_raw)
        saved = self._save_loaded(loaded)
        self.assertEqual((saved["status"], saved["persisted"], saved["activation_available"]), ("saved", True, False))
        after = self.draft.read_bytes()
        array_end = old_raw.rfind(b"]")
        self.assertTrue(after.startswith(old_raw[:array_end]))
        self.assertTrue(after.endswith(old_raw[array_end:]))
        before_row, = json.loads(old_raw)["rules"]
        old_again, new = json.loads(after)["rules"]
        self.assertEqual(old_again, before_row)
        self.assertEqual((new["order"], new["enabled"], new["matches"], new["target"]),
                         (32, False, [{"kind": "name", "value": "game.exe"}], B))
        self.assertNotEqual(new["id"].casefold(), before_row["id"].casefold())
        self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")

    def test_order_32_does_not_compact_or_publish_during_explicit_migration_save(self):
        original = self._existing_at(32)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        with patch.object(os, "replace", wraps=os.replace) as replace_file:
            result = self._save_loaded(loaded)
        self.assertEqual((result["status"], result["reason"], result["persisted"]), ("blocked", "no_tail_rule_order", False))
        replace_file.assert_not_called()
        self.assertEqual(self.draft.read_bytes(), original)

    def test_name_conflict_can_be_corrected_manually_once_in_same_editor(self):
        original = self._existing_at(31)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        conflicting = {**loaded, "draft_name": "旧草稿原样保留"}
        with patch.object(os, "replace", wraps=os.replace) as replace_file:
            rejected = self._save_loaded(conflicting)
            self.assertEqual((rejected["reason"], rejected["persisted"]), ("draft_name_conflict", False))
            retry = rejected["retry_save_id"]
            self.assertNotEqual(retry, loaded["save_id"])
            self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")
            replace_file.assert_not_called()
            self.assertEqual(self.draft.read_bytes(), original)
            self.assertEqual(self._save_loaded({**loaded, "save_id": retry})["status"], "saved")
            self.assertEqual(self._save_loaded({**loaded, "save_id": retry})["reason"], "review_stale")
            replace_file.assert_called_once()
        old, added = json.loads(self.draft.read_bytes())["rules"]
        self.assertEqual(old, json.loads(original)["rules"][0])
        self.assertEqual((added["name"], added["order"], added["enabled"]), (loaded["draft_name"], 32, False))

    def test_correctable_conflict_cannot_renew_or_extend_the_save_window(self):
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]
        original = self._existing_at(31)
        for expiry in (False, True):
            with self.subTest(expiry=expiry):
                clock[0] = 0
                loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
                conflict = {**loaded, "draft_name": "旧草稿原样保留"}
                clock[0] = 119
                first = self._save_loaded(conflict)
                clock[0] = 120 if expiry else 119
                second = self._save_loaded({**conflict, "save_id": first["retry_save_id"]})
                self.assertEqual(second["reason"], "review_expired" if expiry else "draft_name_conflict")
                self.assertNotIn("retry_save_id", second)
                self.assertEqual(self.draft.read_bytes(), original)

    def test_evidence_change_during_final_conflict_check_never_issues_retry(self):
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]
        original_read = self.importer._read_selected
        for reason in ("visible_local_window_required", "review_expired", "drafts_changed", "backup_changed"):
            with self.subTest(reason=reason):
                self.file.write_bytes(self.payload)
                original = self._existing_at(31)
                clock[0] = 0
                loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
                count = 0

                def change(path):
                    nonlocal count
                    count += 1
                    if count == 2:
                        if reason == "visible_local_window_required":
                            self.api._display_changed(False)
                            self.api._display_changed(True)
                        elif reason == "review_expired":
                            clock[0] = 120
                        elif reason == "drafts_changed":
                            self.draft.write_bytes(original + b"\n")
                        else:
                            self.file.write_bytes(self.payload + b" ")
                    return original_read(path)

                with patch.object(self.importer, "_read_selected", side_effect=change), patch.object(os, "replace") as replace_file:
                    reply = self._save_loaded({**loaded, "draft_name": "旧草稿原样保留"})
                self.assertEqual(reply["reason"], reason)
                self.assertNotIn("retry_save_id", reply)
                self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")
                replace_file.assert_not_called()
                self.assertEqual(self.draft.read_bytes(), original + (b"\n" if reason == "drafts_changed" else b""))

    def test_exclusive_scratch_name_collision_keeps_both_original_files_intact(self):
        original = self._existing_at(31)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        scratch = self.draft.with_name(f".{self.draft.name}.reserved.tmp")
        scratch.write_bytes(b"other application's exact bytes\x00\xff")
        with patch("core.rules.rule_book.uuid4", return_value=SimpleNamespace(hex="reserved")), patch.object(os, "replace") as replace_file:
            result = self._save_loaded(loaded)
        self.assertEqual(result["reason"], "draft_save_unconfirmed")
        self.assertNotIn("retry_save_id", result)
        self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")
        replace_file.assert_not_called()
        self.assertEqual(self.draft.read_bytes(), original)
        self.assertEqual(scratch.read_bytes(), b"other application's exact bytes\x00\xff")

    def test_changed_scratch_identity_is_neither_published_nor_deleted(self):
        original = self._existing_at(31)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        original_read = self.importer._read_selected
        scratch = self.draft.with_name(f".{self.draft.name}.reserved.tmp")
        renamed = scratch.with_suffix(".moved")

        def change(path):
            if scratch.exists():
                scratch.rename(renamed)
                scratch.write_bytes(b"replacement scratch stays untouched\x00")
            return original_read(path)

        with (patch("core.rules.rule_book.uuid4", return_value=SimpleNamespace(hex="reserved")),
              patch.object(self.importer, "_read_selected", side_effect=change), patch.object(os, "replace") as replace_file):
            result = self._save_loaded(loaded)
        self.assertEqual(result["reason"], "draft_scratch_cleanup_unconfirmed")
        self.assertNotIn("retry_save_id", result)
        self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")
        replace_file.assert_not_called()
        self.assertEqual(self.draft.read_bytes(), original)
        self.assertEqual(scratch.read_bytes(), b"replacement scratch stays untouched\x00")
        self.assertTrue(renamed.is_file())

    def test_ambiguous_os_result_never_claims_no_save_or_allows_another(self):
        original = self._existing_at(31)
        loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)
        real_replace = os.replace

        def uncertain(source, destination):
            real_replace(source, destination)
            raise OSError("test: publication outcome not acknowledged")

        with patch.object(os, "replace", side_effect=uncertain) as write:
            result = self._save_loaded(loaded)
            self.assertEqual(self._save_loaded(loaded)["reason"], "review_stale")
        write.assert_called_once()
        self.assertEqual(result["reason"], "draft_scratch_cleanup_unconfirmed")
        self.assertIsNone(result["persisted"])
        self.assertNotIn("retry_save_id", result)
        old, added = json.loads(self.draft.read_bytes())["rules"]
        self.assertEqual(old, json.loads(original)["rules"][0])
        self.assertEqual((added["name"], added["enabled"]), (loaded["draft_name"], False))

    def test_late_external_draft_or_plan_change_does_not_publish_during_explicit_save(self):
        original_fsync = os.fsync
        for reason in ("drafts_changed", "inventory_changed"):
            with self.subTest(reason=reason):
                old_raw = self._existing_at(31)
                self.inventory.return_value = self.plans
                loaded = self.api.load_rule_draft_from_backup(self.offer(), 1)

                def change(descriptor):
                    original_fsync(descriptor)
                    if reason == "drafts_changed":
                        self.draft.write_bytes(old_raw + b"\n")
                    else:
                        self.inventory.return_value = self.plans[:1]

                with patch.object(os, "fsync", side_effect=change), patch.object(os, "replace", wraps=os.replace) as replace_file:
                    result = self._save_loaded(loaded)
                replace_file.assert_not_called()
                self.assertEqual(result["reason"], reason)
                self.assertEqual(self.draft.read_bytes(), old_raw + (b"\n" if reason == "drafts_changed" else b""))
