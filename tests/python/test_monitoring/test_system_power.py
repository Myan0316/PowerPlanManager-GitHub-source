"""Windows power source reads do not require a monitoring session."""
import ctypes as ct
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from core.platform import system_power


class SystemPowerTests(unittest.TestCase):
    def fake_window_status(self, ac, flags, result=1):
        def fill(pointer):
            status = ct.cast(pointer, ct.POINTER(system_power.PowerStatus)).contents
            status.ac, status.flags = ac, flags
            return result

        native = Mock(side_effect=fill)
        library = patch.object(ct, "WinDLL", create=True,
                               return_value=SimpleNamespace(GetSystemPowerStatus=native))
        return native, library

    def test_layout_matches_windows(self):
        status = system_power.PowerStatus
        self.assertEqual(12, ct.sizeof(status))
        self.assertEqual((0, 1, 2, 3, 4, 8),
                         tuple(getattr(status, name).offset for name, _ in status._fields_))
        self.assertEqual(255, status(ac=255).ac)

    def test_known_online_and_offline_with_battery(self):
        for ac, flags, expected in ((1, 8, "ac"), (0, 0, "battery"), (0, 4, "battery")):
            with self.subTest(ac=ac, flags=flags):
                native, library = self.fake_window_status(ac, flags)
                with library as load:
                    result = system_power.read()
                self.assertEqual({"source": expected, "battery_present": True}, result)
                native.assert_called_once()
                self.assertEqual([ct.POINTER(system_power.PowerStatus)], native.argtypes)
                self.assertIs(ct.c_int32, native.restype)
                load.assert_called_once_with("kernel32.dll", winmode=0x800)

    def test_no_battery_is_not_dc_even_with_ac_offline(self):
        for ac, expected in ((1, "ac"), (0, None), (255, None)):
            with self.subTest(ac=ac):
                native, library = self.fake_window_status(ac, 128)
                with library:
                    self.assertEqual({"source": expected, "battery_present": False}, system_power.read())
                native.assert_called_once()

    def test_unknown_and_reserved_flags_do_not_imply_no_battery(self):
        for ac, flags, source, battery in ((1, 255, "ac", None), (0, 255, None, None),
                                            (255, 0, None, True), (9, 0, None, True),
                                            (0, 16, None, None)):
            with self.subTest(ac=ac, flags=flags):
                _, library = self.fake_window_status(ac, flags)
                with library:
                    self.assertEqual({"source": source, "battery_present": battery}, system_power.read())

    def test_false_result_does_not_expose_partial_buffer(self):
        native, library = self.fake_window_status(1, 0, result=0)
        with library:
            self.assertEqual({"source": None, "battery_present": None}, system_power.read())
        native.assert_called_once()

    def test_load_failure_and_missing_entry_point_are_unavailable(self):
        with patch.object(ct, "WinDLL", create=True, side_effect=OSError), self.subTest("load error"):
            self.assertEqual({"source": None, "battery_present": None}, system_power.read())
        with patch.object(ct, "WinDLL", create=True, return_value=object()), self.subTest("missing export"):
            self.assertEqual({"source": None, "battery_present": None}, system_power.read())

    def test_success_without_a_filled_buffer_does_not_fake_dc(self):
        native = Mock(return_value=1)
        with patch.object(ct, "WinDLL", create=True, return_value=SimpleNamespace(GetSystemPowerStatus=native)):
            self.assertEqual({"source": None, "battery_present": None}, system_power.read())
        native.assert_called_once()

    def test_new_read_does_not_reuse_stale_status(self):
        native, library = self.fake_window_status(1, 0)
        with library:
            self.assertEqual("ac", system_power.read()["source"])
            native.side_effect = OSError
            self.assertIsNone(system_power.read()["source"])
        self.assertEqual(2, native.call_count)
