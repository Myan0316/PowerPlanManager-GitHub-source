"""Focused profile-holder and descriptor boundaries; no native Windows calls."""

import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from desktop.rules import rule_native_profile as bound
from desktop.rules.rule_profile_binding import TokenSnapshot
from test_rules.test_rule_profile_win_system_path import _Fixture  # Existing exact-chain fixture.


_USER = "S-1-5-21-1-2-3-1001"


def sid(text):
    _, revision, authority, *parts = text.split("-")
    return bytes([int(revision), len(parts)]) + int(authority).to_bytes(6, "big") + b"".join(
        int(part).to_bytes(4, "little") for part in parts)


def descriptor(owner=_USER, outsider_mask=0x00120089, *, ace_kind=0):
    def allow(who, mask, kind=0):
        raw = sid(who)
        return struct.pack("<BBHI", kind, 0, 8+len(raw), mask) + raw
    raw_owner = sid(owner)
    aces = allow(_USER, 0x001F01FF) + allow("S-1-5-18", 0x001F01FF) + allow("S-1-1-0", outsider_mask, ace_kind)
    dacl = struct.pack("<BBHHH", 2, 0, 8+len(aces), 3, 0) + aces
    return struct.pack("<BBH4I", 1, 0, 0x8004, 20, 0, 0, 20+len(raw_owner)) + raw_owner + dacl


class NativeProfileContractTests(unittest.TestCase):
    def test_descriptor_rejects_wrong_owner_null_malformed_and_untrusted_write(self):
        approved = descriptor()
        self.assertEqual(bound._safe_descriptor(approved, _USER), approved)
        for raw in (descriptor(owner="S-1-5-32-544"), descriptor(outsider_mask=0x40),
                    descriptor(outsider_mask=0x40000000), descriptor(ace_kind=5), approved[:-1],
                    approved[:16] + b"\0"*4 + approved[20:]):
            with self.assertRaises(bound.ProfileUnavailable):
                bound._safe_descriptor(raw, _USER)

    def test_native_composition_retains_chain_checks_two_exact_owners_and_fences_loss(self):
        fixture = _Fixture()
        native = SimpleNamespace(ports=lambda: fixture.ports, open_relative=Mock(side_effect=lambda parent, name, **options: fixture.open(parent, name)),
                                 descriptor=Mock(return_value=descriptor()))
        stable = (SimpleNamespace(sid=_USER, elevation_type=1),
                  TokenSnapshot(_USER, "S-1-16-8192", 1, 1, True, False, False, True, True, True))
        with patch.object(bound, "_Windows", return_value=native), patch.object(bound, "_caller", return_value=stable):
            with self.assertRaisesRegex(bound.ProfileUnavailable, "再次"):
                with bound.hold_existing_profile() as held:
                    self.assertEqual(fixture.live, set(range(20,26)))
                    self.assertEqual(held.leaf, 25)
                    self.assertEqual(len(held.binding), 64)
                    self.assertEqual([call.args for call in native.open_relative.call_args_list],
                                     [(23, "Local"), (24, "PowerPlanManager")])
                    self.assertTrue(all(call.kwargs["access"] & bound._READ_CONTROL
                                        for call in native.open_relative.call_args_list))
                    native.descriptor.return_value = descriptor(outsider_mask=0)
                    held.verify()
            self.assertFalse(fixture.live)
            self.assertFalse(held.live)
            self.assertEqual(fixture.closed, [25,24,23,22,21,20])

    def test_pending_loss_latches_before_identity_can_be_exposed(self):
        for accessor in ("verify", "leaf", "directory"):
            held = bound._HeldProfile(None, None, None, None, "", ())
            with patch.object(bound, "_PENDING", [object()]):
                with self.assertRaises(bound.ProfileUnavailable):
                    value = getattr(held, accessor)
                    if callable(value):
                        value()
            self.assertFalse(held.live)
            with self.assertRaises(bound.ProfileUnavailable):
                _ = held.leaf

    def test_close_failure_is_categorized_without_catching_a_normal_body_failure(self):
        from dataclasses import replace
        fixture = _Fixture()
        original = fixture.ports.close
        stable = (SimpleNamespace(sid=_USER, elevation_type=1),
                  TokenSnapshot(_USER, "S-1-16-8192", 1, 1, True, False, False, True, True, True))

        def failing_close(handle):
            return original(handle) and handle != 25

        for close in (failing_close, original):
            native = SimpleNamespace(ports=lambda: replace(fixture.ports, close=close),
                                     open_relative=lambda parent, name, **options: fixture.open(parent, name),
                                     descriptor=lambda *args: descriptor())
            with patch.object(bound, "_Windows", return_value=native), patch.object(bound, "_caller", return_value=stable):
                if close is failing_close:
                    with self.assertRaisesRegex(bound.ProfileUnavailable, "句柄"):
                        with bound.hold_existing_profile() as held:
                            pass
                else:
                    with self.assertRaisesRegex(LookupError, "body error"):
                        with bound.hold_existing_profile() as held:
                            raise LookupError("body error")
                self.assertFalse(held.live)
                self.assertFalse(fixture.live)
