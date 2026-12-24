import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401  test path bootstrap

from desktop.rules import rule_profile_win_localappdata as reader


class ShellMock:
    """Fixed-width Windows PWSTR mock, including on hosts with 4-byte wchar_t."""

    def __init__(self, *, path=None, units=None, hresult=0, misaligned=False):
        self.hresult = hresult
        self.buffer = None
        self.address = None
        self.calls = []
        if path is not None:
            data = path.encode("utf-16-le") + b"\0\0"
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
        if units is not None:
            self.buffer = (ctypes.c_uint16 * len(units))(*units)
            self.address = ctypes.addressof(self.buffer) + int(misaligned)

    def find(self, folder, flags, token, out):
        self.calls.append(("find", ctypes.string_at(folder, 16), flags, token))
        output = ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))
        if output.contents.value is not None:
            raise AssertionError("ppszPath was not NULL-initialized")
        output.contents.value = self.address
        return self.hresult

    def free(self, data):
        self.calls.append(("free", data.value))

    def locate(self):
        return reader.locate_local_app_data(api_factory=lambda: reader._Apis(self.find, self.free))


class LocalAppDataTests(unittest.TestCase):
    def test_current_user_alias_exact_flags_guid_and_cleanup(self):
        path = "d:\\Profiles\\测试🏠\\Data Here"
        native = ShellMock(path=path)
        result = native.locate()
        self.assertEqual(result.status, reader.LocalAppDataStatus.CANDIDATE)
        # Shell may return a redirected drive-letter spelling. The locator
        # keeps the spelling as supplied, without assuming the drive is local.
        self.assertEqual(result._candidate, path)
        self.assertNotIn(path, repr(result))
        self.assertNotIn("Profiles", repr(result))
        self.assertEqual(native.calls, [("find", bytes.fromhex("8527b3f1ba6fcf4f9d557b8e7f157091"),
                                        0x4000, None), ("free", native.address)])

    def test_no_candidate_on_failed_hresult_and_free_without_reading(self):
        for has_output in (False, True):
            with self.subTest(has_output=has_output), patch.object(
                    reader, "_copy_native_path", side_effect=AssertionError("read after failed HRESULT")):
                native = ShellMock(path="C:\\local" if has_output else None, hresult=-2147467259)
                result = native.locate()
                self.assertEqual(result.status, reader.LocalAppDataStatus.UNAVAILABLE)
                self.assertIsNone(result._candidate)
                self.assertEqual(native.calls[1:], [("free", native.address)] if has_output else [])

    def test_invalid_native_result_still_frees_any_output(self):
        scenarios = [ShellMock(), ShellMock(path=""), ShellMock(units=[0xD800, 0]),
                     ShellMock(path="C:\\dir", misaligned=True),
                     ShellMock(path="C:\\dir", hresult=1), ShellMock(path="C:\\dir", hresult=True)]
        for index, native in enumerate(scenarios):
            with self.subTest(index=index):
                result = native.locate()
                self.assertEqual(result.status, reader.LocalAppDataStatus.INVALID_NATIVE_EVIDENCE)
                self.assertIsNone(result._candidate)
                self.assertEqual(native.calls[1:], [("free", native.address)] if native.address else [])

    def test_valid_terminator_is_not_read_past_and_bound_is_enforced(self):
        short = ShellMock(units=[*map(ord, "C:\\root"), 0, 0xD800])
        self.assertEqual(short.locate()._candidate, "C:\\root")
        with patch.object(reader, "_MAX_UTF16_WITH_NUL", 9):
            last = ShellMock(path="C:\\root1")
            over = ShellMock(path="C:\\root12")
            self.assertEqual(last.locate().status, reader.LocalAppDataStatus.CANDIDATE)
            self.assertEqual(over.locate().status, reader.LocalAppDataStatus.INVALID_NATIVE_EVIDENCE)
            self.assertEqual(over.calls[-1], ("free", over.address))

    def test_unsupported_path_forms_are_never_normalized(self):
        for path in ("\\\\server\\share\\Private", "\\\\?\\UNC\\server\\share\\Private",
                     "\\\\?\\C:\\Private", "\\\\.\\C:\\Private", "C:Private", "\\Private", "C:\\",
                     "C:\\dir\\", "C:\\dir\\.\\Private", "C:\\dir\\..\\Private", "C:\\dir\\\\Private",
                     "C:/Private", "C:\\dir/Private", "C:\\dir:Private", "C:\\dir.", "C:\\dir ",
                     "C:\\dir\nPrivate", "C:\\%LOCALAPPDATA%\\NUL .data", "C:\\COM¹.txt", "C:\\conout$",
                     "C:\\" + "中" * 256, "C:\\" + ("🏠" * 128), "C:\\" + "\\".join(["d"] * 128)):
            with self.subTest(path=path):
                native = ShellMock(path=path)
                result = native.locate()
                self.assertEqual(result.status, reader.LocalAppDataStatus.UNSUPPORTED_PATH)
                self.assertIsNone(result._candidate)
                self.assertEqual(native.calls[-1], ("free", native.address))

    def test_unavailable_library_and_free_failure_withhold_candidate(self):
        load = Mock(side_effect=OSError("private load details"))
        self.assertEqual(reader.locate_local_app_data(api_factory=load),
                         reader.LocalAppDataRead(reader.LocalAppDataStatus.UNAVAILABLE))
        native = ShellMock(path="C:\\Private")
        with patch.object(native, "free", side_effect=OSError("private free details")) as free:
            self.assertEqual(native.locate(), reader.LocalAppDataRead(reader.LocalAppDataStatus.UNAVAILABLE))
            free.assert_called_once()

    def test_lazy_binding_uses_system32_and_win32_widths(self):
        shell, ole = SimpleNamespace(SHGetKnownFolderPath=Mock()), SimpleNamespace(CoTaskMemFree=Mock())
        with patch.object(ctypes, "WinDLL", create=True, side_effect=[shell, ole]) as load:
            apis = reader._windows_apis()
        self.assertEqual([(call.args, call.kwargs) for call in load.call_args_list],
                         [(('shell32.dll',), {'winmode': 0x800}), (('ole32.dll',), {'winmode': 0x800})])
        self.assertEqual(ctypes.sizeof(apis.find.restype), 4)
        self.assertEqual(ctypes.sizeof(apis.find.argtypes[0]._type_), 16)
        self.assertEqual(ctypes.sizeof(apis.find.argtypes[1]), 4)
        self.assertIs(apis.find.argtypes[2], ctypes.c_void_p)
        self.assertIs(apis.find.argtypes[3]._type_, ctypes.c_void_p)
        self.assertIsNone(apis.free.restype)
        self.assertEqual(apis.free.argtypes, [ctypes.c_void_p])


if __name__ == "__main__":
    unittest.main()
