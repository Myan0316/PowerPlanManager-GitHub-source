"""Standalone host and native control-contract tests; no Windows launch."""

import ctypes as C
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, call, patch

import support  # noqa: F401
from desktop.scheduling import local_initial_affinity_host as host
from desktop.scheduling import local_initial_affinity_image as image
from desktop.scheduling import local_initial_affinity_selector as selector
from desktop.scheduling import local_initial_affinity_token as token
from desktop.scheduling import local_initial_affinity_win as win
from desktop.rules import rule_profile_win_interactive as interactive


EXE = r"C:\程序\PowerPlanManager-InitialAffinity.exe"
ORDINARY = token._Ordinary("S-1-5-21-1-2-3-1001", 2, 1, frozenset())
CONTEXT = win._Context(ORDINARY, 0b1100, 0b1111)
STATUS = win.LaunchStatus


def ports():
    n = Mock()
    n.context.return_value = CONTEXT
    n.reserve.return_value = 30
    n.select.return_value = 2
    n.start.return_value = STATUS.VERIFIED
    n.release.return_value = n.report.return_value = True
    return n


class HostTests(unittest.TestCase):
    def test_source_entry_is_disabled_without_cli_args_or_backend(self):
        root = Path(__file__).resolve().parents[3]
        for args in ([], ["--enable", "C:\\test.exe", "2"]):
            completed = subprocess.run([sys.executable, str(root / "src" / "affinity_launcher.py"), *args],
                                       capture_output=True, check=False, timeout=10)
            self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (78, b"", b""))

    def test_release_gates_are_independent_and_do_not_initialize_native(self):
        for host_gate, adapter_gate in ((False, False), (True, False), (False, True)):
            with patch.multiple(host, _HOST_ENABLED=host_gate), \
                    patch.object(win, "_RELEASE_ENABLED", adapter_gate), patch.object(host, "_NativeHost") as factory:
                self.assertEqual(host.main(), 78)
            factory.assert_not_called()

    def test_hypothetical_package_rejects_any_argument_and_wrong_native_image(self):
        with patch.multiple(host, _HOST_ENABLED=True, _ENTERED=False), \
                patch.object(win, "_RELEASE_ENABLED", True), \
                patch.object(host.sys, "platform", "win32"), \
                patch.object(host.sys, "frozen", True, create=True), \
                patch.object(host.sys, "executable", EXE), \
                patch.object(host.sysconfig, "get_platform", return_value="win-amd64"), \
                patch.object(host, "_NativeHost") as factory, patch.object(host, "_session") as session:
            for unexpected in ([EXE, "2"], [EXE, "C:\\fake.exe"], ["renamed.exe"]):
                with patch.object(host.sys, "argv", unexpected):
                    self.assertEqual(host.main(), 1)
            factory.assert_not_called()
            factory.return_value.fixed_image.return_value = False
            with patch.object(host.sys, "argv", [EXE]):
                self.assertEqual(host.main(), 1)
                self.assertEqual(host.main(), 1)
            factory.assert_called_once()
            factory.return_value.fixed_image.assert_called_once_with(EXE)
            session.assert_not_called()

    def test_actual_image_observation_not_input_alone(self):
        n = object.__new__(host._NativeHost)
        n._k = Mock()
        n._k.GetCurrentProcess.return_value = win._CALLER

        def read(process, flags, output, count):
            self.assertEqual((process, flags), (win._CALLER, 0))
            output.value = EXE
            C.cast(count, C.POINTER(host._U32)).contents.value = len(EXE)
            return 1

        n._k.QueryFullProcessImageNameW.side_effect = read
        self.assertTrue(n.fixed_image(EXE))
        self.assertFalse(n.fixed_image(EXE.replace("程序", "elsewhere")))
        n._k.QueryFullProcessImageNameW.reset_mock()
        with self.assertRaises(image._Rejected):
            n.fixed_image(EXE.replace(host._EXE, "PowerPlanManager.exe"))
        n._k.QueryFullProcessImageNameW.assert_not_called()

    def test_process_interactivity_must_match_same_ordinary_session(self):
        n = object.__new__(host._InteractiveLaunch)
        Obs = interactive.InteractiveObservation
        active, idle = interactive.ConnectionState.ACTIVE, interactive.ConnectionState.IDLE
        with patch.object(win._Windows, "context", return_value=CONTEXT), \
                patch.object(interactive, "read_interactive_session") as read:
            read.return_value = interactive.InteractiveRead(interactive.InteractiveReadStatus.OBSERVED,
                                                             Obs(ORDINARY.session, active, True, True))
            self.assertEqual(n.context(), CONTEXT)
            for seen in (Obs(1, active, True, True), Obs(ORDINARY.session, idle, True, True),
                         Obs(ORDINARY.session, active, False, True), Obs(ORDINARY.session, active, True, False), None):
                with self.subTest(seen=seen), self.assertRaises(image._Rejected):
                    read.return_value = interactive.InteractiveRead(interactive.InteractiveReadStatus.OBSERVED, seen)
                    n.context()

    def test_mutex_collision_is_not_a_lease_no_inheritance_or_wait(self):
        n = object.__new__(host._NativeHost)
        n._k = Mock()
        n._k.CreateMutexW.side_effect = [30, 31, None, 32]
        n._k.CloseHandle.return_value = 1
        with patch.object(C, "set_last_error", create=True) as init, \
                patch.object(C, "get_last_error", side_effect=[0, 183, 5, 5], create=True):
            self.assertEqual(n.reserve(ORDINARY), 30)
            self.assertIsNone(n.reserve(ORDINARY))
            self.assertIsNone(n.reserve(ORDINARY))
            self.assertIsNone(n.reserve(ORDINARY))
            self.assertTrue(n.release(30))
        self.assertEqual(init.call_args_list, [call(0)] * 4)
        self.assertEqual(n._k.CreateMutexW.call_args_list, [call(None, False, host._mutex_name(ORDINARY))] * 4)
        self.assertEqual(n._k.CloseHandle.call_args_list, [call(31), call(32), call(30)])
        self.assertFalse(any("Wait" in row[0] or "ReleaseMutex" in row[0] for row in n._k.mock_calls))
        self.assertTrue(host._mutex_name(ORDINARY).startswith("Local\\"))
        other = token._Ordinary(ORDINARY.sid, 3, 1, frozenset())
        self.assertNotEqual(host._mutex_name(ORDINARY), host._mutex_name(other))
        with self.assertRaises(image._Rejected):
            host._mutex_name(token._Ordinary("unexpected", 2, 1, frozenset()))

    def test_single_dispatch_and_result_while_exclusive(self):
        native = ports()
        clock = lambda: 50.0
        self.assertIs(host._session(native, clock=clock), STATUS.VERIFIED)
        self.assertEqual(native.mock_calls, [call.context(), call.reserve(ORDINARY), call.select((2, 3)),
                                            call.start(2, CONTEXT, 230.0, clock),
                                            call.report(STATUS.VERIFIED), call.release(30)])

    def test_no_dispatch_without_reservation_valid_choice_or_live_session(self):
        for reserve, choice, then, expected in (
                (None, 2, 2, STATUS.UNAVAILABLE), (30, None, 2, STATUS.CANCELLED),
                (30, 4, 2, STATUS.NOT_STARTED), (30, True, 2, STATUS.NOT_STARTED),
                (30, 2, 181, STATUS.NOT_STARTED), (30, 2, float("nan"), STATUS.NOT_STARTED)):
            native = ports()
            native.reserve.return_value, native.select.return_value = reserve, choice
            clock = Mock(side_effect=[1.0, then])
            with self.subTest(reserve=reserve, choice=choice, then=then):
                self.assertIs(host._session(native, clock=clock), expected)
                native.start.assert_not_called()
                if reserve is None:
                    native.release.assert_not_called()
                    native.select.assert_not_called()
                else:
                    native.release.assert_called_once_with(reserve)

    def test_lost_result_kept_unknown_and_no_retry(self):
        for failure in ("start", "malformed", "report", "release"):
            native = ports()
            if failure == "start":
                native.start.side_effect = OSError
            elif failure == "malformed":
                native.start.return_value = ""
            elif failure == "report":
                native.report.return_value = False
            else:
                native.release.side_effect = OSError
            with self.subTest(failure=failure):
                self.assertIs(host._session(native, clock=lambda: 1.0), STATUS.UNCONFIRMED)
                self.assertEqual(native.start.call_count, 1)
                self.assertEqual(native.release.call_count, 1)

    def test_ordinary_context_and_deadline_bounded_through_native_adapter(self):
        for fail_at in ("before", "context", "picker", "confirmation", "dispatch"):
            native = Mock()
            eq = win._Context("ordinary", 0b1100, 0b1111)
            native.context.side_effect = [eq, eq, win._Context("ordinary", 0b0100, 0b1111)]
            native.choose.return_value = image._Image(Mock(), [10, 11])
            native.consent.return_value = native.close.return_value = True
            first = {"before": 180, "context": 1, "picker": 1, "confirmation": 1, "dispatch": 1}[fail_at]
            second = 180 if fail_at == "picker" else 7
            third = 180 if fail_at == "confirmation" else 8
            fourth = 180 if fail_at == "dispatch" else 9
            self.assertIs(win._attempt(native, 2, session_deadline=180, expected_initial=(
                win._Context("different", 0b1100, 0b1111) if fail_at == "context" else eq),
                clock=Mock(side_effect=[first, second, third, fourth])), STATUS.NOT_STARTED)
            native.dispatch.assert_not_called()
            if fail_at in ("before", "context"):
                native.choose.assert_not_called()
            if fail_at == "picker":
                native.consent.assert_not_called()
                native.close.assert_called_once_with([10, 11])


