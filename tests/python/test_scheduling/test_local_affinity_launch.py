"""Port/transaction tests only. No real executable, desktop, or native calls."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import unittest
from unittest.mock import Mock

import support  # noqa: F401
from desktop.scheduling import local_affinity_launch as launch


_COORD = {"group_id": 0, "processor_number": 63}
_VOLUME = "\\\\?\\Volume{9543e5da-e904-4fd7-a9a8-562d4e07d004}\\"
_PATH = _VOLUME + "Program Files\\Example\\Trusted Game.exe"


def identity(path=_PATH):
    return launch._TargetIdentity(path, 71, b"f" * 16, (b"a" * 16, b"b" * 16, b"c" * 16))


class Fixture:
    def __init__(self):
        target = identity()
        self.lease = launch._Lease(target, object())
        self.clock = Mock(return_value=10.0)
        self.timers = []

        def timer(_, callback, args):
            item = Mock()
            item.fire = lambda: callback(*args)
            self.timers.append(item)
            return item

        self.timer = Mock(side_effect=timer)
        self.ports = Mock()
        self.ports.choose_protected_executable_natively.return_value = self.lease
        self.ports.inspect_live_lease.return_value = target
        self.ports.active_single_group.return_value = launch._Topology((0, 7, 63))
        self.ports.native_consent.return_value = True
        self.ports.release.return_value = True
        self.dispatched = Mock()

        def start(lease, coordinate, claim):
            if not claim():
                return None
            self.dispatched(lease, coordinate)
            return launch._InitialProcessEvidence(11, 333, 0, 1 << coordinate.processor_number)

        self.start = start
        self.ports.start_confirmed.side_effect = start
        self.controller = launch.LocalAffinityLaunch(ports=self.ports, clock=self.clock, make_timer=self.timer)
        self.controller.set_local_context(True)

    def preview(self):
        return self.controller.prepare(_COORD)

    def run(self):
        return self.controller.confirm(self.preview()["token"])


class LocalAffinityLaunchTests(unittest.TestCase):
    def test_absent_real_backend_never_issues_preview_or_exposes_a_launch(self):
        controller = launch.LocalAffinityLaunch()
        controller.set_local_context(True)
        self.assertEqual(controller.prepare(_COORD), {"status": "unavailable", "reason": "unsupported"})
        self.assertEqual(controller.confirm("fake")["status"], "unavailable")
        self.assertEqual(controller.latest(), {"status": "no_history"})

    def test_picker_preview_does_not_start_and_final_consent_binds_only_token(self):
        f = Fixture()
        preview = f.preview()
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(preview["coordinate"], _COORD)
        self.assertEqual(preview["name"], "Trusted Game.exe")
        self.assertNotIn(_PATH, repr(preview))
        f.ports.choose_protected_executable_natively.assert_called_once_with()
        f.ports.native_consent.assert_not_called()
        f.dispatched.assert_not_called()
        token = preview["token"]
        for inputs in ({"path": _PATH}, {"arguments": []}, {"pid": 11}, {"coordinate": _COORD}):
            with self.assertRaises(TypeError):
                f.controller.confirm(token, **inputs)
        result = f.controller.confirm(token)
        self.assertEqual(result, {"status": "started_initial_affinity_verified",
                                  "name": "Trusted Game.exe", "coordinate": _COORD})
        self.assertEqual(f.controller.confirm(token), result)
        self.assertEqual(f.controller.latest(), result)
        f.ports.native_consent.assert_called_once_with(f.lease, launch._Coordinate(0, 63))
        f.dispatched.assert_called_once_with(f.lease, launch._Coordinate(0, 63))
        f.ports.release.assert_called_once_with(f.lease)
        f.timers[0].cancel.assert_called_once_with()
        self.assertEqual(f.ports.inspect_live_lease.call_count, 2)
        self.assertEqual(f.ports.active_single_group.call_count, 2)

    def test_raw_path_pid_mask_and_other_groups_are_never_renderer_inputs(self):
        f = Fixture()
        for request in ("C:\\Example.exe", {}, {"group_id": 0, "processor_number": True},
                        {"group_id": True, "processor_number": 7}, {"group_id": 1, "processor_number": 0},
                        {"group_id": 0, "processor_number": 64}, {"group_id": 0, "processor_number": 1.0},
                        {"pid": 10}, {"group_id": 0, "processor_number": 5, "mask": 32},
                        {"group_id": 0, "processor_number": 5, "url": "https://example.invalid"}):
            self.assertEqual(f.controller.prepare(request)["status"], "unavailable")
        f.ports.choose_protected_executable_natively.assert_not_called()

    def test_malformed_or_untrusted_observations_cannot_become_a_ticket(self):
        for target in (identity("C:\\Program Files\\Example\\Game.exe"),
                       identity("\\\\remote\\share\\Game.exe"), identity(_PATH + ":stream"),
                       identity(_VOLUME + "Program Files\\..\\Game.exe"),
                       identity(_VOLUME + "Program Files\\Example\\PRN.exe"),
                       identity(_VOLUME + "Program Files\\Example\\script.cmd"),
                       replace(identity(), ancestor_ids=(b"a" * 16,) * 3),
                       replace(identity(), file_id=b"\0" * 16)):
            f = Fixture()
            lease = launch._Lease(target, object())
            f.ports.choose_protected_executable_natively.return_value = lease
            f.ports.inspect_live_lease.return_value = target
            reply = f.preview()
            self.assertEqual(reply, {"status": "unavailable", "reason": "target_not_verified"})
            f.ports.release.assert_called_once_with(lease)
            f.ports.native_consent.assert_not_called()
        for top in (None, launch._Topology((0, 7)), launch._Topology((1, 1, 63)),
                    launch._Topology((True, 63)), launch._Topology((63, 40))):
            f = Fixture()
            f.ports.active_single_group.return_value = top
            self.assertNotIn("token", f.preview())
            f.dispatched.assert_not_called()

    def test_native_cancel_expiry_and_close_each_consume_the_preview(self):
        for invalidation in ("consent", "expire", "hide_reopen", "cancel"):
            with self.subTest(invalidation=invalidation):
                f = Fixture()
                preview = f.preview()
                token = preview["token"]
                if invalidation == "consent":
                    f.ports.native_consent.return_value = False
                elif invalidation == "expire":
                    f.clock.return_value = 55.0
                elif invalidation == "hide_reopen":
                    f.controller.set_local_context(False)
                    f.controller.set_local_context(True)
                else:
                    f.controller.cancel(token)
                self.assertIn(f.controller.confirm(token)["status"], {"not_started", "unavailable"})
                self.assertEqual(f.controller.confirm(token)["status"], "unavailable")
                f.ports.release.assert_called_once_with(f.lease)
                f.ports.start_confirmed.assert_not_called()
        f = Fixture()
        f.ports.choose_protected_executable_natively.return_value = None
        self.assertEqual(f.preview(), {"status": "cancelled"})

    def test_expiry_callback_releases_only_its_ticket_and_start_failure_leaks_no_ticket(self):
        f = Fixture()
        old = f.preview()
        newest = f.preview()
        self.assertNotEqual(old["token"], newest["token"])
        f.timers[0].fire()  # old callback cannot invalidate a different view
        self.assertEqual(f.ports.release.call_count, 1)
        f.timers[1].fire()
        self.assertEqual(f.ports.release.call_count, 2)
        self.assertEqual(f.controller.confirm(newest["token"])["status"], "unavailable")
        f = Fixture()
        f.timer.side_effect = None
        f.timer.return_value.start.side_effect = OSError("cannot create timer")
        self.assertEqual(f.preview()["status"], "unavailable")
        f.ports.release.assert_called_once_with(f.lease)
        f.ports.native_consent.assert_not_called()

    def test_changes_to_original_file_path_ancestor_or_topology_are_not_dispatched(self):
        for changed in (replace(identity(), file_id=b"g" * 16),
                        replace(identity(), canonical_path=_VOLUME + "Program Files\\Example\\Replacement.exe"),
                        replace(identity(), ancestor_ids=(b"z" * 16, b"b" * 16, b"c" * 16)),
                        replace(identity(), volume_serial=72), None):
            f = Fixture()
            preview = f.preview()
            f.ports.inspect_live_lease.return_value = changed
            result = f.controller.confirm(preview["token"])
            self.assertEqual((result["status"], result["reason"]), ("not_started", "observations_changed"))
            f.ports.start_confirmed.assert_not_called()
        f = Fixture()
        preview = f.preview()
        f.ports.active_single_group.return_value = launch._Topology((0, 63))
        self.assertEqual(f.controller.confirm(preview["token"])["reason"], "observations_changed")
        f.ports.start_confirmed.assert_not_called()


    def test_picker_cannot_reuse_stale_epoch_and_releases_exact_returned_lease(self):
        f = Fixture()

        def choose():
            f.controller.set_local_context(False)
            f.controller.set_local_context(True)
            return f.lease

        f.ports.choose_protected_executable_natively.side_effect = choose
        self.assertEqual(f.preview(), {"status": "unavailable", "reason": "not_available"})
        f.ports.inspect_live_lease.assert_not_called()
        f.ports.release.assert_called_once_with(f.lease)
        f.ports.start_confirmed.assert_not_called()

    def test_after_dispatch_claim_closing_does_not_cancel_or_reissue_owned_action(self):
        f = Fixture()
        preview = f.preview()

        def start(lease, coordinate, claim):
            self.assertTrue(claim())
            f.controller.set_local_context(False)
            f.controller.cancel(preview["token"])
            self.assertFalse(claim())
            self.assertEqual(f.controller.latest(), {"status": "no_history"})
            return launch._InitialProcessEvidence(1, 88, 0, 1 << 63)

        f.ports.start_confirmed.side_effect = start
        result = f.controller.confirm(preview["token"])
        self.assertEqual(result["status"], "started_initial_affinity_verified")
        f.controller.set_local_context(True)
        self.assertEqual(f.controller.latest(), result)
        self.assertEqual(f.controller.confirm(preview["token"]), result)
        f.ports.start_confirmed.assert_called_once()

    def test_native_consent_is_outside_lock_duplicate_confirm_cannot_dispatch(self):
        f = Fixture()
        token = f.preview()["token"]
        in_modal, leave_modal = Event(), Event()
        results = []

        def consent(*args):
            in_modal.set()
            return leave_modal.wait(2)

        f.ports.native_consent.side_effect = consent
        runner = Thread(target=lambda: results.append(f.controller.confirm(token)))
        runner.start()
        try:
            self.assertTrue(in_modal.wait(2))
            self.assertEqual(f.controller.confirm(token), {"status": "confirmation_in_progress"})
            self.assertEqual(f.preview()["status"], "unavailable")
            f.controller.set_local_context(False)
            f.controller.set_local_context(True)
        finally:
            leave_modal.set()
            runner.join(2)
        self.assertFalse(runner.is_alive())
        self.assertEqual(results[0]["status"], "not_started")
        f.ports.start_confirmed.assert_not_called()
        f.ports.release.assert_called_once_with(f.lease)

    def test_dispatch_claim_rechecks_cancel_hide_expiry_and_is_once_and_synchronous(self):
        for invalidate in ("cancel", "hide", "expire", "normal"):
            f = Fixture()
            preview = f.preview()
            calls = []

            def start(lease, coordinate, claim):
                if invalidate == "cancel":
                    f.controller.cancel(preview["token"])
                elif invalidate == "hide":
                    f.controller.set_local_context(False)
                    f.controller.set_local_context(True)
                elif invalidate == "expire":
                    f.clock.return_value = 56.0
                other = Thread(target=lambda: calls.append(claim()))
                other.start()
                other.join(2)
                self.assertFalse(other.is_alive())
                calls.extend([claim(), claim()])
                if calls[1]:
                    return launch._InitialProcessEvidence(11, 122, 0, 1 << 63)
                return None

            f.ports.start_confirmed.side_effect = start
            result = f.controller.confirm(preview["token"])
            self.assertEqual(calls, [False, invalidate == "normal", False])
            self.assertEqual(result["status"],
                             "started_initial_affinity_verified" if invalidate == "normal" else "not_started")

    def test_bad_after_claim_never_retries_and_unknown_survives_close_reopen(self):
        for produced in (None, RuntimeError("private adapter details"), launch._InitialProcessEvidence(11, 4, 0, 1),
                         launch._InitialProcessEvidence(11, 4, True, 1 << 63)):
            f = Fixture()
            token = f.preview()["token"]

            def start(lease, coordinate, claim):
                self.assertTrue(claim())
                if isinstance(produced, Exception):
                    raise produced
                return produced

            f.ports.start_confirmed.side_effect = start
            result = f.controller.confirm(token)
            self.assertEqual(result["status"], "launch_unconfirmed")
            self.assertNotIn("private", repr(result))
            self.assertEqual(f.controller.confirm(token), result)
            f.controller.set_local_context(False)
            self.assertEqual(f.controller.latest(), {"status": "no_history"})
            f.controller.set_local_context(True)
            self.assertEqual(f.controller.latest(), result)
            self.assertEqual(f.preview(), {"status": "unavailable", "reason": "prior_launch_unconfirmed"})
            f.ports.start_confirmed.assert_called_once()
            f.ports.choose_protected_executable_natively.assert_called_once()


    def assert_fenced_unknown(self, fixture, token, reason):
        outcome = fixture.controller.latest()
        self.assertEqual((outcome["status"], outcome["reason"]), ("launch_unconfirmed", reason))
        self.assertEqual(fixture.controller.confirm(token), outcome)
        fixture.controller.set_local_context(False)
        fixture.controller.set_local_context(True)
        self.assertEqual(fixture.controller.latest(), outcome)
        self.assertEqual(fixture.preview(), {"status": "unavailable", "reason": "prior_launch_unconfirmed"})
        fixture.ports.start_confirmed.assert_called_once()
        fixture.ports.choose_protected_executable_natively.assert_called_once()

    def test_claim_fences_before_native_dispatch_and_sync_baseexceptions_do_not_reopen(self):
        for error in (KeyboardInterrupt(), SystemExit(13)):
            with self.subTest(error=type(error).__name__):
                f = Fixture()
                token = f.preview()["token"]

                def issued_then_interrupted(lease, coordinate, claim):
                    self.assertTrue(claim())
                    self.assertEqual(f.controller.latest()["status"], "launch_unconfirmed")
                    # Another request cannot gain admission even before the
                    # blocked native call has reported what happened.
                    self.assertEqual(f.preview()["reason"], "prior_launch_unconfirmed")
                    f.dispatched(lease, coordinate)
                    raise error

                f.ports.start_confirmed.side_effect = issued_then_interrupted
                with self.assertRaises(type(error)):
                    f.controller.confirm(token)
                f.dispatched.assert_called_once()
                f.ports.release.assert_called_once_with(f.lease)
                self.assert_fenced_unknown(f, token, "initial_mask_unconfirmed")

    def test_cleanup_baseexception_after_verified_readback_never_clears_unknown(self):
        for operation in ("release", "timer"):
            for error in (KeyboardInterrupt(), SystemExit(13)):
                with self.subTest(operation=operation, error=type(error).__name__):
                    f = Fixture()
                    token = f.preview()["token"]
                    target = f.ports.release if operation == "release" else f.timers[0].cancel
                    target.side_effect = error
                    with self.assertRaises(type(error)):
                        f.controller.confirm(token)
                    f.dispatched.assert_called_once()
                    f.ports.release.assert_called_once_with(f.lease)
                    self.assert_fenced_unknown(f, token, "cleanup_unconfirmed")

    def test_real_async_interrupt_after_claim_fences_without_swallowing_signal(self):
        # A separate interpreter confines the injected signal to this fixture.
        code = '''
from _thread import interrupt_main
from threading import Thread
from time import monotonic
from test_scheduling.test_local_affinity_launch import Fixture
f = Fixture()
token = f.preview()["token"]
def dispatch(lease, coordinate, claim):
    assert claim()
    f.dispatched(lease, coordinate)
    Thread(target=interrupt_main).start()
    until = monotonic() + 2
    while monotonic() < until:
        pass
    raise RuntimeError("the asynchronous interrupt was not delivered")
f.ports.start_confirmed.side_effect = dispatch
try:
    f.controller.confirm(token)
except KeyboardInterrupt:
    pass
else:
    raise AssertionError("the asynchronous interrupt was swallowed")
f.dispatched.assert_called_once()
f.ports.release.assert_called_once()
assert f.controller.latest()["status"] == "launch_unconfirmed"
assert f.controller.confirm(token)["status"] == "launch_unconfirmed"
assert f.preview()["reason"] == "prior_launch_unconfirmed"
print("async-unknown")
'''
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[1],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "async-unknown\n", ""), result.stderr)

    def test_verified_looking_receipt_without_claim_is_unknown_not_success(self):
        f = Fixture()
        f.ports.start_confirmed.side_effect = None
        f.ports.start_confirmed.return_value = launch._InitialProcessEvidence(2, 3, 0, 1 << 63)
        self.assertEqual(f.run()["status"], "launch_unconfirmed")
        self.assertEqual(f.preview()["reason"], "prior_launch_unconfirmed")

    def test_preclaim_error_and_release_failure_have_distinct_safe_outcomes(self):
        f = Fixture()
        f.ports.native_consent.side_effect = ValueError("raw native URL")
        self.assertEqual(f.run()["reason"], "confirmation_failed")
        f.dispatched.assert_not_called()
        self.assertEqual(f.controller.latest(), {"status": "no_history"})
        f = Fixture()
        f.ports.release.return_value = False
        self.assertEqual(f.run()["reason"], "cleanup_unconfirmed")
        self.assertEqual(f.controller.latest()["status"], "launch_unconfirmed")
        f.ports.release.assert_called_once()
        f = Fixture()
        token = f.preview()["token"]
        f.ports.release.return_value = False
        f.controller.cancel(token)
        self.assertEqual(f.preview()["status"], "unavailable")
        f.ports.choose_protected_executable_natively.assert_called_once()
