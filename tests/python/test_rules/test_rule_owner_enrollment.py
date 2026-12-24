"""Narrow transaction tests for the closed production composition."""

from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import support  # noqa: F401
from core.rules.rule_v2_evidence import parse_journal_bytes, parse_marker_bytes
from desktop.rules import rule_owner_enrollment as enroll
from desktop.rules.rule_native_artifact_write import NativeGenesisRead
from desktop.rules.rule_owner_anchor import AnchorStatus, Phase, read_anchor


_ACTIVE = "00000000-0000-0000-0000-000000000001"
_OTHER = "00000000-0000-0000-0000-000000000002"


class EnrollmentFixture:
    def __init__(self):
        self.epoch = 1
        self.raw = None
        self.files = {}
        self.events = []
        self.fail_journal = False
        self.inside_files = False
        self.hide_at_put = None
        self.hide_at_create = None
        self.confirm = True
        self.active = _ACTIVE
        self.visible_after_consent = True
        self.lease = enroll.DesktopWriterLease(None, 1)
        self.profile = SimpleNamespace(binding="a"*64, caller=object(), snapshot=object(),
                                       security=(b"a", b"b"), verify=lambda: True)

    @contextmanager
    def guard(self):
        yield True

    @contextmanager
    def pin(self):
        yield self.profile

    def consent(self, title, text):
        self.events.append("consent")
        if not self.visible_after_consent:
            self.epoch += 1
        return self.confirm

    def read_value(self):
        return self.raw

    def anchor_absent(self):
        return self.raw is None

    def files_absent(self):
        return not self.files

    @contextmanager
    def create_new(self, still_consented):
        assert self.raw is None

        def put(raw):
            phase = read_anchor(SimpleNamespace(read_value=lambda: raw))._record.phase
            if phase is self.hide_at_put:
                self.epoch += 1
            still_consented()
            self.raw = raw
            if phase is Phase.ENROLLED_UNARMED:
                assert self.inside_files
            self.events.append(phase)
        yield put

    def create(self, name, raw, verify, still_consented):
        verify()
        if name == self.hide_at_create:
            self.epoch += 1
        still_consented()
        assert read_anchor(self)._record.phase is Phase.PROVISIONING_UNARMED
        assert name not in self.files
        self.events.append(name)
        if name == enroll.JOURNAL and self.fail_journal:
            raise OSError("private path")
        self.files[name] = raw
        return name

    @contextmanager
    def hold_verified(self, leaves):
        assert leaves == (enroll.MARKER, enroll.JOURNAL)
        self.events.append("both_held")
        self.inside_files = True
        try:
            yield NativeGenesisRead(*(self.files[name] for name in leaves))
        finally:
            self.inside_files = False

    def run(self, *, test_admission=True):
        anchor = SimpleNamespace(absent=self.anchor_absent, create_new=self.create_new, read_value=self.read_value)
        leaves = SimpleNamespace(absent=self.files_absent, create=self.create, hold_verified=self.hold_verified)
        with (patch.object(enroll, "_RELEASE_ADMITTED", test_admission),
              patch.object(enroll, "hold_existing_profile", self.pin),
              patch.object(enroll, "NativeEnrollmentAnchor", return_value=anchor),
              patch.object(enroll, "NativeGenesisFiles", return_value=leaves),
              patch.object(enroll.power_plans, "list_plans",
                           return_value=[{"id": _ACTIVE, "active": True, "name": "Normal"}]),
              patch.object(enroll.power_plans, "get_active_plan_id", side_effect=lambda: self.active)):
            return enroll.enroll_local_rule_owner(writer_lease=self.lease, app_guard=self.guard,
                                                  visible_epoch=lambda: self.epoch, confirm_in_native_window=self.consent)


