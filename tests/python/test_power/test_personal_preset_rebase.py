"""Windows read mocks plus real temporary files; never changes a power plan."""

from contextlib import contextmanager, nullcontext
from ctypes import wintypes as W
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support
from core.assistant.read_queries import PlanInventory
from core.power import settings
from core.power.personal_draft_file import encode_file
from core.power.personal_preset_store import PersonalPresetError
from desktop.power import personal_preset_file_win as files, personal_preset_rebase as migration
from test_power import test_personal_draft_file as exchange
from test_power import test_personal_preset_store as fixture


A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"
PLANS = {B: ("本机平衡", True), C: (r"C:\Users\Private\Name", False)}


def snapshot(dc=120, ac=150, current_sleep=300, *, replace=lambda x: x):
    raw = support.query_output({"ac": ac, "dc": dc})
    sleep = support.query_output({"ac": 300, "dc": current_sleep}).split("\n", 1)[1]
    sleep = sleep.replace(support.GROUP, fixture.SLEEP[0]).replace(support.RANGE, fixture.SLEEP[1])
    raw = replace(raw + sleep)
    return {"PlanId": B, "SettingsError": "", "Settings": settings.parse_settings(raw), "RawOutput": raw}


class RebaseReviewTests(unittest.TestCase):
    def setUp(self):
        self.target = fixture.draft(fixture.item(fixture.DISPLAY, 180), fixture.item(fixture.SLEEP, 300))

    def review(self, evidence):
        return migration.review(self.target, PLANS, B, read_inventory=lambda: PLANS,
                                read_settings=lambda plan, hidden: evidence if (plan, hidden) == (B, True) else None)

    def test_complete_unit_range_both_sides_and_same_value_item_are_preserved(self):
        result = self.review(snapshot())
        self.assertEqual(result.report["status"], "review_ready")
        self.assertEqual(result.report["supply"], "dc")
        self.assertEqual(result.report["rows"], [
            {"name": "关闭显示器", "before": 120, "after": 180, "unit": "s", "state": "difference"},
            {"name": "进入睡眠", "before": 300, "after": 300, "unit": "s", "state": "same"},
        ])
        self.assertEqual(result.draft, {**self.target, "plan_id": B})
        self.assertNotEqual(result, self.review(snapshot(ac=155)))

    def test_unknown_units_duplicate_units_missing_side_and_out_of_domain_block_entire_draft(self):
        for transform, state in (
                (lambda raw: raw.replace("Unit: Seconds", "Unit: Minutes", 1), "unverified"),
                (lambda raw: raw.replace("Unit: Seconds", "Unit: Seconds\n      Possible Setting Unit: Seconds", 1),
                 "unverified"),
                (lambda raw: raw.replace("Current AC Power Setting Index", "Unknown AC", 1), "unverified"),
                (lambda raw: raw.replace("0x00000e10", "0x000000af", 1), "out_of_domain")):
            with self.subTest(state=state):
                result = self.review(snapshot(replace=transform))
                self.assertEqual(result.report["status"], "review_blocked")
                self.assertEqual(result.report["rows"][0]["state"], state)
                self.assertEqual(result.report["rows"][1]["state"], "same")
        with self.assertRaisesRegex(migration.RebaseError, "parameters_unavailable"):
            self.review(snapshot(replace=lambda raw: raw.replace(B, A, 1)))

    def test_native_title_requires_one_exact_full_guid_and_no_conflicting_header(self):
        for change in (lambda raw: raw.replace(B, B + "-ffff", 1),
                       lambda raw: "Power Scheme GUID: invalid\n" + raw,
                       lambda raw: raw + "Power Scheme GUID: invalid\n",
                       lambda raw: raw + "Power Scheme GUID: " + B + "\n"):
            with self.subTest(change=change), self.assertRaisesRegex(migration.RebaseError, "parameters_unavailable"):
                self.review(snapshot(replace=change))
        self.assertEqual(self.review(snapshot(replace=lambda raw: "\n" + raw.replace(
            "Power Scheme GUID:", "电源方案 GUID：", 1))).report["status"], "review_ready")

    def test_incomplete_or_ambiguous_inventory_is_never_a_valid_choice(self):
        rows = tuple({"id": key, "name": name, "active": active} for key, (name, active) in PLANS.items())
        self.assertEqual(migration.inventory(read=lambda: PlanInventory(rows, True)), PLANS)
        self.assertNotIn("Users", str(migration.choices(PLANS)))
        for result in (PlanInventory(rows, False), PlanInventory(rows + rows, True),
                       PlanInventory(tuple({**row, "active": False} for row in rows), True)):
            with self.subTest(result=result), self.assertRaisesRegex(migration.RebaseError, "inventory_unverified"):
                migration.inventory(read=lambda: result)


