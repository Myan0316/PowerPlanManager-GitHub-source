import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import support
import elevation_support as es
from core.platform import elevation

try:
    from desktop.app import api as api_module
except ModuleNotFoundError as error:
    if error.name != "webview":
        raise
    # A non-native test runner may have no pywebview installed. Satisfy just
    # this import without installing the behavioral fixture process-wide.
    placeholder = types.ModuleType("webview")
    placeholder.windows = []
    sys.modules["webview"] = placeholder
    try:
        from desktop.app import api as api_module
    finally:
        if sys.modules.get("webview") is placeholder:
            del sys.modules["webview"]


class FakeWindow:
    def __init__(self):
        self.confirm_close = False
        self.dialog_result = []
        self.confirm = True
        self.dialogs = []

    def create_file_dialog(self, *args, **kwargs):
        self.dialogs.append((args, kwargs))
        return list(self.dialog_result)

    def create_confirmation_dialog(self, title, text):
        self.dialogs.append((title, text))
        return self.confirm


class PlanApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        # Discovery can import a real, windowless webview before this module
        # (e.g. for CPU topology). Only this test's PlanApi uses the fake.
        self.window = FakeWindow()
        bridge = types.SimpleNamespace(windows=[self.window], FileDialog=types.SimpleNamespace(SAVE=1, OPEN=2))
        self.enterContext(patch.object(api_module, "webview", bridge))
        self.api = api_module.PlanApi()

    def test_authorization_status_keeps_token_read_failure_distinct(self):
        native = api_module.elevation
        with patch.object(native, "ENTRY_AUTHORIZATION_AVAILABLE", False):
            for observed, elevated in ((False, False), (True, True),
                                       (native.ElevationError("private token detail"), None)):
                with self.subTest(elevated=elevated), patch.object(
                        native, "is_process_elevated",
                        side_effect=[observed]) as token:
                    self.assertEqual(self.api.authorization_status(),
                                     {"available": False, "policy": "onSave",
                                      "expires": None, "elevated": elevated})
                    token.assert_called_once_with()

    def test_appearance_workspace_changes_revoke_priority_view_and_unused_tickets(self):
        from desktop.scheduling.app_priority_inspector import PriorityInspector

        for close_result in (True, False):
            with self.subTest(close_result=close_result):
                win = Mock()
                win.open.return_value, win.identity.return_value = 77, (31, 19)
                win.priority.return_value, win.close.return_value = 0x20, close_result
                derive = Mock(return_value=[(1, 2, 31, "owned.exe", "Owned")])
                self.api._priority_inspector = PriorityInspector(native=lambda: win, enumerate_windows=derive,
                                                                  make_timer=Mock())

                def preference(workspace):
                    return {"value": {"Workspace": workspace, "Mode": "system", "Accent": "blue"}}

                with patch.object(api_module, "execute", side_effect=[
                        preference("pro"), preference("pro"), preference("normal"), preference("pro")]) as execute:
                    self.assertEqual(self.api.operation("appearance", {})["value"]["Workspace"], "pro")
                    derive.assert_not_called()  # Startup loadTheme remains presentation only.
                    ticket = self.api.prepare_priority_scan()["ticket"]
                    view = self.api.list_priority_apps(ticket)["view"]
                    unused = self.api.prepare_priority_scan()["ticket"]
                    self.api.operation("appearance", {})
                    self.assertEqual(self.api.read_app_priority(view, 0)["priority"], "normal")
                    win.close.assert_not_called()
                    self.assertEqual(self.api.operation("appearance", {})["value"]["Workspace"], "normal")
                    self.assertEqual(self.api.operation("appearance", {})["value"]["Workspace"], "pro")
                    win.close.assert_called_once_with(77)
                    refused = {"status": "unavailable"}
                    if not close_result:
                        refused["reason"] = "cleanup_unconfirmed"
                    self.assertEqual(self.api.list_priority_apps(unused), refused)
                    self.assertEqual(self.api.read_app_priority(view, 0), refused)
                    self.assertEqual(self.api.read_app_default_cpu_sets(view, 0), refused)
                    self.assertEqual(self.api.read_app_hard_affinity(view, 0), refused)
                    win.open.assert_called_once()
                    win.priority.assert_called_once_with(77)
                    self.assertEqual([call.args for call in execute.call_args_list], [("appearance",)] * 4)

    def test_guided_draft_uses_only_the_explicit_plan_and_never_dispatches_writes(self):
        with patch("core.assistant.read_queries.ReadOnlyQueries") as reader, patch.object(api_module, "execute") as execute:
            report = {"status": "available", "plan_id": es.PLAN_A, "settings": []}
            reader.return_value.list_power_settings.return_value = report
            with self.assertRaises(ValueError):
                self.api.list_draft_parameters_locally(None)
            reader.return_value.list_power_settings.assert_not_called()
            self.assertIs(self.api.list_draft_parameters_locally(es.PLAN_A.upper()), report)
            reader.return_value.list_power_settings.assert_called_once_with(es.PLAN_A)
            execute.assert_not_called()

    def test_auto_rule_preview_proves_one_local_snapshot_without_writes_or_config_changes(self):
        first = [{"id": es.PLAN_A, "name": "基底", "active": True},
                 {"id": es.PLAN_B, "name": "游戏", "active": False}]
        valid = {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B, "Restore": "previous"}
        with patch.object(api_module.power_plans, "list_plans", return_value=first), \
                patch.object(api_module.processes, "process_names", return_value={"game.exe"}) as names, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save:
            result = self.api.preview_auto_rule(valid)
            self.assertEqual((result["status"], result["target"], result["restore_target"]),
                             ("switch", es.PLAN_B, es.PLAN_A))
            self.assertTrue(result["simulated_enable"])
            self.assertTrue(result["read_only"])
            names.assert_called_once_with()
            activate.assert_not_called()
            save.assert_not_called()
            self.assertFalse(self.api._settings["AutoSwitch"]["Enabled"])

    def test_saving_named_independent_draft_never_updates_live_rule(self):
        draft = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B,
                 "Restore": "previous", "IntervalSeconds": 5}
        active_before = self.api._settings["AutoSwitch"].copy()
        live_file = api_module.app_settings.settings_file()
        live_file.parent.mkdir(parents=True, exist_ok=True)
        original = b'{ "AutoSwitch": { "Enabled": false } }\n'
        live_file.write_bytes(original)
        with patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save:
            saved = self.api.save_auto_rule_draft("游戏测试", draft)
            self.assertFalse(saved["rules"][0]["enabled"])
            self.assertEqual(saved["rules"][0]["target"], es.PLAN_B)
            self.assertEqual({**saved, "condition_preview_available": True}, self.api.list_auto_rule_drafts())
            with self.assertRaisesRegex(ValueError, "同名"):
                self.api.save_auto_rule_draft(" 游戏测试 ", draft)
            with self.assertRaisesRegex(ValueError, "共用"):
                self.api.save_auto_rule_draft("另一条", {**draft, "IntervalSeconds": 4})
            self.assertEqual({**saved, "condition_preview_available": True}, self.api.list_auto_rule_drafts())
            self.assertEqual(self.api._settings["AutoSwitch"], active_before)
            self.assertEqual(live_file.read_bytes(), original)
            activate.assert_not_called()
            save.assert_not_called()

    def test_local_path_draft_preserves_exact_kind_and_never_enters_runtime(self):
        path = r"C:\Local\PrivateGames\GAME.exe"
        draft = {"Paths": [path], "FileNames": [], "TargetPlan": es.PLAN_B,
                 "Restore": "previous", "RestorePlan": None, "CooldownSeconds": 8, "IntervalSeconds": 4}
        legacy = self.api.save_auto_rule_draft("文件名规则", {"Enabled": False, "Processes": ["game.exe"],
                                                        "TargetPlan": es.PLAN_B})
        live_before = self.api._settings["AutoSwitch"].copy()
        store = self.api._rule_backup_source()
        with patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.processes, "process_names") as scan, \
                patch.object(api_module.app_settings, "save_settings") as save:
            saved = self.api.save_auto_rule_path_draft("仅本地路径", draft)
            self.assertEqual(saved["status"], "saved")
            self.assertIs(saved["activation_available"], False)
            self.assertEqual(saved["rules"][0], legacy["rules"][0])
            self.assertEqual(saved["rules"][1]["matches"], [{"kind": "path", "value": path.lower()}])
            self.assertIs(saved["rules"][1]["enabled"], False)
            raw = store.read_bytes()
            for invalid in ({**draft, "Paths": ["game.exe"]},
                            {**draft, "Paths": [path, path.lower()]}, {**draft, "Enabled": True}):
                with self.assertRaises(ValueError):
                    self.api.save_auto_rule_path_draft("无效", invalid)
                self.assertEqual(store.read_bytes(), raw)
            flush = os.fsync

            def hide_and_show(fd):
                flush(fd)
                self.api._display_changed(False)
                self.api._display_changed(True)

            with patch("core.rules.rule_book.os.fsync", side_effect=hide_and_show):
                with self.assertRaisesRegex(ValueError, "窗口状态已变化"):
                    self.api.save_auto_rule_path_draft("迟到", draft)
            self.assertEqual(store.read_bytes(), raw)
            self.api._display_changed(False)
            with self.assertRaisesRegex(ValueError, "可见"):
                self.api.save_auto_rule_path_draft("隐藏", draft)
            self.assertEqual(store.read_bytes(), raw)
            self.assertEqual(self.api._settings["AutoSwitch"], live_before)
            activate.assert_not_called()
            scan.assert_not_called()
            save.assert_not_called()

    def test_delete_stopped_draft_requires_local_confirmation_exact_revision_and_visible_publication(self):
        name_draft = {"Processes": ["game.exe"], "TargetPlan": es.PLAN_B}
        path_draft = {"Paths": [r"C:\Local\Private\game.exe"], "FileNames": [], "TargetPlan": es.PLAN_B,
                      "Restore": "previous", "RestorePlan": None, "CooldownSeconds": 8, "IntervalSeconds": 4}
        self.api.save_auto_rule_draft("保留第一份", name_draft)
        self.api.save_auto_rule_path_draft("删除路径草稿", path_draft)
        view = self.api.save_auto_rule_draft("保留第三份", name_draft)
        ident = view["rules"][1]["id"]
        delete = lambda revision: self.api.delete_auto_rule_draft_locally(ident, revision)
        store = self.api._rule_backup_source()
        original = store.read_bytes()
        staged = store.with_name("staged-auto-rules.json")
        staged.write_bytes(b"existing staged configuration")
        old_rule = self.api._settings["AutoSwitch"].copy()
        self.assertEqual(delete("0" * 64), {"status": "changed"})
        self.api._unknown_state = True
        self.assertEqual(delete(view["revision"]), {"status": "blocked"})
        self.api._unknown_state = False
        self.assertEqual(self.window.dialogs, [])
        self.window.confirm = False
        self.assertEqual(delete(view["revision"]), {"status": "cancelled"})
        self.assertNotIn("Private", self.window.dialogs[-1][1])
        self.assertEqual(store.read_bytes(), original)
        self.window.confirm = True

        def externally_edit(_title, _text):
            store.write_bytes(original + b"\n")
            return True

        with patch.object(self.window, "create_confirmation_dialog", side_effect=externally_edit):
            self.assertEqual(delete(view["revision"]), {"status": "changed"})
        self.assertEqual(store.read_bytes(), original + b"\n")
        current = self.api.list_auto_rule_drafts()

        flush = os.fsync

        def hide_and_show(fd):
            flush(fd)
            self.api._display_changed(False)
            self.api._display_changed(True)

        with patch("core.rules.rule_book.os.fsync", side_effect=hide_and_show):
            self.assertEqual(delete(current["revision"]), {"status": "changed"})
        self.assertEqual(store.read_bytes(), original + b"\n")
        with patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save, \
                patch.object(self.api._switcher, "status") as runtime:
            result = delete(current["revision"])
            persisted = self.api.list_auto_rule_drafts()
            self.assertEqual(result, {"status": "deleted", "deleted_id": ident, "revision": persisted["revision"]})
            self.assertEqual(persisted["rules"], [view["rules"][0], view["rules"][2]])
            self.assertEqual(staged.read_bytes(), b"existing staged configuration")
            self.assertEqual(self.api._settings["AutoSwitch"], old_rule)
            activate.assert_not_called()
            save.assert_not_called()
            runtime.assert_not_called()

    def test_edit_one_stopped_rule_keeps_identity_and_rejects_stale_or_hidden_save(self):
        named = {"Processes": ["keep.exe"], "TargetPlan": es.PLAN_B}
        self.api.save_auto_rule_draft("保留的草稿", named)
        original_path = r"C:\Local\Private\game.exe"
        other_path = r"C:\Render\loader.exe"
        fields = {"Paths": [original_path, other_path], "FileNames": ["loader.exe"], "TargetPlan": es.PLAN_B,
                  "Restore": "previous", "RestorePlan": None, "CooldownSeconds": 8, "IntervalSeconds": 4}
        before = self.api.save_auto_rule_path_draft("原有路径草稿", fields)
        base, selected = before["rules"]
        desired = {**fields, "CooldownSeconds": 13}
        file = self.api._rule_backup_source()
        raw = file.read_bytes()
        old_live = self.api._settings["AutoSwitch"].copy()
        staged = file.with_name("staged-auto-rules.json")
        staged.write_bytes(b"current staged candidate")
        update = self.api.update_auto_rule_draft_locally
        rule_id, revision = selected["id"], before["revision"]
        self.assertEqual(update(rule_id, "0" * 64, "更新名称", desired), {"status": "changed"})
        self.assertEqual(update(rule_id, revision, "更新名称", {**desired, "Paths": []}), {"status": "invalid"})
        self.assertEqual(update(rule_id, revision, "更新名称", {
            **desired, "Paths": [other_path], "FileNames": ["loader.exe", " GAME.EXE "],
        }), {"status": "path_downgrade"})
        self.assertEqual(update(rule_id, revision, base["name"], desired), {"status": "name_conflict"})
        self.assertEqual(update(rule_id, revision, selected["name"], fields),
                         {"status": "unchanged", "updated_id": rule_id, "revision": revision})
        self.assertEqual(self.window.dialogs, [])
        self.window.confirm = False
        self.assertEqual(update(rule_id, revision, "更新名称", desired), {"status": "cancelled"})
        self.assertNotIn(original_path, self.window.dialogs[-1][1])
        self.assertEqual(file.read_bytes(), raw)
        self.window.confirm = True
        flush = os.fsync

        def hide_and_show(fd):
            flush(fd)
            self.api._display_changed(False)
            self.api._display_changed(True)

        with patch("core.rules.rule_book.os.fsync", side_effect=hide_and_show):
            self.assertEqual(update(rule_id, revision, "更新名称", desired), {"status": "changed"})
        self.assertEqual(file.read_bytes(), raw)
        with patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.processes, "process_names") as scan, \
                patch.object(api_module.app_settings, "save_settings") as save:
            result = update(rule_id, revision, "更新名称", desired)
            expected_row = {**selected, "name": "更新名称", "cooldown": 13}
            view = self.api.list_auto_rule_drafts()
            self.assertEqual(result, {"status": "updated", "updated_id": rule_id,
                                      "revision": view["revision"], "draft": expected_row})
            self.assertEqual(view["rules"], [base, expected_row])
            result = update(base["id"], view["revision"], base["name"],
                            {**fields, "Paths": [], "FileNames": ["new.exe"]})
            expected_name = {**base, "matches": [{"kind":"name", "value":"new.exe"}]}
            self.assertEqual(result["draft"], expected_name)
            self.assertEqual(self.api.list_auto_rule_drafts()["rules"], [expected_name, expected_row])
            self.assertEqual(self.api._settings["AutoSwitch"], old_live)
            self.assertEqual(staged.read_bytes(), b"current staged candidate")
            activate.assert_not_called()
            scan.assert_not_called()
            save.assert_not_called()

    def test_move_rule_priority_keeps_disabled_contents_and_rejects_stale_or_invalid_moves(self):
        game = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B,
                "Restore": "plan", "RestorePlan": es.PLAN_C, "CooldownSeconds": 13}
        render = {"Enabled": False, "Processes": ["render.exe"], "TargetPlan": es.PLAN_C}
        first = self.api.save_auto_rule_draft("游戏", game)
        before = self.api.save_auto_rule_draft("渲染", render)
        high, low = before["rules"]
        active_before = self.api._settings["AutoSwitch"].copy()
        book = Path(self.temp.name) / "PowerPlanManager" / "auto-rule-drafts.json"
        raw = book.read_bytes()
        with patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save, \
                patch.object(self.api._switcher, "status") as live:
            for ident, direction, revision in ((low["id"], "up", first["revision"]),
                                               (low["id"], "up", None), (low["id"], "up", "x" * 64),
                                               (low["id"], {}, before["revision"]),
                                               (high["id"], "up", before["revision"]),
                                               (low["id"], "down", before["revision"]),
                                               (es.PLAN_A, "up", before["revision"])):
                with self.subTest(ident=ident, direction=direction, revision=revision), self.assertRaises(ValueError):
                    self.api.move_auto_rule_draft(ident, direction, revision)
                self.assertEqual(book.read_bytes(), raw)
            moved = self.api.move_auto_rule_draft(low["id"], "up", before["revision"])
            self.assertEqual(moved["rules"], [{**low, "order": 1}, {**high, "order": 2}])
            self.assertNotEqual(moved["revision"], before["revision"])
            self.assertEqual(self.api.list_auto_rule_drafts(), {**moved, "condition_preview_available": True})
            with self.assertRaisesRegex(ValueError, "列表已变化"):
                self.api.move_auto_rule_draft(low["id"], "down", before["revision"])
            self.assertEqual(self.api.list_auto_rule_drafts(), {**moved, "condition_preview_available": True})
            restored = self.api.move_auto_rule_draft(low["id"], "down", moved["revision"])
            self.assertEqual(restored["rules"], before["rules"])
            live.assert_not_called()
            activate.assert_not_called()
            save.assert_not_called()
        self.assertFalse(any(rule["enabled"] for rule in moved["rules"]))
        self.assertEqual(self.api._settings["AutoSwitch"], active_before)

    def test_saving_appends_after_sparse_priorities_even_at_last_numeric_slot(self):
        from core.rules.rule_book import DraftRuleStore, MAX_RULES, parse_book, to_object

        draft = {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B}
        self.api.save_auto_rule_draft("第一份", draft)
        self.api.save_auto_rule_draft("第二份", draft)
        store = DraftRuleStore(Path(self.temp.name) / "PowerPlanManager" / "auto-rule-drafts.json")
        previous, book = store.read()
        sparse = to_object(book)
        sparse["rules"][0]["order"], sparse["rules"][1]["order"] = 4, MAX_RULES
        store.save(parse_book(sparse), expected=previous)
        appended = self.api.save_auto_rule_draft("新增草稿", draft)
        self.assertEqual([(row["order"], row["name"]) for row in appended["rules"]],
                         [(1, "第一份"), (2, "第二份"), (3, "新增草稿")])

    def test_saved_configuration_review_orders_target_recovery_and_path_findings_without_writes(self):
        from core.rules.rule_book import DraftRuleStore, parse_book, to_object

        self.api.save_auto_rule_draft("游戏", {"Enabled": True, "Processes": ["game.exe"],
                                      "TargetPlan": es.PLAN_B, "Restore": "previous"})
        self.api.save_auto_rule_draft("渲染", {"Enabled": False, "Processes": ["render.exe"],
                                      "TargetPlan": es.PLAN_C, "Restore": "plan", "RestorePlan": es.PLAN_C,
                                      "CooldownSeconds": 19})
        store = DraftRuleStore(Path(self.temp.name) / "PowerPlanManager" / "auto-rule-drafts.json")
        raw, book = store.read()
        edited = to_object(book)
        edited["rules"][1]["matches"] = [{"kind": "path", "value": r"C:\Tools\render.exe"}]
        reviewed, _ = store.save(parse_book(edited), expected=raw)
        plans = [{"id": ident, "name": name, "active": ident == es.PLAN_A}
                 for ident, name in ((es.PLAN_A, "日常"), (es.PLAN_B, "游戏计划"))]
        runtime = {"engaged": True, "round": 2, "overridden": False}
        with patch.object(api_module.power_plans, "list_plans", return_value=plans) as inventory, \
                patch.object(self.api._switcher, "status", return_value=runtime), \
                patch.object(self.api._switcher, "configure") as configure, \
                patch.object(api_module.processes, "process_names") as scan, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save:
            for no in (False, 1, None, "true", {"confirmed": True}):
                with self.subTest(no=no), self.assertRaises(ValueError):
                    self.api.review_saved_auto_rule_configuration(no)
            inventory.assert_not_called()
            review = self.api.review_saved_auto_rule_configuration(True)
            self.assertTrue(review["read_only"])
            self.assertIs(review["activation_available"], False)
            self.assertTrue(review["legacy_round_active"])
            self.assertEqual((review["status"], review["reason"]), ("blocked", "rule_blocked"))
            first, second = review["rules"]
            self.assertEqual((first["name"], first["target_name"], first["restore"]),
                             ("游戏", "游戏计划", "previous"))
            self.assertEqual((first["order"], second["order"], second["cooldown"]), (1, 2, 19))
            self.assertEqual(set(second["findings"]), {"missing_target", "missing_restore", "path_matching_unavailable"})
            self.assertFalse(any(row["enabled"] for row in review["rules"]))
            inventory.assert_called_once_with()
            configure.assert_not_called()
            scan.assert_not_called()
            activate.assert_not_called()
            save.assert_not_called()
        self.assertEqual(store.read()[0], reviewed)

    def test_saved_configuration_review_reports_missing_inventory_and_changing_drafts(self):
        from core.rules.rule_book import DraftRuleStore

        self.api.save_auto_rule_draft("游戏", {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B})
        with patch.object(api_module.power_plans, "list_plans", side_effect=OSError("read failed")):
            result = self.api.review_saved_auto_rule_configuration(True)
        self.assertEqual(result["reason"], "inventory_unverified")
        self.assertIs(result["activation_available"], False)
        self.assertNotIn("missing_target", result["rules"][0]["findings"])
        with patch.object(DraftRuleStore, "read", side_effect=OSError("do not return raw error text")):
            self.assertEqual(self.api.review_saved_auto_rule_configuration(True)["reason"], "drafts_unverified")
        source = DraftRuleStore(Path(self.temp.name) / "PowerPlanManager" / "auto-rule-drafts.json")
        raw, book = source.read()
        with patch.object(DraftRuleStore, "read", side_effect=[(raw, book), (raw + b" ", book)]), \
             patch.object(api_module.power_plans, "list_plans", return_value=[]):
            self.assertEqual(self.api.review_saved_auto_rule_configuration(True)["reason"], "drafts_changed")

    def stage_rule_fixture(self):
        self.api.save_auto_rule_draft("游戏", {"Enabled": True, "Processes": ["game.exe"],
                                     "TargetPlan": es.PLAN_B, "Restore": "previous"})
        path = Path(self.temp.name) / "PowerPlanManager"
        plans = [{"id": es.PLAN_A, "active": True, "name": "日常"},
                 {"id": es.PLAN_B, "active": False, "name": "游戏计划"}]
        return path, plans

    def test_explicit_staging_preserves_active_legacy_rule_drafts_and_settings(self):
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        root, plans = self.stage_rule_fixture()
        path = root / "staged-auto-rules.json"
        drafts = DraftRuleStore(root / "auto-rule-drafts.json")
        original_drafts, book = drafts.read()
        self.api._settings["AutoSwitch"].update(Enabled=True, Processes=["legacy.exe"], TargetPlan=es.PLAN_A)
        prior_settings = api_module.app_settings.save_settings(self.api._settings)
        raw_settings = (root / "settings.json").read_bytes()
        runtime = {"engaged": True, "round": 2, "overridden": False}
        with patch.object(api_module.power_plans, "list_plans", return_value=plans), \
                patch.object(self.api._switcher, "status", return_value=runtime), \
                patch.object(self.api._switcher, "configure") as configure, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save:
            with self.assertRaisesRegex(ValueError, "配置审查"):
                self.api.stage_saved_auto_rule_configuration({"confirmed": True})
            result = self.api.review_saved_auto_rule_configuration(True)
            self.assertEqual(result["stage_state"], "available")
            self.assertFalse(path.exists())
            receipt = self.api.stage_saved_auto_rule_configuration(result["stage_review_id"])
            self.assertEqual(receipt, {"status": "staged", "armed": False,
                                       "activation_available": False, "rule_count": 1})
            self.assertEqual(RuleCandidateStore(path).read()[1], book)
            saved_bytes = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "配置审查"):
                self.api.stage_saved_auto_rule_configuration(result["stage_review_id"])
            existing = self.api.review_saved_auto_rule_configuration(True)
            self.assertEqual(existing["stage_state"], "already_staged")
            self.assertNotIn("stage_review_id", existing)
            self.assertEqual(path.read_bytes(), saved_bytes)
            configure.assert_not_called()
            activate.assert_not_called()
            save.assert_not_called()
        self.assertEqual(drafts.read()[0], original_drafts)
        self.assertEqual((root / "settings.json").read_bytes(), raw_settings)
        self.assertEqual(self.api._settings, prior_settings)

    def test_staging_rejects_changed_drafts_changed_plans_expiry_and_unknown_state(self):
        root, plans = self.stage_rule_fixture()
        path = root / "staged-auto-rules.json"
        with patch.object(api_module.power_plans, "list_plans", return_value=plans) as inventory, \
                patch.object(api_module.time, "monotonic", return_value=10) as clock:
            review = self.api.review_saved_auto_rule_configuration(True)
            self.api.save_auto_rule_draft("另一条", {"Enabled": False, "Processes": ["game.exe"],
                                          "TargetPlan": es.PLAN_B})
            with self.assertRaisesRegex(ValueError, "草稿已变化"):
                self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
            self.assertFalse(path.exists())
            for changed_inventory in (plans[:1], [plans[0], {**plans[1], "name": "另一个名称"}]):
                inventory.return_value = plans
                review = self.api.review_saved_auto_rule_configuration(True)
                inventory.return_value = changed_inventory
                with self.assertRaisesRegex(ValueError, "计划或配置核对结果已变化"):
                    self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
                self.assertFalse(path.exists())
            inventory.return_value = plans
            review = self.api.review_saved_auto_rule_configuration(True)
            clock.return_value = 132
            with self.assertRaisesRegex(ValueError, "审查已过期"):
                self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
            review = self.api.review_saved_auto_rule_configuration(True)
            self.api._unknown_state = True
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
            self.assertNotIn("stage_review_id", self.api.review_saved_auto_rule_configuration(True))
            self.assertFalse(path.exists())

    def test_staging_does_not_overwrite_a_candidate_created_after_review(self):
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        root, plans = self.stage_rule_fixture()
        with patch.object(api_module.power_plans, "list_plans", return_value=plans):
            review = self.api.review_saved_auto_rule_configuration(True)
            existing = root / "staged-auto-rules.json"
            RuleCandidateStore(existing).create(DraftRuleStore(root / "auto-rule-drafts.json").read()[1])
            file_before = existing.read_bytes()
            with self.assertRaisesRegex(ValueError, "已存在"):
                self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
            self.assertEqual(existing.read_bytes(), file_before)

    def test_inspecting_staged_snapshot_after_restart_never_substitutes_changed_drafts(self):
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        root, plans = self.stage_rule_fixture()
        plans.append({"id": es.PLAN_C, "active": False, "name": "原渲染计划"})
        initial = self.api.save_auto_rule_draft("渲染", {"Enabled": False, "Processes": ["render.exe"],
                     "TargetPlan": es.PLAN_C, "Restore": "plan", "RestorePlan": es.PLAN_B, "CooldownSeconds": 19})
        with patch.object(api_module.power_plans, "list_plans", return_value=plans):
            review = self.api.review_saved_auto_rule_configuration(True)
            self.api.stage_saved_auto_rule_configuration(review["stage_review_id"])
        self.api = api_module.PlanApi()  # No in-memory review or staged receipt survives restart.
        candidate = RuleCandidateStore(root / "staged-auto-rules.json")
        drafts = DraftRuleStore(root / "auto-rule-drafts.json")
        raw_candidate = candidate.path.read_bytes()
        self.api.move_auto_rule_draft(initial["rules"][1]["id"], "up", initial["revision"])
        raw_drafts = drafts.path.read_bytes()
        plans[2]["name"] = "已改名的渲染计划"
        with patch.object(api_module.power_plans, "list_plans", return_value=plans) as inventory, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save, \
                patch.object(candidate.__class__, "create") as create, \
                patch.object(drafts.__class__, "save") as write_drafts:
            for flag in (False, "true", 1, {"enabled": True}):
                with self.subTest(flag=flag), self.assertRaises(ValueError):
                    self.api.inspect_staged_auto_rule_configuration(flag)
            inventory.assert_not_called()
            report = self.api.inspect_staged_auto_rule_configuration(True)
            self.assertEqual((report["snapshot_state"], report["draft_relation"]), ("saved", "different"))
            self.assertTrue(report["read_only"])
            self.assertIs(report["armed"], False)
            self.assertIs(report["activation_available"], False)
            self.assertNotIn("stage_review_id", report)
            self.assertEqual(report["interval_seconds"], 4)
            original, render = report["rules"]
            self.assertEqual([(original["name"], original["order"]), (render["name"], render["order"])],
                             [("游戏", 1), ("渲染", 2)])
            self.assertEqual(render["matches"], [{"kind": "name", "value": "render.exe"}])
            self.assertEqual((render["target"], render["target_name"], render["restore"], render["restore_plan"],
                              render["cooldown"]), (es.PLAN_C, "已改名的渲染计划", "plan", es.PLAN_B, 19))
            self.assertFalse(any(rule["enabled"] for rule in report["rules"]))
            inventory.assert_called_once_with()
            activate.assert_not_called()
            save.assert_not_called()
            create.assert_not_called()
            write_drafts.assert_not_called()
        self.assertEqual(candidate.path.read_bytes(), raw_candidate)
        self.assertEqual(drafts.path.read_bytes(), raw_drafts)

    def test_staged_inspection_keeps_missing_references_and_refuses_corrupt_or_moving_file(self):
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore

        root, plans = self.stage_rule_fixture()
        candidate = RuleCandidateStore(root / "staged-auto-rules.json")
        drafts = DraftRuleStore(root / "auto-rule-drafts.json")
        with patch.object(api_module.power_plans, "list_plans") as inventory:
            absent = self.api.inspect_staged_auto_rule_configuration(True)
            self.assertEqual(absent["snapshot_state"], "not_staged")
            inventory.assert_not_called()
        candidate.create(drafts.read()[1])
        raw = candidate.path.read_bytes()
        drafts.path.write_bytes(b"unreadable draft")
        with patch.object(api_module.power_plans, "list_plans", return_value=plans[:1]):
            missing = self.api.inspect_staged_auto_rule_configuration(True)
        self.assertEqual((missing["snapshot_state"], missing["draft_relation"]), ("saved", "unverified"))
        self.assertEqual(missing["rules"][0]["target"], es.PLAN_B)
        self.assertIsNone(missing["rules"][0]["target_name"])
        self.assertIn("missing_target", missing["rules"][0]["findings"])
        self.assertEqual(candidate.path.read_bytes(), raw)
        first = candidate.read()
        with patch.object(RuleCandidateStore, "read", side_effect=[first, (None, None)]), \
                patch.object(api_module.power_plans, "list_plans", return_value=plans):
            changed = self.api.inspect_staged_auto_rule_configuration(True)
        self.assertEqual(changed["snapshot_state"], "changed")
        self.assertNotIn("rules", changed)
        for broken in (b"not JSON", raw.replace(b'"version": 2', b'"version": 99', 1)):
            candidate.path.write_bytes(broken)
            with patch.object(api_module.power_plans, "list_plans") as inventory:
                unreadable = self.api.inspect_staged_auto_rule_configuration(True)
                self.assertEqual(unreadable["snapshot_state"], "unverified")
                self.assertNotIn("rules", unreadable)
                inventory.assert_not_called()
            self.assertEqual(candidate.path.read_bytes(), broken)

    def test_archive_requires_native_confirmation_and_preserves_exact_disabled_snapshot(self):
        from core.rules import rule_candidate_store
        from core.rules.rule_book import DraftRuleStore

        root, plans = self.stage_rule_fixture()
        drafts = DraftRuleStore(root / "auto-rule-drafts.json")
        candidate = rule_candidate_store.RuleCandidateStore(root / "staged-auto-rules.json")
        candidate.create(drafts.read()[1])
        originally_staged = candidate.path.read_bytes()
        raw_drafts = drafts.path.read_bytes()
        with patch.object(api_module.power_plans, "list_plans", return_value=plans), \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save, \
                patch.object(rule_candidate_store, "_windows_archive",
                             side_effect=lambda src, dst, revision: src.rename(dst)) as move:
            with self.assertRaisesRegex(ValueError, "有效的待用快照"):
                self.api.archive_staged_auto_rule_configuration({"confirmed": True})
            report = self.api.inspect_staged_auto_rule_configuration(True)
            token = report["archive_review_id"]
            self.window.confirm = False
            self.assertEqual(self.api.archive_staged_auto_rule_configuration(token)["status"], "cancelled")
            move.assert_not_called()
            self.assertEqual(candidate.path.read_bytes(), originally_staged)
            self.window.confirm = True
            archived = self.api.archive_staged_auto_rule_configuration(token)
            self.assertEqual(archived["status"], "archived")
            self.assertFalse(archived["activation_available"])
            self.assertEqual(candidate.read(), (None, None))
            self.assertEqual((root / archived["archive_name"]).read_bytes(), originally_staged)
            with self.assertRaisesRegex(ValueError, "有效的待用快照"):
                self.api.archive_staged_auto_rule_configuration(token)
            self.assertEqual(drafts.path.read_bytes(), raw_drafts)
            self.assertEqual(self.api.review_saved_auto_rule_configuration(True)["stage_state"], "available")
            activate.assert_not_called()
            save.assert_not_called()

    def test_archive_never_moves_revised_candidate_after_native_dialog(self):
        from core.rules import rule_candidate_store
        from core.rules.rule_book import DraftRuleStore

        root, plans = self.stage_rule_fixture()
        drafts = DraftRuleStore(root / "auto-rule-drafts.json")
        candidate = rule_candidate_store.RuleCandidateStore(root / "staged-auto-rules.json")
        candidate.create(drafts.read()[1])
        with patch.object(api_module.power_plans, "list_plans", return_value=plans), \
                patch.object(rule_candidate_store, "_windows_archive") as move:
            token = self.api.inspect_staged_auto_rule_configuration(True)["archive_review_id"]
            later = candidate.path.read_bytes() + b" "
            def confirm(*_):
                candidate.path.write_bytes(later)
                return True
            with patch.object(self.window, "create_confirmation_dialog", side_effect=confirm), \
                    self.assertRaisesRegex(ValueError, "待用配置已变化"):
                self.api.archive_staged_auto_rule_configuration(token)
            move.assert_not_called()
            self.assertEqual(candidate.path.read_bytes(), later)
            self.assertFalse(list(root.glob("archived-auto-rules-*.json")))

    def test_runtime_readiness_ordinary_launch_does_not_probe_plans_or_write(self):
        root = Path(self.temp.name) / "PowerPlanManager"
        with patch.object(api_module.power_plans, "list_plans") as inventory, \
                patch.object(api_module.power_plans, "activate") as activate:
            for no in (False, 1, None, {"confirmed": True}):
                with self.subTest(no=no), self.assertRaises(ValueError):
                    self.api.review_multi_rule_runtime_readiness(no)
            status = self.api.review_multi_rule_runtime_readiness(True)
            self.assertEqual((status["session_lease"], status["journal"], status["candidate"]),
                             ("not_held", "invalid_provenance", "absent"))
            self.assertIn("session_lease_unverified", status["blockers"])
            self.assertIn("journal_provenance_unverified", status["blockers"])
            inventory.assert_not_called()
            activate.assert_not_called()
        self.assertFalse(root.exists())

    def test_runtime_readiness_verified_candidate_and_lease_grant_no_activation(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from core.rules.rule_book import DraftRuleStore
        from core.rules.rule_candidate_store import RuleCandidateStore
        from core.rules.rule_write_journal import RuleWriteJournal

        root, plans = self.stage_rule_fixture()
        store = RuleCandidateStore(root / "staged-auto-rules.json")
        store.create(DraftRuleStore(root / "auto-rule-drafts.json").read()[1])
        raw = store.path.read_bytes()
        self.api._session_writer_lease = SimpleNamespace(operation=Mock(side_effect=lambda: nullcontext(True)))
        ticket = object()
        self.api._rule_archive_review = self.api._rule_stage_review = ticket
        self.api._unknown_state = True
        with patch.object(api_module.power_plans, "list_plans", return_value=plans), \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(self.api._switcher, "status", return_value={"engaged": True, "paused": False, "enabled": True}) as live, \
                patch.object(self.api._switcher, "stop") as stop, \
                patch.object(RuleWriteJournal, "initialize") as initialize:
            status = self.api.review_multi_rule_runtime_readiness(True)
            self.assertEqual((status["session_lease"], status["candidate_count"], status["candidate"]),
                             ("desktop_held", 1, "verified_snapshot"))
            self.assertEqual(status["legacy"], "round_active")
            self.assertEqual(status["status"], "blocked")
            self.assertTrue(status["read_only"])
            self.assertFalse(status["armed"])
            self.assertFalse(status["activation_available"])
            self.assertIn("power_write_unconfirmed", status["blockers"])
            self.assertIn("runtime_not_connected", status["blockers"])
            self.assertIn("legacy_round_active", status["blockers"])
            self.assertIn("journal_not_connected", status["blockers"])
            self.assertNotIn("stage_review_id", status)
            self.assertNotIn("archive_review_id", status)
            self.api._unknown_state = False
            live.return_value = {"engaged": False, "paused": False, "enabled": False}
            static_only = self.api.review_multi_rule_runtime_readiness(True)
            self.assertFalse(static_only["activation_available"])
            self.assertEqual(set(static_only["blockers"]), {
                "runtime_not_connected", "journal_not_connected", "journal_provenance_unverified",
            })
            activate.assert_not_called()
            stop.assert_not_called()
            initialize.assert_not_called()
        self.assertEqual(store.path.read_bytes(), raw)
        self.assertIs(self.api._rule_archive_review, ticket)
        self.assertIs(self.api._rule_stage_review, ticket)

    def test_runtime_readiness_reports_invalid_staged_data_and_unverified_lease(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        root, _ = self.stage_rule_fixture()
        path = root / "staged-auto-rules.json"
        path.write_bytes(b"invalid")
        self.api._session_writer_lease = SimpleNamespace(operation=lambda: nullcontext(False))
        with patch.object(api_module.power_plans, "list_plans") as inventory:
            status = self.api.review_multi_rule_runtime_readiness(True)
            self.assertEqual((status["session_lease"], status["candidate"]), ("unverified", "unverified"))
            self.assertIn("candidate_not_verified", status["blockers"])
            inventory.assert_not_called()
        self.assertEqual(path.read_bytes(), b"invalid")

    def test_saved_drafts_preview_is_explicit_sorted_and_does_not_touch_live_rule(self):
        game = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B,
                "Restore": "plan", "RestorePlan": es.PLAN_C, "CooldownSeconds": 13}
        render = {"Enabled": True, "Processes": ["render.exe"], "TargetPlan": es.PLAN_C,
                  "Restore": "previous", "CooldownSeconds": 7}
        self.api.save_auto_rule_draft("游戏", game)
        self.api.save_auto_rule_draft("渲染", render)
        before = self.api.list_auto_rule_drafts()
        book = Path(self.temp.name) / "PowerPlanManager" / "auto-rule-drafts.json"
        raw = book.read_bytes()
        plans = [{"id": ident, "active": ident == es.PLAN_A, "name": name}
                 for ident, name in ((es.PLAN_A, "日常"), (es.PLAN_B, "游戏"), (es.PLAN_C, "渲染"))]
        with patch.object(api_module.power_plans, "list_plans", return_value=plans) as inventory, \
                patch.object(api_module.processes, "process_names", return_value={"game.exe", "render.exe"}) as names, \
                patch.object(api_module.power_plans, "activate") as activate, \
                patch.object(api_module.app_settings, "save_settings") as save, \
                patch.object(self.api._switcher, "status") as live:
            for supplied in (False, None, 1, "true", {"confirmed": True}):
                with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                    self.api.preview_saved_auto_rule_drafts(supplied)
            inventory.assert_not_called()
            names.assert_not_called()
            simulated = self.api.preview_saved_auto_rule_drafts(True)
            self.assertEqual((simulated["status"], simulated["winner"], simulated["waiting"]),
                             ("switch", before["rules"][0]["id"], [before["rules"][1]["id"]]))
            self.assertEqual([row["name"] for row in simulated["states"]], ["游戏", "渲染"])
            self.assertEqual((simulated["target"], simulated["restore_target"], simulated["cooldown_seconds"]),
                             (es.PLAN_B, es.PLAN_C, 13))
            self.assertEqual(simulated["restore_basis"], "explicit")
            self.assertTrue(simulated["hypothetical"])
            self.assertTrue(simulated["read_only"])
            names.assert_called_once_with()
            self.assertEqual(inventory.call_count, 2)
            names.side_effect = OSError("读取进程失败")
            blocked = self.api.preview_saved_auto_rule_drafts(True)
            self.assertEqual((blocked["status"], blocked["reason"], blocked["winner"]),
                             ("blocked", "higher_priority_unverified", None))
            live.assert_not_called()
            activate.assert_not_called()
            save.assert_not_called()
        self.assertEqual(self.api.list_auto_rule_drafts(), before)
        self.assertEqual(book.read_bytes(), raw)
        self.assertFalse(any(rule["enabled"] for rule in before["rules"]))

    def test_saved_drafts_preview_empty_or_uncertain_never_reads_processes(self):
        with patch.object(api_module.power_plans, "list_plans") as inventory, \
                patch.object(api_module.processes, "process_names") as names:
            self.assertEqual(self.api.preview_saved_auto_rule_drafts(True)["reason"], "no_saved_drafts")
            self.api._unknown_state = True
            self.assertEqual(self.api.preview_saved_auto_rule_drafts(True)["reason"], "write_unconfirmed")
            inventory.assert_not_called()
            names.assert_not_called()

    def test_rule_preview_snapshots_fail_closed_on_malformed_rows(self):
        self.api.save_auto_rule_draft("游戏", {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B})
        active = {"id": es.PLAN_A, "active": True, "name": "日常"}
        target = {"id": es.PLAN_B, "active": False, "name": "游戏"}
        for initial, final, scans in (([active, {}], [], 0),
                                     ([active, target], [active, target, target], 1)):
            with self.subTest(initial=initial, final=final), \
                    patch.object(api_module.power_plans, "list_plans", side_effect=[initial, final]), \
                    patch.object(api_module.processes, "process_names", return_value={"game.exe"}) as names:
                result = self.api.preview_saved_auto_rule_drafts(True)
                self.assertEqual(result["reason"], "inventory_unverified")
                self.assertEqual(names.call_count, scans)
        with patch.object(api_module.power_plans, "list_plans", return_value=[active, target]), \
                patch.object(api_module.processes, "process_names", return_value="game.exe"):
            self.assertEqual(self.api.preview_saved_auto_rule_drafts(True)["reason"], "higher_priority_unverified")

    def test_rule_preview_inventory_errors_block_without_dispatching_writes(self):
        game = {"Enabled": False, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B}
        self.api.save_auto_rule_draft("游戏", game)
        plans = [{"id": es.PLAN_A, "active": True, "name": "日常"},
                 {"id": es.PLAN_B, "active": False, "name": "游戏"}]
        for route in (lambda: self.api.preview_saved_auto_rule_drafts(True), lambda: self.api.preview_auto_rule(game)):
            for observations, scans in (([OSError("first read")], 0), ([plans, OSError("second read")], 1)):
                with self.subTest(observations=observations), \
                        patch.object(api_module.power_plans, "list_plans", side_effect=observations), \
                        patch.object(api_module.processes, "process_names", return_value={"game.exe"}) as names, \
                        patch.object(api_module.power_plans, "activate") as switch, \
                        patch.object(api_module.app_settings, "save_settings") as save:
                    self.assertEqual(route()["reason"], "inventory_unverified")
                    self.assertEqual(names.call_count, scans)
                    switch.assert_not_called()
                    save.assert_not_called()

    def test_auto_rule_preview_stops_on_inventory_drift_and_failed_process_snapshot(self):
        first = [{"id": es.PLAN_A, "name": "基底", "active": True},
                 {"id": es.PLAN_B, "name": "游戏", "active": False}]
        second = [{**row, "active": not row["active"]} for row in first]
        valid = {"Enabled": True, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B}
        with patch.object(api_module.power_plans, "list_plans", side_effect=[first, second]), \
                patch.object(api_module.processes, "process_names", return_value={"game.exe"}):
            self.assertEqual(self.api.preview_auto_rule(valid)["reason"], "snapshot_changed")
        with patch.object(api_module.power_plans, "list_plans", return_value=first), \
                patch.object(api_module.processes, "process_names", side_effect=OSError("不可用")):
            self.assertEqual(self.api.preview_auto_rule(valid)["reason"], "higher_priority_unverified")
        self.api._unknown_state = True
        with patch.object(api_module.power_plans, "list_plans") as read:
            self.assertEqual(self.api.preview_auto_rule(valid)["reason"], "write_unconfirmed")
            read.assert_not_called()

    def test_auto_rule_preview_does_not_predict_covering_external_plan_or_inherit_old_round(self):
        active_round = {"engaged": True, "round": 1, "target": es.PLAN_B, "restore": es.PLAN_A,
                        "overridden": False, "paused": False}
        saved = api_module.app_settings.validate_autoswitch({
            "Enabled": True, "Processes": ["game.exe"], "TargetPlan": es.PLAN_B})
        self.api._settings["AutoSwitch"] = saved
        inventory = [{"id": es.PLAN_A, "name": "日常", "active": False},
                     {"id": es.PLAN_B, "name": "游戏", "active": False},
                     {"id": es.PLAN_C, "name": "外部切到此计划", "active": True}]
        with patch.object(self.api._switcher, "status", return_value=active_round), \
                patch.object(api_module.power_plans, "list_plans", return_value=inventory), \
                patch.object(api_module.processes, "process_names", return_value=set()):
            result = self.api.preview_auto_rule(saved)
            self.assertEqual((result["status"], result["reason"], result["target"]),
                             ("held", "manual_override", None))
            inventory[1]["active"], inventory[2]["active"] = True, False
            proposed = {**saved, "TargetPlan": es.PLAN_C}
            self.assertEqual(self.api.preview_auto_rule(proposed)["reason"], "active_round_conflicts_with_draft")
            self.assertEqual(self.api.preview_auto_rule(saved)["status"], "cooldown")

    def install_copy_preview(self):
        from desktop.power.draft_copy_preflight import CopyPreflight
        from test_power.test_draft_copy_review import MAXIMUM, evidence, raw

        self.api._copy_preflight = CopyPreflight(observe=Mock(side_effect=[evidence(), evidence(510)]),
                                                 clock=lambda: 520,
                                                 visible_scope=self.api._rule_backup_visibility_epoch)
        return self.api.review_draft_copy_locally(raw((MAXIMUM, "%", 85), side="dc"),
                                                   "仅创建的示例副本")["review_id"]

    def test_latest_draft_copy_outcome_is_local_no_args_and_does_not_read_or_write_plans(self):
        status = {"status": "unknown"}
        with (patch.object(self.api._copy_preflight, "latest_outcome", return_value=status) as read,
              patch.object(self.api, "plan_overview", side_effect=AssertionError("ordinary refresh")),
              patch.object(api_module.power_plans, "list_plans", side_effect=AssertionError("Windows read")),
              patch.object(api_module.power_plans, "activate", side_effect=AssertionError("Windows write"))):
            self.assertIs(self.api.latest_local_draft_copy_outcome(), status)
            with self.assertRaises(TypeError):
                self.api.latest_local_draft_copy_outcome({"review_id": "not accepted"})
            read.assert_called_once_with()
        self.assertEqual(self.window.dialogs, [])

    def test_draft_copy_rejects_forged_permission_and_native_cancel_never_executes(self):
        token = self.install_copy_preview()
        self.window.confirm = False
        start = len(self.window.dialogs)
        with patch("core.power.draft_copy_apply.create_inactive") as apply:
            with self.assertRaises(ValueError):
                self.api.create_local_draft_copy({"review_id": token, "confirmed": True})
            first = self.api.create_local_draft_copy(token)
            self.assertEqual(first["status"], "not_executed")
            self.assertEqual(self.api.create_local_draft_copy(token), first)
            self.assertEqual(self.api.local_draft_copy_result(token), first)
            apply.assert_not_called()
        self.assertEqual(len(self.window.dialogs), start + 1)
        self.assertEqual(self.window.dialogs[-1][0], "仅创建副本，不启用")
        self.assertIn("仅改使用电池", self.window.dialogs[-1][1])

    def test_hidden_window_cannot_authorize_draft_copy(self):
        token = self.install_copy_preview()
        self.api._desktop_visible = False
        start = len(self.window.dialogs)
        with patch("core.power.draft_copy_apply.create_inactive") as apply:
            result = self.api.create_local_draft_copy(token)
            self.assertEqual(result["status"], "not_executed")
            apply.assert_not_called()
        self.assertEqual(len(self.window.dialogs), start)

    def test_confirmed_copy_is_invoked_once_and_unknown_holds_global_guard(self):
        token = self.install_copy_preview()
        result = {"status": "unknown", "message": "copy result unavailable"}
        with patch("core.power.draft_copy_apply.create_inactive", return_value=result) as apply:
            first = self.api.create_local_draft_copy(token)
            self.assertEqual(self.api.create_local_draft_copy(token), first)
            self.assertEqual(self.api.local_draft_copy_result(token), result)
            apply.assert_called_once()
        self.assertTrue(self.api._unknown_state)
        self.assertEqual(self.api._pending_recovery["kind"], "draft_copy")
        self.assertEqual(self.api._pending_recovery["plan"], apply.call_args.args[1])
        with self.assertRaisesRegex(RuntimeError, "结果未确认"):
            self.api.operation("copy", {"id": es.PLAN_A, "name": "should be blocked"})

    def _hide_and_show_during_confirmation(self, _title, _text):
        self.api._display_changed(False)
        self.api._display_changed(True)
        return True

    def test_native_hide_show_during_copy_confirmation_never_enters_writer(self):
        token = self.install_copy_preview()
        with patch.object(self.window, "create_confirmation_dialog",
                          self._hide_and_show_during_confirmation), \
                patch("core.power.draft_copy_apply.create_inactive") as apply:
            self.assertEqual(self.api.create_local_draft_copy(token)["status"], "not_executed")
            self.assertEqual(self.api.local_draft_copy_result(token)["status"], "not_executed")
            apply.assert_not_called()

    def test_v2_ownership_appearing_during_confirmation_stops_copy(self):
        token = self.install_copy_preview()

        def confirm(_title, _text):
            self.api._local_rule_session = types.SimpleNamespace(requires_stop=True)
            return True

        with patch.object(self.window, "create_confirmation_dialog", confirm), \
                patch("core.power.draft_copy_apply.create_inactive") as apply:
            result = self.api.create_local_draft_copy(token)
            self.assertEqual(result["status"], "not_executed")
            self.assertIn("多规则会话已接管", result["message"])
            apply.assert_not_called()

    def test_native_hide_show_revokes_copy_ticket_before_confirmation(self):
        token = self.install_copy_preview()
        self.api._display_changed(False)
        self.api._display_changed(True)
        with patch("core.power.draft_copy_apply.create_inactive") as apply:
            self.assertEqual(self.api.create_local_draft_copy(token)["status"], "not_executed")
            self.assertEqual(self.window.dialogs, [])
            apply.assert_not_called()


    def confirmed_copy_fixture(self, status="verified"):
        from dataclasses import replace
        from test_power.test_draft_copy_review import ACTIVE, evidence

        token = self.install_copy_preview()
        with patch("core.power.draft_copy_apply.create_inactive", return_value={
                "status": status, "plan_id": es.PLAN_B, "copy_name": "仅创建的示例副本"}):
            self.api.create_local_draft_copy(token)
        source = evidence()
        for row in source.plans:
            row["active"] = row["id"] == ACTIVE
        source.plans.append({"id": es.PLAN_B, "name": "仅创建的示例副本", "active": False})
        source.snapshot["Settings"][1]["DcValue"] = 85
        return token, replace(source, snapshot={**source.snapshot, "PlanId": es.PLAN_B})

    def test_copy_activation_is_distinct_and_restores_only_expected_current(self):
        from test_power.test_draft_copy_review import ACTIVE

        token, copied = self.confirmed_copy_fixture()
        with patch("desktop.power.draft_copy_evidence.capture", return_value=copied), \
                patch.object(api_module.power_plans, "activate") as activate:
            start = len(self.window.dialogs)
            self.window.confirm = False
            self.assertEqual(self.api.activate_local_draft_copy(token), {"status": "cancelled"})
            activate.assert_not_called()
            self.window.confirm = True
            self.assertEqual(self.api.activate_local_draft_copy(token)["previous_id"], ACTIVE)
            self.assertEqual(len(self.window.dialogs), start + 2)
            self.assertEqual(self.window.dialogs[-1][0], "启用已核对的副本")
            activate.assert_called_once_with(es.PLAN_B, expected_active=ACTIVE, local_only=True,
                                             before_local_submit=ANY)
            self.assertEqual(self.api.local_draft_copy_result(token)["activation"], "verified")
            with self.assertRaisesRegex(ValueError, "没有可用"):
                self.api.activate_local_draft_copy(token)

            activate.side_effect = ValueError("当前计划已由其他工具改为 C")
            with self.assertRaisesRegex(ValueError, "改为 C"):
                self.api.restore_previous(es.PLAN_B, ACTIVE)
            activate.assert_called_with(ACTIVE, expected_active=es.PLAN_B)
            activate.side_effect = None
            self.api.restore_previous(es.PLAN_B, ACTIVE)
            with self.assertRaisesRegex(ValueError, "恢复记录已改变"):
                self.api.restore_previous(es.PLAN_B, ACTIVE)

    def test_copy_activation_requires_verified_receipt_and_unchanged_copy(self):
        token, copied = self.confirmed_copy_fixture()
        copied.snapshot["Settings"][-1]["AcValue"] += 1
        with patch("desktop.power.draft_copy_evidence.capture", return_value=copied) as capture, \
                patch.object(api_module.power_plans, "activate") as activate:
            start = len(self.window.dialogs)
            with self.assertRaises(ValueError):
                self.api.activate_local_draft_copy({"confirmed": True, "review_id": token})
            capture.assert_not_called()
            with self.assertRaises(ValueError):
                self.api.activate_local_draft_copy(token)
            activate.assert_not_called()
            self.assertEqual(len(self.window.dialogs), start)

        self.api = api_module.PlanApi()
        token, _ = self.confirmed_copy_fixture("partial")
        with patch("desktop.power.draft_copy_evidence.capture") as capture, self.assertRaises(ValueError):
            self.api.activate_local_draft_copy(token)
        capture.assert_not_called()

    def test_copy_activation_explains_takeover_and_checks_round_after_dialog(self):
        from test_power.test_draft_copy_review import ACTIVE

        token, copied = self.confirmed_copy_fixture()
        rule = {"engaged": True, "overridden": False, "round": 2, "target": ACTIVE}
        with patch("desktop.power.draft_copy_evidence.capture", return_value=copied), \
                patch.object(self.api._switcher, "status", side_effect=[rule, {**rule, "round": 3}]), \
                patch.object(api_module.power_plans, "activate") as activate:
            with self.assertRaisesRegex(ValueError, "自动切换规则"):
                self.api.activate_local_draft_copy(token)
            activate.assert_not_called()
            self.assertEqual(self.window.dialogs[-1][0], "接管本轮自动切换并启用副本")
            self.assertIn("结束时不会自动回切", self.window.dialogs[-1][1])

    def test_copy_activation_uncertainty_locks_writes_until_verified(self):
        token, copied = self.confirmed_copy_fixture()
        with patch("desktop.power.draft_copy_evidence.capture", return_value=copied), \
                patch.object(api_module.power_plans, "activate",
                             side_effect=elevation.ElevationUnconfirmed("未读回")) as activate:
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.activate_local_draft_copy(token)
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.activate_local_draft_copy(token)
            activate.assert_called_once()
            self.assertEqual(self.api.local_draft_copy_result(token)["activation"], "unconfirmed")

    def test_native_hide_show_during_separate_activation_never_dispatches(self):
        token, copied = self.confirmed_copy_fixture()
        with patch.object(self.window, "create_confirmation_dialog",
                          self._hide_and_show_during_confirmation), \
                patch("desktop.power.draft_copy_evidence.capture", return_value=copied), \
                patch.object(api_module.power_plans, "activate") as activate:
            with self.assertRaisesRegex(ValueError, "窗口状态已变化"):
                self.api.activate_local_draft_copy(token)
            activate.assert_not_called()

    def test_confirmed_copy_takes_over_real_rule_state_machine_without_exit_revert(self):
        from test_power.test_draft_copy_review import ACTIVE, BASE

        token, copied = self.confirmed_copy_fixture()
        switcher = self.api._switcher
        current = BASE
        now = 0.0
        matching = {"game.exe"}

        def switch(target, expected_active):
            nonlocal current
            self.assertEqual(current, expected_active)
            current = target

        background = Mock(side_effect=lambda target: switch(target, BASE))
        switcher._get_active = lambda: current
        switcher._set_active = background
        switcher._list_processes = lambda: matching
        switcher._clock = lambda: now
        switcher.configure({"Enabled": True, "Processes": ["game.exe"], "TargetPlan": ACTIVE})
        switcher.tick()
        self.assertEqual(current, ACTIVE)
        self.assertTrue(switcher.status()["engaged"])
        with patch("desktop.power.draft_copy_evidence.capture", return_value=copied), \
                patch.object(api_module.power_plans, "activate",
                             side_effect=lambda plan, expected_active, **_: switch(plan, expected_active)):
            self.api.activate_local_draft_copy(token)
        self.assertTrue(switcher.status()["overridden"])
        matching.clear()
        now = 10.0
        switcher.tick()
        now = 30.0
        switcher.tick()
        self.assertFalse(switcher.status()["engaged"])
        self.assertEqual(current, es.PLAN_B)
        background.assert_called_once_with(ACTIVE)

    def test_single_operation_lock_rejects_instead_of_queueing(self):
        self.assertTrue(self.api._lock.acquire(blocking=False))
        try:
            with patch.object(api_module, "execute", return_value={"value": {}}) as execute:
                with self.assertRaisesRegex(RuntimeError, "已有操作正在进行"):
                    self.api.operation("copy", {"id": es.PLAN_A, "name": "copy"})
                with self.assertRaisesRegex(RuntimeError, "已有操作正在进行"):
                    self.api.list_plans()
                execute.assert_not_called()
                # Presentation-only snapshots must not release or queue behind the write guard.
                self.assertEqual({"value": {}, "counts": {"commands": 0, "fullSnapshots": 0, "groupReads": 0}},
                                 self.api.operation("snapshot", {"id": es.PLAN_A}))
                execute.assert_called_once_with("snapshot", id=es.PLAN_A)
                self.assertTrue(self.api._lock.locked())
        finally:
            self.api._lock.release()

    def test_unconfirmed_result_blocks_writes_until_target_refresh(self):
        setting = {"GroupId": es.GROUP, "SettingId": es.SETTING,
                   "AcValue": 60, "DcValue": 30, "Min": 0, "Max": 3600,
                   "Increment": 5, "Choices": []}
        with patch.object(api_module, "execute",
                          side_effect=elevation.ElevationUnconfirmed("未知")):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                self.api.operation("save", {"id": es.PLAN_A, "setting": setting})
        self.assertTrue(self.api._unknown_state)
        with patch.object(api_module, "execute") as execute:
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.operation("copy", {"id": es.PLAN_A, "name": "x"})
            execute.assert_not_called()
            with patch.object(api_module, "execute",
                              return_value={"value": {}}):
                self.assertEqual({"value": {}, "counts": {"commands": 0, "fullSnapshots": 0, "groupReads": 0}},
                                 self.api.operation("snapshot", {"id": es.PLAN_A}))
                self.assertTrue(self.api._unknown_state)
        listed = [{"id": es.PLAN_A, "active": True}]
        with patch.object(api_module.power_plans, "list_plans", return_value=listed), \
                patch.object(api_module.power_plans, "get_active_plan_id", return_value=es.PLAN_A), \
                patch.object(api_module.recovery.settings, "snapshot", return_value={
                    "PlanId": es.PLAN_A, "SettingsError": "", "Settings": [setting]}):
            self.assertEqual(listed, self.api.list_plans())
        self.assertFalse(self.api._unknown_state)
        with patch.object(api_module, "execute", return_value={"value": {}}):
            self.api.operation("copy", {"id": es.PLAN_A, "name": "x"})

    def test_activate_and_plan_file_routes(self):
        with patch.object(api_module.power_plans, "activate",
                          return_value=[{"id": es.PLAN_A}]) as activate:
            self.assertEqual([{"id": es.PLAN_A}], self.api.activate(es.PLAN_A))
        activate.assert_called_once_with(es.PLAN_A)

        self.window.dialog_result = [str(Path(self.temp.name) / "out.pow")]
        with patch.object(api_module, "execute",
                          return_value={"value": "out.pow"}) as execute:
            result = self.api.plan_file("export", es.PLAN_A)
        self.assertEqual({"value": "out.pow"}, result)
        self.assertEqual("export", execute.call_args.args[0])
        self.assertEqual(es.PLAN_A, execute.call_args.kwargs["id"])
        self.assertFalse(execute.call_args.kwargs["overwrite"])

        self.window.dialog_result = [str(Path(self.temp.name) / "in.pow")]
        with patch.object(api_module, "execute",
                          return_value={"value": {"Id": es.PLAN_B}}) as execute:
            result = self.api.plan_file("import", es.PLAN_A)
        self.assertEqual({"value": {"Id": es.PLAN_B}}, result)
        self.assertEqual("import", execute.call_args.args[0])

    def test_plan_file_import_is_blocked_after_unconfirmed_state(self):
        self.api._unknown_state = True
        self.window.dialog_result = [str(Path(self.temp.name) / "in.pow")]
        with patch.object(api_module, "execute") as execute:
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.plan_file("import", es.PLAN_A)
            execute.assert_not_called()

    def test_only_complete_overview_can_reconcile_an_unconfirmed_write(self):
        plan_a = {"id": es.PLAN_A, "name": "平衡", "active": True}
        plan_b = {"id": es.PLAN_B, "name": "高性能", "active": False}
        malformed = api_module.power_plans.PlanListError(
            [es.PLAN_B + "：名称无效"], [plan_a])
        self.api._mark_unknown({"kind": "active"})
        with patch.object(api_module.power_plans, "list_plans", side_effect=malformed), \
                patch.object(api_module.recovery, "verify") as verify:
            overview = self.api.plan_overview()
            self.assertEqual("partial", overview["status"])
            self.assertEqual([dict(plan_a, active=False)], overview["plans"])
            self.assertIn(es.PLAN_B, overview["message"])
            self.assertIn("结果仍未确认", overview["message"])
            verify.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "结果未确认"):
                self.api.activate(es.PLAN_A)
            with self.api._background_guard() as allowed:
                self.assertFalse(allowed)
        with patch.object(api_module.power_plans, "list_plans", return_value=[plan_a, plan_b]), \
                patch.object(api_module.recovery, "verify", side_effect=ValueError("读回不完整")) as verify:
            self.assertEqual("partial", self.api.plan_overview()["status"])
            self.assertTrue(self.api._unknown_state)
            verify.side_effect = None
            verify.return_value = None  # Plain active-plan reconciliation returns no batch report.
            self.assertEqual({"status": "ready", "plans": [plan_a, plan_b], "message": "", "reconciled": None},
                             self.api.plan_overview())
            self.assertFalse(self.api._unknown_state)

    def test_overview_reports_read_failure_without_cached_plans(self):
        with patch.object(api_module.power_plans, "list_plans", side_effect=OSError("读取超时")):
            self.assertEqual({"status": "failed", "plans": [], "message": "读取超时"},
                             self.api.plan_overview())