class RuleOwnerEnrollmentTests(unittest.TestCase):
    def test_release_never_admits_and_cancel_or_changed_view_leaves_nothing(self):
        self.assertIs(enroll._RELEASE_ADMITTED, False)
        fixture = EnrollmentFixture()
        self.assertEqual(fixture.run(test_admission=False), "blocked")
        self.assertEqual(fixture.events, [])
        fixture.confirm = False
        self.assertEqual(fixture.run(), "cancelled")
        self.assertEqual(fixture.events, ["consent"])
        fixture.confirm, fixture.visible_after_consent = True, False
        self.assertEqual(fixture.run(), "blocked")
        self.assertEqual(fixture.events, ["consent", "consent"])
        self.assertIsNone(fixture.raw)
        self.assertEqual(fixture.files, {})

    def test_both_owned_files_locked_and_exact_genesis_hashed_before_enrollment(self):
        fixture = EnrollmentFixture()
        self.assertEqual(fixture.run(), "enrolled_unarmed")
        self.assertEqual(fixture.events, ["consent", Phase.PROVISIONING_UNARMED, enroll.MARKER,
                                          enroll.JOURNAL, "both_held", Phase.ENROLLED_UNARMED])
        record = read_anchor(fixture)._record
        marker = parse_marker_bytes(fixture.files[enroll.MARKER])
        journal = parse_journal_bytes(fixture.files[enroll.JOURNAL])
        self.assertEqual((record.owner_id, record.profile_binding, record.genesis_revision),
                         (journal.owner_id, marker.profile_binding, journal.revision))
        self.assertTrue(journal.genesis)
        self.assertEqual(journal.observed, _ACTIVE)

    def test_partial_publication_is_neither_enrolled_nor_a_retry(self):
        fixture = EnrollmentFixture()
        fixture.fail_journal = True
        self.assertEqual(fixture.run(), "enrollment_unconfirmed")
        self.assertEqual(read_anchor(fixture)._record.phase, Phase.PROVISIONING_UNARMED)
        self.assertIn(enroll.MARKER, fixture.files)
        before = fixture.events.copy()
        fixture.fail_journal = False
        self.assertEqual(fixture.run(), "blocked")
        self.assertEqual(fixture.events, before)

    def test_existing_controller_changed_active_or_unowned_artifact_block_without_mutation(self):
        for scenario in ("controller", "active", "artifact"):
            fixture = EnrollmentFixture()
            if scenario == "controller":
                fixture.lease.bind()
            elif scenario == "active":
                fixture.active = _OTHER
            else:
                fixture.files[enroll.MARKER] = b""
            self.assertEqual(fixture.run(), "blocked")
            self.assertIs(read_anchor(fixture).status, AnchorStatus.MISSING)
            self.assertNotIn(Phase.PROVISIONING_UNARMED, fixture.events)

    def test_native_new_key_is_a_single_relative_nonvolatile_no_reparse_create(self):
        from contextlib import ExitStack
        import ctypes as C
        from desktop.rules import rule_native_anchor_write as native

        writer = object.__new__(native.NativeEnrollmentAnchor)
        closed = []

        def create(out, rights, attrs, title, cls, options, action):
            data = C.cast(attrs, C.POINTER(native._ObjectAttributes)).contents
            name = data.name.contents
            self.assertEqual((data.parent, data.flags, options), (55, 0x1140, 0))
            self.assertEqual(C.string_at(name.buffer, name.length).decode("utf-16-le"),
                             "RuleJournalOwnershipV2")
            C.cast(out, C.POINTER(C.c_void_p)).contents.value = 56
            C.cast(action, C.POINTER(C.c_uint32)).contents.value = native._CREATED_NEW_KEY
            return 0

        writer._create = create
        writer._close = lambda handle: closed.append(handle) or 0
        with ExitStack() as stack:
            self.assertEqual(writer._create_key(stack, 55, "RuleJournalOwnershipV2", 1, lambda: None), (56, True))
        self.assertEqual(closed, [56])

    def test_hide_during_native_prepublication_checks_keeps_provisioning_and_never_retries(self):
        for where in ("first_value", "first_file", "final_value"):
            fixture = EnrollmentFixture()
            if where == "first_value":
                fixture.hide_at_put = Phase.PROVISIONING_UNARMED
            elif where == "first_file":
                fixture.hide_at_create = enroll.MARKER
            else:
                fixture.hide_at_put = Phase.ENROLLED_UNARMED
            self.assertEqual(fixture.run(), "enrollment_unconfirmed")
            anchor = read_anchor(fixture)
            if where == "first_value":
                self.assertIs(anchor.status, AnchorStatus.MISSING)
            else:
                self.assertEqual(anchor._record.phase, Phase.PROVISIONING_UNARMED)
            self.assertEqual(len(fixture.files), 2 if where == "final_value" else 0)
            self.assertNotIn(Phase.ENROLLED_UNARMED, fixture.events)

    def test_real_native_create_adapters_reject_revoked_consent_at_dispatch(self):
        import ctypes as C
        from contextlib import ExitStack
        from desktop.rules import rule_native_anchor_write as native
        from desktop.rules import rule_native_profile as bound

        def reject():
            raise bound.ProfileUnavailable("revoked")

        create = unittest.mock.Mock()
        owner = object.__new__(native.NativeEnrollmentAnchor)
        owner._create = create
        with ExitStack() as stack, self.assertRaises(bound.ProfileUnavailable):
            owner._create_key(stack, 9, "RuleJournalOwnershipV2", 1, reject)
        profile = object.__new__(bound._Windows)
        profile.create = create
        with self.assertRaises(bound.ProfileUnavailable):
            profile.open_relative(9, enroll.MARKER, create=True, file=True, before_create=reject)
        create.assert_not_called()
