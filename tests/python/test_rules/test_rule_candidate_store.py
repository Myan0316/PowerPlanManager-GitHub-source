"""Candidate persistence tests use only disposable files and inert drafts."""
from copy import deepcopy
import ctypes
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from threading import Barrier, Thread
import unittest
from unittest.mock import patch

import support
from core.rules import rule_candidate_store as module
from core.rules.rule_book import RuleBook, parse_book, to_object
from core.rules.rule_candidate_store import FILENAME, RuleCandidateStore


class RuleCandidateStoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "nested" / FILENAME
        self.store = RuleCandidateStore(self.path)
        self.lock_path = self.path.with_name(f".{FILENAME}.lock")
        first = {"id": "4dddaf3f-8031-496f-bca5-d257c66efc60", "name": "游戏", "enabled": False,
                 "order": 3, "matches": [{"kind": "name", "value": "game.exe"}],
                 "target": support.PLAN_B, "restore": "previous", "restore_plan": None, "cooldown": 8}
        second = {**first, "id": "ca10e75a-5df5-4d6d-aafe-e0d22f003290", "name": "渲染", "order": 11,
                  "matches": [{"kind": "name", "value": "render.exe"}],
                  "restore": "plan", "restore_plan": support.PLAN_A, "cooldown": 13}
        self.book = parse_book({"version": 1, "interval_seconds": 5, "rules": [second, first]})
        self.envelope = {"version": 1, "state": "staged_disabled", "book": to_object(self.book)}

    def test_missing_read_has_no_side_effect_and_create_preserves_all_ordered_fields(self):
        self.assertEqual(self.store.read(), (None, None))
        self.assertFalse(self.path.parent.exists())
        revision, written = self.store.create(self.book)
        raw = self.path.read_bytes()
        self.assertEqual(written, self.book)
        record = json.loads(raw)
        self.assertRegex(record.pop("instance"), r"^[0-9a-f]{32}$")
        self.assertEqual(record, {**self.envelope, "version": 2})
        self.assertEqual(revision, sha256(raw).hexdigest())
        self.assertEqual(self.store.read(), (revision, self.book))
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock_path})

    def test_existing_valid_and_corrupt_candidates_are_never_overwritten_or_reused(self):
        self.path.parent.mkdir()
        for value in (json.dumps(self.envelope).encode(), b"broken"):
            with self.subTest(value=value):
                self.path.write_bytes(value)
                with self.assertRaisesRegex(ValueError, "已存在"):
                    self.store.create(self.book)
                self.assertEqual(self.path.read_bytes(), value)
                self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock_path})

    def test_invalid_input_and_wrong_filenames_refuse_before_creating_directories(self):
        enabled = replace(self.book, rules=(replace(self.book.rules[0], enabled=True),))
        for book in (None, RuleBook(4, ()), enabled, replace(self.book, interval_seconds=2)):
            with self.subTest(book=book), self.assertRaises(ValueError):
                self.store.create(book)
        for name in ("settings.json", "auto-rule-drafts.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                RuleCandidateStore(self.path.with_name(name))
        self.assertFalse(self.path.parent.exists())

    def test_legacy_envelope_is_still_readable_and_new_instances_have_unique_revisions(self):
        self.path.parent.mkdir()
        self.path.write_text(json.dumps(self.envelope), encoding="utf-8")
        self.assertEqual(self.store.read()[1], self.book)
        self.path.unlink()
        first, _ = self.store.create(self.book)
        with patch.object(module, "_windows_archive", side_effect=lambda src, dst, expected: src.rename(dst)):
            self.store.archive(first)
        second, _ = self.store.create(self.book)
        self.assertNotEqual(first, second)
        self.assertEqual(self.store.read(), (second, self.book))
        with patch.object(module, "_windows_archive") as move, self.assertRaises(ValueError):
            self.store.archive(first)
        move.assert_not_called()

    def test_unknown_duplicate_enabled_and_oversized_files_are_not_absence(self):
        self.path.parent.mkdir()
        active = deepcopy(self.envelope)
        active["book"]["rules"][0]["enabled"] = True
        for raw in (
            b"broken", b'{"version":9,"state":"staged_disabled","book":{}}',
            b'{"version":1,"version":1,"state":"staged_disabled","book":{}}',
            b'{"version":1,"state":"live","book":{}}',
            json.dumps(active).encode(), json.dumps({**self.envelope, "autoStart": True}).encode(),
            b"x" * (module.MAX_BYTES + 1),
        ):
            with self.subTest(length=len(raw)):
                self.path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.store.read()
                self.assertEqual(self.path.read_bytes(), raw)

    def test_symbolic_link_or_non_regular_target_is_not_absent(self):
        self.path.parent.mkdir()
        target = self.path.with_name("do-not-touch.json")
        try:
            self.path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation not available")
        with self.assertRaises(ValueError):
            self.store.read()
        with self.assertRaises(ValueError):
            self.store.create(self.book)
        self.assertTrue(self.path.is_symlink())
        self.assertFalse(target.exists())
        self.path.unlink()
        self.path.mkdir()
        with self.assertRaises(ValueError):
            self.store.read()
        self.assertTrue(self.path.is_dir())

    def test_fsync_and_atomic_publish_failures_remove_only_scratch(self):
        for action in ("fsync", "link"):
            with self.subTest(action=action):
                with patch.object(module.os, action, side_effect=OSError("injected error")):
                    with self.assertRaises(OSError):
                        self.store.create(self.book)
                self.assertFalse(self.path.exists())
                self.assertEqual(set(self.path.parent.iterdir()), {self.lock_path})

    def test_uncooperative_creator_between_preflight_and_publish_wins(self):
        def raced(_, path):
            Path(path).write_bytes(b"external content")
            raise FileExistsError("simulated atomic collision")
        with patch.object(module.os, "link", side_effect=raced):
            with self.assertRaisesRegex(ValueError, "另一操作"):
                self.store.create(self.book)
        self.assertEqual(self.path.read_bytes(), b"external content")
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock_path})

    def test_two_cooperating_creators_only_one_publishes(self):
        barrier = Barrier(2)
        successes, failures = [], []
        payloads = [self.book, replace(self.book, interval_seconds=4)]

        def create(book):
            try:
                barrier.wait(3)
                successes.append(RuleCandidateStore(self.path).create(book))
            except Exception as error:
                failures.append(error)

        workers = [Thread(target=create, args=(book,)) for book in payloads]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(len(successes), 1, failures)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValueError)
        self.assertEqual(self.store.read(), successes[0])
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock_path})

    def test_archive_calls_bound_move_only_for_exact_revision_and_requires_same_lock(self):
        revision, _ = self.store.create(self.book)
        original = self.path.read_bytes()
        with patch.object(module, "_windows_archive") as move:
            for changed in (None, "a" * 64, "X"):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    self.store.archive(changed)
            with module._candidate_writer_lock(self.path), self.assertRaises(ValueError):
                RuleCandidateStore(self.path).archive(revision)
            move.assert_not_called()
        captured = []
        def fake_move(source, destination, expected):
            self.assertEqual(expected, sha256(source.read_bytes()).hexdigest())
            self.assertEqual(source.parent, destination.parent)
            self.assertRegex(destination.name, r"^archived-auto-rules-[0-9a-f]{32}\.json$")
            with self.assertRaises(ValueError):
                RuleCandidateStore(self.path).create(self.book)
            captured.append(destination)
            source.rename(destination)
        with patch.object(module, "_windows_archive", side_effect=fake_move):
            name = self.store.archive(revision)
        self.assertEqual(name, captured[0].name)
        self.assertEqual(captured[0].read_bytes(), original)
        self.assertEqual(self.store.read(), (None, None))
        self.store.create(replace(self.book, interval_seconds=4))
        self.assertEqual(captured[0].read_bytes(), original)

    def test_win32_absolute_rename_record_uses_null_root_and_never_replaces(self):
        class Header(ctypes.Structure):
            _fields_ = [("flags", ctypes.c_uint32), ("root", ctypes.c_void_p),
                        ("length", ctypes.c_uint32), ("filename", ctypes.c_uint16)]

        target = r"\\?\C:\用户\PowerPlanManagerrchived-auto-rules-test.json"
        packet = module._win32_rename_record(target)
        header = Header.from_buffer(packet)
        self.assertEqual(header.flags, 0)
        self.assertIsNone(header.root)
        encoded = target.encode("utf-16-le")
        self.assertEqual(header.length, len(encoded))
        offset = Header.filename.offset
        self.assertEqual(packet.raw[offset:offset + header.length + 2], encoded + bytes(2))

    @unittest.skipUnless(os.name == "nt", "requires real Windows NTFS")
    def test_native_archive_on_windows_never_replaces_existing_archive(self):
        revision, _ = self.store.create(self.book)
        original = self.path.read_bytes()
        token = "a" * 32
        archived = self.path.with_name(f"archived-auto-rules-{token}.json")
        archived.write_bytes(b"existing archive")
        with patch.object(module, "uuid4", return_value=SimpleNamespace(hex=token)):
            with self.assertRaises(OSError):
                self.store.archive(revision)
        self.assertEqual(archived.read_bytes(), b"existing archive")
        self.assertEqual(self.path.read_bytes(), original)
        name = self.store.archive(revision)
        self.assertTrue(name.startswith("archived-auto-rules-"))
        self.assertEqual(self.path.with_name(name).read_bytes(), original)
        self.assertEqual(self.store.read(), (None, None))
        self.store.create(self.book)
        self.assertEqual(self.path.with_name(name).read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
