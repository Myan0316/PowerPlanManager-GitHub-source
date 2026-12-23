"""Candidate persistence tests use only disposable files and inert drafts."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier, Thread
import unittest
from unittest.mock import patch

import support
from core import rule_candidate_store as module
from core.rule_book import RuleBook, parse_book, to_object
from core.rule_candidate_store import FILENAME, RuleCandidateStore


class RuleCandidateStoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "nested" / FILENAME
        self.store = RuleCandidateStore(self.path)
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
        self.assertEqual(json.loads(raw), self.envelope)
        self.assertEqual(revision, sha256(raw).hexdigest())
        self.assertEqual(self.store.read(), (revision, self.book))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_existing_valid_and_corrupt_candidates_are_never_overwritten_or_reused(self):
        self.path.parent.mkdir()
        for value in (json.dumps(self.envelope).encode(), b"broken"):
            with self.subTest(value=value):
                self.path.write_bytes(value)
                with self.assertRaisesRegex(ValueError, "已存在"):
                    self.store.create(self.book)
                self.assertEqual(self.path.read_bytes(), value)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_invalid_input_and_wrong_filenames_refuse_before_creating_directories(self):
        enabled = replace(self.book, rules=(replace(self.book.rules[0], enabled=True),))
        for book in (None, RuleBook(4, ()), enabled, replace(self.book, interval_seconds=2)):
            with self.subTest(book=book), self.assertRaises(ValueError):
                self.store.create(book)
        for name in ("settings.json", "auto-rule-drafts.json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                RuleCandidateStore(self.path.with_name(name))
        self.assertFalse(self.path.parent.exists())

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
                self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_uncooperative_creator_between_preflight_and_publish_wins(self):
        def raced(_, path):
            Path(path).write_bytes(b"external content")
            raise FileExistsError("simulated atomic collision")
        with patch.object(module.os, "link", side_effect=raced):
            with self.assertRaisesRegex(ValueError, "另一操作"):
                self.store.create(self.book)
        self.assertEqual(self.path.read_bytes(), b"external content")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_two_cooperating_creators_only_one_publishes(self):
        barrier = Barrier(2)
        actual_link = os.link
        successes, failures = [], []
        payloads = [self.book, replace(self.book, interval_seconds=4)]

        def near_link(*args, **kwargs):
            barrier.wait(3)
            return actual_link(*args, **kwargs)

        def create(book):
            try:
                successes.append(RuleCandidateStore(self.path).create(book))
            except Exception as error:
                failures.append(error)

        with patch.object(module.os, "link", side_effect=near_link):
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
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
