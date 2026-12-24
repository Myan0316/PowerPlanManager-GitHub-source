"""The read-only tray oracle cannot turn shell errors into acceptance."""

import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

WINDOWS_TESTS = Path(__file__).resolve().parents[2] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    from desktop_cases import tray_diagnostic as tray


class TrayShellObservationTests(unittest.TestCase):
    def observe(self, hresult, rect):
        def read(identifier, rectangle):
            self.assertEqual(identifier.cbSize, ctypes.sizeof(tray.NotifyIconIdentifier))
            self.assertEqual(identifier.hWnd, 812)
            self.assertEqual(identifier.uID, 4)
            self.assertFalse(any(identifier.guidItem))
            rectangle.left, rectangle.top, rectangle.right, rectangle.bottom = rect
            return hresult
        return tray.shell_rectangle(812, 4, read)

    def test_shell_recognizes_icon_with_nonempty_rect_even_left_of_primary_display(self):
        result = self.observe(0, (-25, 50, -5, 70))
        self.assertEqual(result, {"status": "RECTANGLE_OBSERVED", "hresult": "0x00000000"})

    def test_failure_or_empty_rect_does_not_prove_absence(self):
        for hresult, rect, status, expected in (
            (-2147467259, (0, 0, 25, 25), "QUERY_NOT_CONFIRMED", "0x80004005"),
            (1, (0, 0, 25, 25), "QUERY_NOT_CONFIRMED", "0x00000001"),
            (0, (0, 0, 0, 0), "EMPTY_RECTANGLE", "0x00000000"),
        ):
            with self.subTest(hresult=hresult, rect=rect):
                self.assertEqual(self.observe(hresult, rect), {"status": status, "hresult": expected})

    def test_missing_icon_or_identity_does_not_call_shell(self):
        self.assertEqual(tray.observe_shell_registration(None), {"status": "ICON_UNAVAILABLE"})
        with patch.object(tray, "icon_identity", return_value=None), \
             patch.object(tray, "read_shell_rectangle") as read:
            self.assertEqual(tray.observe_shell_registration(object()), {"status": "IDENTITY_UNAVAILABLE"})
        read.assert_not_called()

    def test_api_error_stays_diagnostic_and_never_exports_raw_exception(self):
        with patch.object(tray, "icon_identity", return_value=(812, 4)), \
             patch.object(tray, "read_shell_rectangle", side_effect=OSError("private path")):
            result = tray.observe_shell_registration(object())
        self.assertEqual(result, {"status": "QUERY_UNAVAILABLE", "exception_type": "OSError"})


class TrayControlTests(unittest.TestCase):
    def control(self, *, add_result=True, fail_read=False, delete_result=True):
        calls = []
        data = tray.ControlNotifyIcon(976, 901, 1, tray.NIF_ICON | tray.NIF_TIP, 0, 23)

        def notify(operation, payload):
            calls.append((operation, payload.hWnd, payload.uID, payload.uFlags))
            return add_result if operation == tray.NIM_ADD else delete_result

        def read(identifier, rect):
            calls.append(("read", identifier.hWnd, identifier.uID))
            if fail_read:
                raise OSError("private data")
            rect.right, rect.bottom = 20, 10
            return 0

        result = tray.control_round(data, notify, read, lambda seconds: calls.append(seconds))
        self.assertEqual(calls[0], (tray.NIM_ADD, 901, 1, tray.NIF_ICON | tray.NIF_TIP))
        self.assertEqual(calls[-1], (tray.NIM_DELETE, 901, 1, 0))
        return result, calls[1:-1]

    def test_sdk_unicode_x64_layout(self):
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            self.skipTest("x64 ABI only")
        kind = tray.ControlNotifyIcon
        self.assertEqual(ctypes.sizeof(kind), 976)
        self.assertEqual((kind.hWnd.offset, kind.hIcon.offset, kind.szTip.offset,
                          kind.guidItem.offset, kind.hBalloonIcon.offset), (8, 32, 40, 952, 968))

    def test_reports_rectangle_and_deletes_exact_control(self):
        result, between = self.control()
        self.assertTrue(result["add_returned_true"])
        self.assertTrue(result["delete_returned_true"])
        self.assertEqual(between, [0, ("read", 901, 1), 0.25, ("read", 901, 1),
                                   1.0, ("read", 901, 1)])
        self.assertEqual([row["status"] for row in result["observations"]],
                         ["RECTANGLE_OBSERVED"] * 3)

    def test_add_false_does_not_read_or_infer_registration(self):
        result, between = self.control(add_result=False, delete_result=False)
        self.assertFalse(result["add_returned_true"])
        self.assertFalse(result["delete_returned_true"])
        self.assertEqual((result["observations"], between), ([], []))

    def test_shell_error_during_read_still_deletes(self):
        result, between = self.control(fail_read=True)
        self.assertTrue(result["delete_returned_true"])
        self.assertEqual(result["observation_error_type"], "OSError")
        self.assertEqual(between, [0, ("read", 901, 1)])
        self.assertNotIn("private data", str(result))


if __name__ == "__main__":
    unittest.main()
