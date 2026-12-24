"""Draft JSON privacy and the actual desktop route with temporary files."""
import ctypes
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.common import paths
from core.rules.rule_book import DraftRuleStore, parse_book
from core.rules.rule_draft_backup import FORMAT, prepare_backup

A, B = support.PLAN_A, support.PLAN_B


def book(*, paths_only=False):
    base = {"id": A, "name": r"C:\Users\Private\work", "enabled": False, "order": 1,
            "matches": [{"kind": "name", "value": "game.exe"}], "target": B,
            "restore": "previous", "restore_plan": None, "cooldown": 8}
    exact = {**base, "id": B, "name": "渲染", "order": 2, "matches": [
        {"kind": "name", "value": "render.exe"}, {"kind": "path", "value": r"C:\Users\Private\render.exe"}]}
    return parse_book({"version": 1, "interval_seconds": 4, "rules": [exact] if paths_only else [base, exact]})


class CoreDraftBackupTests(unittest.TestCase):
    def test_default_omits_entire_path_rule_and_free_text_but_keeps_safe_rule_meaning(self):
        backup = prepare_backup(book(), "redacted")
        self.assertEqual((backup.rule_count, backup.excluded_path_rules, backup.full_path_count), (1, 1, 0))
        self.assertNotIn(b"private", backup.payload.lower())
        parsed = json.loads(backup.payload)
        self.assertEqual((parsed["format"], parsed["version"], parsed["scope"]), (FORMAT, 1, "redacted"))
        rule, = parse_book(parsed["drafts"]).rules
        self.assertEqual((rule.name, rule.target, rule.matches[0].name, rule.enabled), ("规则 1", B, "game.exe", False))
        self.assertIsNone(prepare_backup(book(paths_only=True), "redacted").payload)

    def test_explicit_complete_export_preserves_exact_canonical_disabled_book(self):
        original = book()
        backup = prepare_backup(original, "complete")
        self.assertEqual((backup.rule_count, backup.full_path_count, backup.filename_count), (2, 1, 2))
        self.assertEqual(parse_book(json.loads(backup.payload)["drafts"]), original)
        self.assertTrue(backup.summary()["original_names_included"])