class RouteFixtureIsolationTests(unittest.TestCase):
    def test_preloaded_windowless_webview_is_not_changed_by_route_fixtures(self):
        imported_bridge = api_module.webview
        registered_bridge = sys.modules.get("webview")
        preloaded = types.ModuleType("webview")
        preloaded.windows = []
        windows = []
        with patch.object(api_module, "webview", preloaded):
            for _ in range(2):
                route = PlanApiTests()
                try:
                    route.setUp()
                    self.assertEqual(api_module.webview.windows, [route.window])
                    self.assertEqual(route.window.dialogs, [])
                    route.window.create_confirmation_dialog("title", "prompt")
                    windows.append(route.window)
                finally:
                    route.doCleanups()
                self.assertIs(api_module.webview, preloaded)
                self.assertEqual(preloaded.windows, [])
        self.assertIsNot(windows[0], windows[1])
        self.assertIs(api_module.webview, imported_bridge)
        self.assertIs(sys.modules.get("webview"), registered_bridge)


class EntryPointTests(unittest.TestCase):
    def test_helper_import_does_not_load_gui(self):
        src = Path(support.SRC)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c",
             "import sys, desktop.helper; print('webview' in sys.modules)"],
            cwd=str(src), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("False", result.stdout.strip())

    def test_main_dispatches_helper_before_gui(self):
        root = Path(support.ROOT)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(root / "src" / "main.py"),
             "--elevation-helper", "--unknown-option"],
            cwd=str(root), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertNotIn("webview", result.stderr.lower())

    @unittest.skipIf(elevation.is_process_elevated(),
                     "当前会话已提升，无法验证非管理员拒绝")
    def test_helper_rejects_non_elevated_entry(self):
        src = Path(support.SRC)
        identity = elevation.current_identity()
        command = [
            sys.executable, "-X", "utf8", "-m", "desktop.helper",
            "--elevation-helper",
            "--pipe", "PowerPlanManager-Elevation-" + uuid.uuid4().hex,
            "--session", str(uuid.uuid4()),
            "--expires", str(int(time.time()) + 60),
            "--parent-pid", str(identity["pid"]),
            "--parent-created", str(identity["created"]),
            "--operation", "activate",
            "--plan-id", es.PLAN_A,
        ]
        result = subprocess.run(
            command, cwd=str(src), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(4, result.returncode, result.stderr)
        self.assertIn("未以管理员权限运行", result.stderr)


if __name__ == "__main__":
    unittest.main()