class RebaseDesktopTests(unittest.TestCase):
    def setUp(self):
        self.fx = exchange.DraftFileDesktopTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.api, self.path = self.fx.api, self.fx.path
        self.clock = Mock(return_value=100)
        self.api._personal_preset_rebase = migration.RebaseSession(clock=self.clock, make_timer=Mock())
        self.fx.inventory.side_effect = None
        self.fx.inventory.return_value = PLANS
        self.fx.api.list_draft_parameters_locally.return_value = {"status": "unavailable", "reason": "plan_not_found",
                                                                 "plan_id": None, "settings": []}
        self.fx.record["draft"]["changes"].append(fixture.item(fixture.SLEEP, 300))
        self.blob = encode_file(self.fx.record)
        self.path.write_bytes(self.blob)
        self.snapshot = self.enterContext(patch.object(settings, "snapshot", return_value=snapshot()))

    def offer(self):
        reply = self.api.import_personal_preset_file_locally()
        self.assertEqual(reply["status"], "base_missing_rebase")
        self.assertEqual(set(reply), {"status", "source_id", "supply", "plans", "ticket"})
        self.assertEqual(reply["source_id"], A)
        self.assertNotIn("Users", str(reply))
        self.assertNotIn(str(self.path), str(reply))
        self.assertEqual({row["id"] for row in reply["plans"]}, {B, C})
        return reply["ticket"]

    def ready(self):
        ticket = self.offer()
        checked = self.api.preview_personal_preset_rebase_locally(ticket, B)
        self.assertEqual(checked["status"], "review_ready")
        self.assertNotIn("draft", checked)
        self.assertNotIn("ticket", checked)
        return ticket

    def test_native_selection_explicit_preview_then_load_only_and_keep_every_goal(self):
        ticket = self.offer()
        self.snapshot.assert_not_called()
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "review_stale"})
        checked = self.api.preview_personal_preset_rebase_locally(ticket, B)
        self.assertEqual(checked["status"], "review_ready")
        self.assertEqual(self.api.preview_personal_preset_rebase_locally(ticket, C), {"status": "review_stale"})
        result = self.api.load_personal_preset_rebase_locally(ticket)
        self.assertEqual(result, {"status": "draft_only", "draft": {**self.fx.record["draft"], "plan_id": B}})
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "review_stale"})
        self.assertEqual([c.args for c in self.snapshot.call_args_list], [(B, True)] * 2)
        self.assertEqual([c.args for c in self.fx.read.call_args_list], [(self.path,)] * 3)
        self.fx.choose.assert_called_once()
        self.fx.write.assert_not_called()
        self.assertFalse(self.fx.store.directory.exists())
        self.assertEqual(self.path.read_bytes(), self.blob)

    def test_any_change_to_bytes_or_file_identity_is_rejected_without_reading_new_target(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                ticket = self.ready()
                old_count = self.snapshot.call_count
                if replace:
                    new = self.path.with_name("other.tmp")
                    new.write_bytes(self.blob)
                    os.replace(new, self.path)  # same bytes, different inode
                else:
                    before = self.path.stat()
                    self.path.write_bytes(self.blob.replace(b"180", b"190"))
                    os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "source_changed"})
                self.assertEqual(self.snapshot.call_count, old_count)
                self.path.write_bytes(self.blob)

    def test_changed_inventory_or_even_other_supply_never_returns_draft(self):
        ticket = self.ready()
        self.fx.inventory.return_value = {**PLANS, A: ("原计划", False)}
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "inventory_changed"})
        self.fx.inventory.return_value = PLANS
        ticket = self.ready()
        self.snapshot.return_value = snapshot(ac=160)
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "review_stale"})

    def test_cancel_hide_show_expiry_and_wrong_target_do_not_run_provider(self):
        for action, status in (
                (lambda token: self.api.cancel_personal_preset_rebase_locally(token), "review_stale"),
                (lambda _: self.fx.display_round(), "review_stale"),
                (lambda _: setattr(self.clock, "return_value", 220), "review_stale")):
            self.clock.return_value = 100
            ticket = self.offer()
            action(ticket)
            self.assertEqual(self.api.preview_personal_preset_rebase_locally(ticket, B), {"status": status})
        ticket = self.offer()
        self.assertEqual(self.api.preview_personal_preset_rebase_locally(ticket, A), {"status": "invalid_target"})
        self.snapshot.assert_not_called()

    def test_expiry_during_required_file_tail_read_or_close_blocks_both_receipts(self):
        for loading in (False, True):
            with self.subTest(loading=loading):
                self.clock.return_value = 100
                self.fx.read.side_effect = self.fx.fixture_source
                ticket = self.ready() if loading else self.offer()

                @contextmanager
                def late_close(path):
                    with self.fx.fixture_source(path) as evidence:
                        yield evidence
                        self.clock.return_value = 220

                self.fx.read.side_effect = late_close
                action = (lambda: self.api.load_personal_preset_rebase_locally(ticket)) if loading else (
                    lambda: self.api.preview_personal_preset_rebase_locally(ticket, B))
                self.assertEqual(action(), {"status": "review_stale"})
                reads = self.fx.read.call_count
                self.assertEqual(action(), {"status": "review_stale"})
                self.assertEqual(self.fx.read.call_count, reads)

    def test_file_context_and_visibility_checked_at_publication_no_late_success(self):
        ticket = self.ready()

        @contextmanager
        def late_change(path):
            with self.fx.fixture_source(path) as evidence:
                yield evidence
                path.write_bytes(b"changed while open in the emulation")

        self.fx.read.side_effect = late_change
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "source_changed"})
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "review_stale"})
        self.path.write_bytes(self.blob)
        self.fx.read.side_effect = self.fx.fixture_source
        ticket = self.ready()
        self.snapshot.side_effect = lambda *_: self.fx.display_round() or snapshot()
        self.assertEqual(self.api.load_personal_preset_rebase_locally(ticket), {"status": "review_stale"})
        self.assertFalse(self.fx.store.directory.exists())


