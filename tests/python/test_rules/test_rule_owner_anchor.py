"""No native registry access: the Win32 boundary and artifacts are injected."""

import ctypes
from ctypes import wintypes
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, patch

import support  # make the source tree importable for isolated discovery
from desktop.rules import rule_owner_anchor as ownership


OWNER = "a" * 32
FOREIGN = "b" * 32
PROFILE = "1" * 64
OTHER_PROFILE = "2" * 64
GENESIS = "3" * 64
LATER = "4" * 64
AnchorStatus = ownership.AnchorStatus
ArtifactStatus = ownership.ArtifactStatus
Disposition = ownership.Disposition


def record(**changes):
    return json.dumps({
        "version": 2, "phase": "enrolled_unarmed", "owner_id": OWNER,
        "profile_binding": PROFILE, "genesis_revision": GENESIS, **changes,
    }).encode("utf-8")


def fake_read(raw):
    return ownership.read_anchor(Mock(spec=ownership.AnchorReadPort, **{"read_value.return_value": raw}))


class ReadTests(unittest.TestCase):
    def reader(self, *, raw=None, opened=0, queried=0, closed=0, kind=3, length=None, handle=43):
        if raw is None:
            raw = record()
        lib = Mock(spec_set=["RegOpenKeyExW", "RegQueryValueExW", "RegCloseKey"])

        def open_key(root, key, option, access, output):
            self.assertEqual(root.value, ctypes.c_void_p(-2147483647).value)
            self.assertEqual(key, r"Software\PowerPlanManager\RuleJournalOwnershipV2")
            self.assertEqual(option, 8)  # Open a leaf key itself, not a symbolic target.
            self.assertEqual(access, 1)  # KEY_QUERY_VALUE only.
            if opened == 0:
                ctypes.cast(output, ctypes.POINTER(wintypes.HKEY)).contents.value = handle
            return opened

        def query_value(key, name, reserved, output_type, buffer, output_length):
            self.assertEqual(key.value, handle)
            self.assertEqual(name, "Record")
            self.assertIsNone(reserved)
            count = ctypes.cast(output_length, ctypes.POINTER(wintypes.DWORD)).contents
            self.assertEqual(count.value, ownership._MAX_BYTES)
            self.assertEqual(ctypes.sizeof(buffer), ownership._MAX_BYTES)
            ctypes.cast(output_type, ctypes.POINTER(wintypes.DWORD)).contents.value = kind
            if queried == 0 and len(raw) <= count.value:
                ctypes.memmove(buffer, raw, len(raw))
            count.value = len(raw) if length is None else length
            return queried

        def close_key(key):
            self.assertEqual(key.value, handle)
            return closed

        lib.RegOpenKeyExW.side_effect = open_key
        lib.RegQueryValueExW.side_effect = query_value
        lib.RegCloseKey.side_effect = close_key
        return lib, ownership.WindowsAnchorReadPort(library=lib)

    def test_open_queries_fixed_bounded_binary_and_closes_exact_owned_handle(self):
        lib, port = self.reader()
        result = ownership.read_anchor(port)
        self.assertEqual(result.status, AnchorStatus.PRESENT)
        self.assertEqual([call[0] for call in lib.mock_calls],
                         ["RegOpenKeyExW", "RegQueryValueExW", "RegCloseKey"])
        for identifier in (OWNER, PROFILE, GENESIS):
            self.assertNotIn(identifier, repr(result))
            self.assertNotIn(identifier, repr(result._record))

    def test_only_verified_key_not_found_is_missing(self):
        for error, status in ((2, AnchorStatus.MISSING), (3, AnchorStatus.UNAVAILABLE),
                              (5, AnchorStatus.UNAVAILABLE), (6, AnchorStatus.UNAVAILABLE)):
            with self.subTest(error=error):
                lib, port = self.reader(opened=error)
                self.assertEqual(ownership.read_anchor(port).status, status)
                lib.RegQueryValueExW.assert_not_called()
                lib.RegCloseKey.assert_not_called()
        lib, port = self.reader(handle=None)
        self.assertEqual(ownership.read_anchor(port).status, AnchorStatus.UNAVAILABLE)
        lib.RegQueryValueExW.assert_not_called()
        lib.RegCloseKey.assert_not_called()

    def test_empty_or_torn_key_and_more_data_never_count_as_absence(self):
        for options, status in (({"queried": 2}, AnchorStatus.INVALID),
                                ({"queried": 234, "length": 100000}, AnchorStatus.INVALID),
                                ({"queried": 5}, AnchorStatus.UNAVAILABLE),
                                ({"queried": 1018}, AnchorStatus.UNAVAILABLE),
                                ({"kind": 1}, AnchorStatus.INVALID),
                                ({"length": 0}, AnchorStatus.INVALID),
                                ({"length": 513}, AnchorStatus.INVALID),
                                ({"closed": 5}, AnchorStatus.UNAVAILABLE)):
            with self.subTest(options=options):
                lib, port = self.reader(**options)
                self.assertEqual(ownership.read_anchor(port).status, status)
                lib.RegQueryValueExW.assert_called_once()
                lib.RegCloseKey.assert_called_once()

    def test_no_library_loaded_until_explicit_read_and_load_failure_is_unavailable(self):
        with patch.object(ownership, "_advapi32", side_effect=OSError("cannot load")) as native:
            port = ownership.WindowsAnchorReadPort()
            native.assert_not_called()
            self.assertEqual(ownership.read_anchor(port).status, AnchorStatus.UNAVAILABLE)
            native.assert_called_once_with()

    def test_unimplemented_injected_port_cannot_attest_absence(self):
        class UnimplementedPort(ownership.AnchorReadPort):
            pass

        self.assertEqual(ownership.read_anchor(UnimplementedPort()).status, AnchorStatus.UNAVAILABLE)

    def test_portable_schema_rejects_duplicates_noncanonical_types_and_fields(self):
        for raw in (b"", b"x" * 513, b"\xff", b"{", b'{"version":2,"version":2}',
                    "not bytes", bytearray(record()), record(version=1), record(version=2.0),
                    record(version=True), record(owner_id=OWNER.upper()), record(owner_id=False),
                    record(profile_binding="some-profile"), record(extra="ignored?"),
                    record(phase="recovered"), record(phase=["enrolled_unarmed"]),
                    record(phase="enrolled_unarmed", genesis_revision=None),
                    record(phase="provisioning_unarmed"), record(phase="ever_eligible", genesis_revision=True)):
            with self.subTest(raw=raw):
                self.assertEqual(fake_read(raw).status, AnchorStatus.INVALID)
        self.assertEqual(fake_read(None).status, AnchorStatus.MISSING)
        self.assertEqual(fake_read(record(phase="provisioning_unarmed", genesis_revision=None)).status,
                         AnchorStatus.PRESENT)


