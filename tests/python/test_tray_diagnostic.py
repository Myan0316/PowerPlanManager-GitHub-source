"""The read-only tray oracle cannot turn shell errors into acceptance."""

import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

WINDOWS_TESTS = Path(__file__).resolve().parents[1] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    import tray_diagnostic as tray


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


if __name__ == "__main__":
    unittest.main()