class SourceWin32Tests(unittest.TestCase):
    def test_exact_metadata_no_recall_and_checked_find_close(self):
        for flags, close_result, expected in ((0x1000, 1, "invalid_selection"), (0x40000, 1, "invalid_selection"),
                                               (0x400, 1, "invalid_selection"), (0, 0, "cleanup_unknown")):
            with self.subTest(flags=flags, close_result=close_result):
                name = Path("local.ppm-draft.json")

                def find(exact_name, pointer):
                    self.assertEqual(exact_name, str(name))
                    data = pointer._obj
                    self.assertIsInstance(data, W.WIN32_FIND_DATAW)
                    data.cFileName, data.dwFileAttributes = name.name, flags
                    return 77

                k = SimpleNamespace(FindFirstFileW=Mock(side_effect=find), FindClose=Mock(return_value=close_result))
                with self.assertRaisesRegex(PersonalPresetError, expected):
                    files._ordinary_named_item(k, name, directory=False)
                k.FindClose.assert_called_once_with(77)

    def test_pinned_read_rechecks_exact_bytes_and_limited_picked_file(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "here.ppm-draft.json"
            path.write_bytes(b'{"abc":1}')
            with patch.object(files, "_verified_path", side_effect=Path), \
                    patch.object(files, "pin_local_ntfs_directory", return_value=nullcontext()), \
                    patch.object(files, "_ordinary_named_item"), \
                    patch.object(files.startup, "_kernel"), \
                    patch.object(files, "_open", return_value=9) as opening, \
                    patch.object(files, "_owned_stream", side_effect=lambda *_, **__: path.open("rb", buffering=0)), \
                    patch.object(files, "_read_source_info"), patch.object(files, "_stamp", return_value=(1, 2, 3, 4, 9, 0)):
                with self.assertRaisesRegex(PersonalPresetError, "^changed$"):
                    with files.open_checked_source(path) as got:
                        self.assertEqual(got.data, b'{"abc":1}')
                        path.write_bytes(b'{"abd":2}')
                opening.assert_called_once_with(path, 0x80000000, 1, 0x00300000)