class SelectorTests(unittest.TestCase):
    def test_dialog_template_contains_four_controls_aligned(self):
        raw = selector._dialog_template()
        style, _, count, *coords = struct.unpack_from("<IIHhhhh", raw)
        self.assertEqual(count, 4)
        self.assertTrue(style & 0x40)
        pos = 18 + 4

        def consume_string(at):
            while raw[at:at + 2] != b"\0\0":
                at += 2
                self.assertLess(at, len(raw))
            return at + 2

        pos = consume_string(pos)  # title
        self.assertEqual(struct.unpack_from("<H", raw, pos)[0], 9)
        pos = consume_string(pos + 2)
        ids = []
        for _ in range(count):
            pos += -pos % 4
            fields = struct.unpack_from("<IIhhhhHHH", raw, pos)
            self.assertEqual(fields[-2], 0xFFFF)
            ids.append((fields[-3], fields[-1]))
            pos = consume_string(pos + 22)
            self.assertEqual(raw[pos:pos + 2], b"\0\0")
            pos += 2
        self.assertEqual(ids, [(0xFFFF, 0x82), (selector._COMBO, 0x85), (1, 0x80), (2, 0x80)])
        self.assertEqual(pos, len(raw))

    def test_native_choice_checks_no_default_and_tracks_actual_row_index(self):
        send, end, enable = Mock(side_effect=[0, 1, -1, 1, 1]), Mock(return_value=1), Mock(return_value=True)
        proc, result = selector._contents((2, 57), send, end, enable)
        self.assertEqual(proc(7, selector._WM_INITDIALOG, 0, 0), 1)
        enable.assert_called_once_with(7, False)
        self.assertEqual(proc(7, selector._WM_COMMAND, selector._CMD_OK, 0), 1)
        end.assert_not_called()
        self.assertEqual(proc(7, selector._WM_COMMAND, (1 << 16) | selector._COMBO, 0), 1)
        enable.assert_called_with(7, True)
        self.assertEqual(proc(7, selector._WM_COMMAND, selector._CMD_OK, 0), 1)
        end.assert_called_once_with(7, selector._FIRST_ROW + 1)
        self.assertEqual(result(selector._FIRST_ROW + 1), 57)
        with self.assertRaises(image._Rejected):
            result(selector._FIRST_ROW)

    def test_failure_is_not_cancellation(self):
        for native in (-1, 12, RuntimeError()):
            send = Mock(side_effect=[native])
            end = Mock(return_value=1)
            proc, result = selector._contents((2,), send, end, Mock())
            proc(7, selector._WM_INITDIALOG, 0, 0)
            end.assert_called_once_with(7, selector._FAILURE)
            with self.assertRaises(image._Rejected):
                result(selector._CANCEL)

    def test_only_real_modal_close_is_cancellation(self):
        end = Mock(return_value=1)
        proc, result = selector._contents((3,), Mock(return_value=0), end, Mock(return_value=True))
        proc(7, selector._WM_INITDIALOG, 0, 0)
        with self.assertRaises(image._Rejected):
            result(selector._CANCEL)
        proc(7, selector._WM_CLOSE, 0, 0)
        end.assert_called_once_with(7, selector._CANCEL)
        self.assertIsNone(result(selector._CANCEL))

    def test_invalid_list_never_becomes_native_ui_data(self):
        for invalid in ((), ("2",), (True,), (0, 0), (-1,), (64,), (5, 1), [2]):
            with self.subTest(value=invalid), self.assertRaises(image._Rejected):
                selector._check_choices(invalid)


if __name__ == "__main__":
    unittest.main()