class StateTableTests(unittest.TestCase):
    missing_marker = ownership.MarkerEvidence(ArtifactStatus.MISSING)
    missing_journal = ownership.JournalEvidence(ArtifactStatus.MISSING)
    marker = ownership.MarkerEvidence(ArtifactStatus.BOUND, OWNER, PROFILE)
    journal = ownership.JournalEvidence(ArtifactStatus.BOUND, OWNER, GENESIS, genesis=True)
    later = ownership.JournalEvidence(ArtifactStatus.BOUND, OWNER, LATER)

    def disposition(self, anchor, *, marker=None, journal=None, profile=PROFILE):
        return ownership.classify_ownership(
            anchor, trusted_profile_binding=profile,
            marker=self.marker if marker is None else marker,
            journal=self.journal if journal is None else journal,
        )

    def test_readable_absence_keeps_default_and_does_not_adopt_other_artifacts(self):
        missing = fake_read(None)
        self.assertEqual(self.disposition(missing, marker=self.missing_marker,
                                          journal=self.missing_journal, profile=None), Disposition.LEGACY_DEFAULT)
        for marker, journal in ((self.marker, self.journal),
                                (self.missing_marker, self.journal),
                                (self.marker, self.missing_journal),
                                (self.missing_marker, ownership.JournalEvidence(ArtifactStatus.UNVERIFIED))):
            with self.subTest(marker=marker, journal=journal):
                self.assertEqual(self.disposition(missing, marker=marker, journal=journal),
                                 Disposition.UNOWNED_HISTORY)
        unavailable = ownership.AnchorRead(AnchorStatus.UNAVAILABLE)
        self.assertEqual(self.disposition(unavailable, marker=self.missing_marker, journal=self.missing_journal),
                         Disposition.ANCHOR_UNAVAILABLE)
        invalid = fake_read(b"invalid")
        self.assertEqual(self.disposition(invalid, marker=self.missing_marker, journal=self.missing_journal),
                         Disposition.ANCHOR_INVALID)
        self.assertEqual(self.disposition(missing, marker=ownership.MarkerEvidence(ArtifactStatus.UNAVAILABLE),
                                          journal=self.missing_journal), Disposition.ARTIFACT_UNAVAILABLE)

    def test_provisioning_retains_no_authority_at_all_file_boundaries(self):
        reserved = fake_read(record(phase="provisioning_unarmed", genesis_revision=None))
        for marker, journal in ((self.missing_marker, self.missing_journal),
                                (self.marker, self.missing_journal),
                                (self.missing_marker, self.journal),
                                (self.marker, self.journal)):
            with self.subTest(marker=marker, journal=journal):
                self.assertEqual(self.disposition(reserved, marker=marker, journal=journal),
                                 Disposition.PROVISIONING_INCOMPLETE)
        self.assertEqual(self.disposition(reserved, journal=self.later), Disposition.OWNERSHIP_CONFLICT)

    def test_enrolled_unarmed_matches_the_exact_original_genesis_only(self):
        enrolled = fake_read(record())
        self.assertEqual(self.disposition(enrolled), Disposition.OWNED_UNARMED_GENESIS)
        for journal in (self.later, replace(self.journal, revision=LATER), replace(self.journal, genesis=False)):
            self.assertEqual(self.disposition(enrolled, journal=journal), Disposition.OWNERSHIP_CONFLICT)
        self.assertEqual(self.disposition(enrolled, journal=self.missing_journal), Disposition.OWNED_HISTORY_MISSING)

    def test_ever_eligible_does_not_recover_after_restart_or_deletion_of_both_files(self):
        eligible = fake_read(record(phase="ever_eligible"))
        for seen in (self.journal, self.later):
            self.assertEqual(self.disposition(eligible, journal=seen), Disposition.OWNED_HISTORY_REVIEW_REQUIRED)
        self.assertEqual(self.disposition(eligible, marker=self.missing_marker, journal=self.missing_journal),
                         Disposition.OWNED_HISTORY_MISSING)
        self.assertEqual(self.disposition(eligible, journal=replace(self.journal, revision=LATER)),
                         Disposition.OWNERSHIP_CONFLICT)

    def test_owner_profile_v1_or_forged_artifact_cannot_establish_match(self):
        eligible = fake_read(record(phase="ever_eligible"))
        self.assertEqual(self.disposition(eligible, profile=None), Disposition.PROFILE_UNVERIFIED)
        self.assertEqual(self.disposition(eligible, profile=r"C:\guessed\profile"), Disposition.PROFILE_UNVERIFIED)
        self.assertEqual(self.disposition(eligible, profile=OTHER_PROFILE), Disposition.PROFILE_MISMATCH)
        for marker, journal in ((replace(self.marker, owner_id=FOREIGN), self.journal),
                                (replace(self.marker, profile_binding=OTHER_PROFILE), self.journal),
                                (self.marker, replace(self.journal, owner_id=FOREIGN)),
                                (self.marker, ownership.JournalEvidence(ArtifactStatus.UNVERIFIED)),
                                (self.marker, ownership.JournalEvidence(ArtifactStatus.INVALID)),
                                (self.marker, ownership.JournalEvidence(ArtifactStatus.MISSING, owner_id=OWNER)),
                                (self.marker, replace(self.journal, genesis=1))):
            with self.subTest(marker=marker, journal=journal):
                self.assertEqual(self.disposition(eligible, marker=marker, journal=journal),
                                 Disposition.OWNERSHIP_CONFLICT)