@unittest.skipUnless(hasattr(ctypes, "WinDLL"), "requires Windows bindings or simulated bridge")
class DesktopDraftBackupTests(unittest.TestCase):
    def setUp(self):
        # Imports use the production desktop bridge but are isolated from Win32
        # through the suite runner; the output files are real temporary files.
        from desktop.app import api as api_module
        from desktop.rules import rule_draft_backup as backup_module
        self.backup_module = backup_module
        self.api_module = api_module
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "profile")}))
        self.folder = self.tmp / "exports"
        self.folder.mkdir()
        self.target = self.folder / "saved.rules.json"
        self.source = paths.data_directory() / "auto-rule-drafts.json"
        self.store = DraftRuleStore(self.source)
        self.raw, _ = self.store.save(book(), expected=None)
        self.window = SimpleNamespace(create_file_dialog=Mock(return_value=[str(self.target)]),
                                      create_confirmation_dialog=Mock(return_value=True))
        self.enterContext(patch.object(api_module, "webview", SimpleNamespace(
            windows=[self.window], FileDialog=SimpleNamespace(SAVE=1))))
        self.enterContext(patch.object(backup_module, "_local_disk", return_value=True))
        self.plan_write = self.enterContext(patch.object(api_module.power_plans, "activate"))
        self.execute = self.enterContext(patch.object(api_module, "execute"))
        self.api = api_module.PlanApi()

    def tearDown(self):
        self.plan_write.assert_not_called()
        self.execute.assert_not_called()

    def review(self, scope="redacted"):
        result = self.api.preview_rule_draft_backup(scope)
        self.assertEqual(result["status"], "review_ready", result)
        return result

    def test_native_redacted_export_exact_preview_and_no_effect_on_source(self):
        shown = self.review()
        self.assertEqual((shown["rule_count"], shown["excluded_path_rules"], shown["filename_count"]), (1, 1, 1))
        self.assertFalse(self.target.exists())
        self.window.create_file_dialog.assert_not_called()
        result = self.api.export_rule_draft_backup(shown["review_id"])
        self.assertEqual((result["status"], result["rule_count"]), ("exported", 1))
        self.assertNotIn(str(self.tmp), repr(result))
        self.assertFalse(self.window.create_confirmation_dialog.called)
        self.window.create_file_dialog.assert_called_once()
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(self.target.read_bytes(), prepare_backup(book(), "redacted").payload)
        self.assertEqual(list(self.folder.iterdir()), [self.target])
        self.assertEqual(self.api.export_rule_draft_backup(shown["review_id"])["reason"], "review_stale")

    def test_complete_requires_native_consent_then_native_picker(self):
        shown = self.review("complete")
        self.window.create_confirmation_dialog.return_value = False
        self.assertEqual(self.api.export_rule_draft_backup(shown["review_id"])["status"], "cancelled")
        self.window.create_file_dialog.assert_not_called()
        self.assertFalse(self.target.exists())
        self.window.create_confirmation_dialog.return_value = True
        self.window.create_file_dialog.return_value = []
        self.assertEqual(self.api.export_rule_draft_backup(self.review("complete")["review_id"])["status"], "cancelled")
        self.assertFalse(self.target.exists())
        self.window.create_file_dialog.return_value = [str(self.target)]
        result = self.api.export_rule_draft_backup(self.review("complete")["review_id"])
        self.assertEqual((result["status"], result["full_path_count"]), ("exported", 1))
        self.assertEqual(self.target.read_bytes(), prepare_backup(book(), "complete").payload)

    def test_hidden_then_visible_picker_result_does_not_write(self):
        def picker(*_, **__):
            self.api._display_changed(False)
            self.api._display_changed(True)
            return [str(self.target)]

        self.window.create_file_dialog.side_effect = picker
        self.assertEqual(self.api.export_rule_draft_backup(self.review()["review_id"])["reason"],
                         "visible_local_window_required")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_draft_changes_while_picker_open_or_review_expires_never_publish(self):
        def picker(*_, **__):
            self.source.write_bytes(self.raw + b"\n")
            return [str(self.target)]

        self.window.create_file_dialog.side_effect = picker
        self.assertEqual(self.api.export_rule_draft_backup(self.review()["review_id"])["reason"], "drafts_changed")
        self.assertFalse(self.target.exists())
        self.api._rule_backup._clock = lambda: 0
        stale = self.review()["review_id"]
        self.api._rule_backup._clock = lambda: 120
        self.assertEqual(self.api.export_rule_draft_backup(stale)["reason"], "review_expired")
        self.window.create_file_dialog.assert_called_once()

    def _during_flush(self, action):
        real_fsync = os.fsync

        def flush(descriptor):
            real_fsync(descriptor)
            self.assertFalse(self.api._desktop_visibility_lock.locked(), "staging must not block hiding")
            self.assertFalse(self.api._lock.locked(), "staging must precede the source guard")
            action()

        return patch.object(self.backup_module.os, "fsync", side_effect=flush)

    def test_actual_fsync_draft_change_visibility_change_and_expiry_never_publish(self):
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]

        def hide_and_reopen():
            self.api._display_changed(False)
            self.api._display_changed(True)

        for reason, alter in (("drafts_changed", lambda: self.source.write_bytes(self.raw + b"\n")),
                              ("review_expired", lambda: clock.__setitem__(0, 120)),
                              ("visible_local_window_required", hide_and_reopen)):
            with self.subTest(reason=reason):
                clock[0] = 0
                self.source.write_bytes(self.raw)
                shown = self.review()["review_id"]
                with self._during_flush(alter), patch.object(self.backup_module.os, "link", wraps=os.link) as link:
                    self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], reason)
                    link.assert_not_called()
                self.assertEqual(list(self.folder.iterdir()), [])
                self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "review_stale")

    def test_expiry_during_final_draft_read_is_checked_again_before_link(self):
        clock = [0]
        final_read = [False]
        self.api._rule_backup._clock = lambda: clock[0]
        shown = self.review()["review_id"]
        original_read = DraftRuleStore.read

        def read(store):
            result = original_read(store)
            if final_read[0]:
                self.assertFalse(self.api._desktop_visibility_lock.locked(), "draft read must not block hiding")
                self.assertTrue(self.api._lock.locked(), "cooperating draft saves must be fenced during final proof")
                clock[0] = 120
            return result

        with self._during_flush(lambda: final_read.__setitem__(0, True)), \
                patch.object(DraftRuleStore, "read", autospec=True, side_effect=read), \
                patch.object(self.backup_module.os, "link", wraps=os.link) as link:
            self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "review_expired")
            link.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_existing_files_and_application_directory_never_overwrite(self):
        self.target.write_bytes(b"unrelated existing archive")
        self.assertEqual(self.api.export_rule_draft_backup(self.review()["review_id"])["reason"], "destination_exists")
        self.assertEqual(self.target.read_bytes(), b"unrelated existing archive")
        inside = self.source.with_name("staged-auto-rules.json")
        self.window.create_file_dialog.return_value = [str(inside)]
        self.assertEqual(self.api.export_rule_draft_backup(self.review()["review_id"])["reason"], "invalid_local_destination")
        self.assertFalse(inside.exists())
        self.assertEqual(self.source.read_bytes(), self.raw)

    def test_destination_competing_after_actual_flush_wins_without_an_overwrite(self):
        shown = self.review()["review_id"]
        with self._during_flush(lambda: self.target.write_bytes(b"competing file")):
            self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "destination_exists")
        self.assertEqual(self.target.read_bytes(), b"competing file")
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_unconfirmed_scratch_cleanup_reports_only_fixed_prefix_and_keeps_unknown_file(self):
        clock = [0]
        self.api._rule_backup._clock = lambda: clock[0]
        shown = self.review("complete")["review_id"]
        real_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path.name.startswith(self.backup_module.SCRATCH_PREFIX):
                raise PermissionError("isolated fixture cleanup blocked")
            return real_unlink(path, *args, **kwargs)

        with self._during_flush(lambda: clock.__setitem__(0, 120)), patch.object(Path, "unlink", unlink):
            result = self.api.export_rule_draft_backup(shown)
            self.assertEqual(result, {"status": "blocked", "reason": "backup_cleanup_unconfirmed",
                                     "scratch_prefix": ".ppm-rule-backup-"})
            self.assertFalse(self.target.exists())
            scratch, = self.folder.glob(".ppm-rule-backup-*.tmp")
            self.assertIn(b"private", scratch.read_bytes().lower())
            self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "review_stale")
        self.assertTrue(scratch.exists(), "no speculative deletion or retries")

    def test_uncertain_publish_never_retries_or_claims_success(self):
        def lost(path, payload, *, authorize):
            with authorize():
                path.write_bytes(payload)
            raise OSError("uncertain local publish")

        shown = self.review()["review_id"]
        with patch.object(self.backup_module, "_publish", side_effect=lost) as publish:
            self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "export_unconfirmed")
            self.assertEqual(self.api.export_rule_draft_backup(shown)["reason"], "review_stale")
        publish.assert_called_once()
        self.assertTrue(self.target.exists())
