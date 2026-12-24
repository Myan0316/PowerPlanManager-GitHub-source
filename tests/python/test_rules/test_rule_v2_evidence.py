"""In-memory artifact fixtures; no files, registry or Windows interactions."""

from dataclasses import replace
from hashlib import sha256
import json
import unittest

import support
from core.rules import rule_v2_evidence as evidence


OWNER = "a" * 32
PROFILE = "1" * 64
NONCE = "2" * 32
A, B = support.PLAN_A, support.PLAN_B
C = "33333333-3333-4333-8333-333333333333"


def marker(**changes):
    return json.dumps({
        "version": 2, "owner_id": OWNER, "profile_binding": PROFILE, **changes,
    }).encode("utf-8")


def journal(**changes):
    return json.dumps({
        "version": 2, "owner_id": OWNER, "instance": NONCE, "state": "pending",
        "expected": A, "target": B, "observed": None, **changes,
    }).encode("utf-8")


class V2EvidenceTests(unittest.TestCase):
    def test_exact_raw_revision_detects_equivalent_content_replacement(self):
        for parse, raw in ((evidence.parse_marker_bytes, marker()),
                           (evidence.parse_journal_bytes, journal())):
            with self.subTest(parser=parse.__name__):
                rewritten = json.dumps(json.loads(raw), sort_keys=True, indent=2).encode("utf-8") + b"\n"
                first, second = parse(raw), parse(rewritten)
                self.assertEqual(first.revision, sha256(raw).hexdigest())
                self.assertEqual(second.revision, sha256(rewritten).hexdigest())
                self.assertNotEqual(first.revision, second.revision)
                self.assertEqual(first, replace(second, revision=first.revision))
        one, two = evidence.parse_journal_bytes(journal()), evidence.parse_journal_bytes(journal(instance="3" * 32))
        self.assertNotEqual(one.revision, two.revision)

    def test_matching_fields_are_declarations_not_ownership_or_approval(self):
        shown_marker = evidence.parse_marker_bytes(marker())
        shown_journal = evidence.parse_journal_bytes(journal())
        self.assertEqual(shown_marker.owner_id, shown_journal.owner_id)
        self.assertIs(shown_journal.state, evidence.JournalState.PENDING)
        self.assertIsNone(shown_journal.observed)
        for item in (shown_marker, shown_journal):
            for key in ("eligible", "owned", "authorized", "previous_write_succeeded", "approval"):
                self.assertFalse(hasattr(item, key))
            for identifier in (OWNER, PROFILE, NONCE, A, B, item.revision):
                self.assertNotIn(identifier, repr(item))
        with self.assertRaises(evidence.InvalidV2Evidence):
            evidence.parse_marker_bytes(marker(ownership_verified=True))
        with self.assertRaises(evidence.InvalidV2Evidence):
            evidence.parse_journal_bytes(journal(revision="f" * 64))

    def test_valid_pending_confirmed_and_reconciled_keep_their_old_states(self):
        confirmed = evidence.parse_journal_bytes(journal(state="confirmed", observed=B))
        self.assertEqual((confirmed.state, confirmed.observed, confirmed.genesis),
                         (evidence.JournalState.CONFIRMED, B, False))
        for current in (A, B, C):
            reconciled = evidence.parse_journal_bytes(journal(state="reconciled", observed=current))
            self.assertEqual((reconciled.state, reconciled.expected, reconciled.target,
                              reconciled.observed, reconciled.genesis),
                             (evidence.JournalState.RECONCILED, A, B, current, False))
        genesis = evidence.parse_journal_bytes(journal(state="reconciled", expected=None,
                                                      target=None, observed=C))
        self.assertIs(genesis.genesis, True)

    def test_rejects_bounds_v1_bad_utf8_duplicate_and_unknown_fields(self):
        for parse, raw, cap in ((evidence.parse_marker_bytes, marker(), evidence.MAX_MARKER_BYTES),
                                 (evidence.parse_journal_bytes, journal(), evidence.MAX_JOURNAL_BYTES)):
            with self.subTest(parser=parse.__name__):
                self.assertTrue(parse(raw + b" " * (cap - len(raw))).revision)
                for invalid in (None, b"", raw.decode(), bytearray(raw), b"\xff", b"null", b"{}",
                                raw + b" " * (cap - len(raw) + 1),
                                raw.replace(b'"version": 2', b'"version": 1'),
                                raw.replace(b'"version": 2', b'"version": 2.0'),
                                raw.replace(b'"version": 2', b'"version": true'),
                                raw.replace(b'"version": 2', b'"version": 2, "version": 2'),
                                raw[:-1] + b', "unexpected": true}'):
                    with self.assertRaises(evidence.InvalidV2Evidence):
                        parse(invalid)

    def test_marker_and_journal_ids_must_be_canonical_opaque_values(self):
        for raw in (marker(owner_id=OWNER.upper()), marker(owner_id=False), marker(owner_id="a" * 31),
                    marker(profile_binding=r"C:\not\a\trusted\profile"), marker(profile_binding="g" * 64)):
            with self.assertRaises(evidence.InvalidV2Evidence):
                evidence.parse_marker_bytes(raw)
        for raw in (journal(owner_id="a" * 33), journal(instance="1"), journal(instance=False)):
            with self.assertRaises(evidence.InvalidV2Evidence):
                evidence.parse_journal_bytes(raw)

    def test_rejects_contradictory_or_noncanonical_journal_states(self):
        for raw in (journal(state=True), journal(state="acknowledged"), journal(target=A),
                    journal(target=None), journal(expected=None), journal(expected=f"{{{A}}}"),
                    journal(observed=B), journal(state="confirmed", observed=None),
                    journal(state="confirmed", observed=A), journal(state="reconciled", observed=None),
                    journal(state="reconciled", observed=B, expected=None),
                    journal(state="reconciled", observed=B, target=None),
                    journal(state="reconciled", observed=False, expected=None, target=None)):
            with self.assertRaises(evidence.InvalidV2Evidence):
                evidence.parse_journal_bytes(raw)
