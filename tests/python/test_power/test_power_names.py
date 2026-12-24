"""Bounded UTF-16 reads for names used by power-plan concurrency guards."""

import ctypes
import unittest
import uuid
from unittest.mock import patch

import support
from core.power import power_plans


class NativePlanNameTests(unittest.TestCase):
    def read_with(self, callback):
        with patch.object(power_plans, "_friendly_name_reader", return_value=callback):
            return power_plans._read_plan_name(support.PLAN_A)

    @staticmethod
    def size(pointer):
        return ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32)).contents

    def test_utf16_read_is_independent_of_console_codepage(self):
        expected = "中文 空格 (副本) 🔋"
        encoded = (expected + "\0").encode("utf-16-le")
        calls = []

        def read(root, scheme, subgroup, setting, buffer, size):
            self.assertIsNone(root)
            self.assertIsNone(subgroup)
            self.assertIsNone(setting)
            self.assertEqual(uuid.UUID(support.PLAN_A).bytes_le,
                             ctypes.string_at(scheme, 16))
            calls.append(buffer is None)
            if buffer is not None:
                self.assertGreaterEqual(self.size(size).value, len(encoded))
                ctypes.memmove(buffer, encoded, len(encoded))
            self.size(size).value = len(encoded)
            return 0

        self.assertEqual(16, ctypes.sizeof(power_plans._Guid))
        self.assertEqual(expected, self.read_with(read))
        self.assertEqual([True, False], calls)

    def test_growth_between_size_query_and_read_is_retried(self):
        encoded = "更长的名称\0".encode("utf-16-le")
        count = 0

        def read(root, scheme, subgroup, setting, buffer, size):
            nonlocal count
            count += 1
            if buffer is None:
                self.size(size).value = 4
                return 0
            if self.size(size).value < len(encoded):
                self.size(size).value = len(encoded)
                return 234
            ctypes.memmove(buffer, encoded, len(encoded))
            self.size(size).value = len(encoded)
            return 0

        self.assertEqual("更长的名称", self.read_with(read))
        self.assertEqual(3, count)

    def test_trailing_null_padding_preserves_spaces_and_unicode(self):
        for expected, padding in (("  中文 🔋  ", 1), ("  中文 🔋  ", 4), ("高性能", 126)):
            with self.subTest(padding=padding):
                raw = (expected + "\0" * padding).encode("utf-16-le")

                def read(root, scheme, subgroup, setting, buffer, size):
                    if buffer is not None:
                        ctypes.memmove(buffer, raw, len(raw))
                    self.size(size).value = len(raw)
                    return 0

                self.assertEqual(expected, self.read_with(read))

    def test_failed_or_malformed_native_result_is_rejected(self):
        def denied(*arguments):
            return 5
        with self.assertRaises(OSError):
            self.read_with(denied)

        for invalid in (0, 1, 3, 65538):
            with self.subTest(size=invalid):
                def oversized(root, scheme, subgroup, setting, buffer, size):
                    self.assertIsNone(buffer)
                    self.size(size).value = invalid
                    return 0
                with self.assertRaises(ValueError):
                    self.read_with(oversized)

        for raw in ("no terminator".encode("utf-16-le"), b"\x00\xd8\x00\x00",
                    "前\0后\0\0".encode("utf-16-le")):
            with self.subTest(raw=raw):
                def malformed(root, scheme, subgroup, setting, buffer, size):
                    if buffer is not None:
                        ctypes.memmove(buffer, raw, len(raw))
                    self.size(size).value = len(raw)
                    return 0
                with self.assertRaises(ValueError):
                    self.read_with(malformed)

    def test_continuous_growth_is_bounded(self):
        count = 0

        def grows(root, scheme, subgroup, setting, buffer, size):
            nonlocal count
            count += 1
            self.size(size).value += 2
            return 0 if buffer is None else 234

        with self.assertRaisesRegex(RuntimeError, "持续变化"):
            self.read_with(grows)
        self.assertEqual(4, count)


if __name__ == "__main__":
    unittest.main()
