import ctypes
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401  test path bootstrap

from desktop.rules import rule_profile_win_directory as reader
from desktop.rules.rule_profile_binding import DirectoryIdentity


_ROOT = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
_NAME = _ROOT + "Users\\测试🏠\\Private Folder"
_HANDLE = 0x76543210
_SERIAL = 0xABCDEF0123456789
_FILE_ID = bytes(range(16))


class NativePort:
    def __init__(self, *, name=_NAME, before=(0x10, 0), after=(0x10, 0), file_id=_FILE_ID,
                 fail_at=None, path_bytes=None, count=None):
        self.attrs = iter((before, after))
        self.file_id = file_id
        self.fail_at = fail_at
        self.path_bytes = path_bytes if path_bytes is not None else name.encode("utf-16-le") + b"\0\0"
        self.count = count if count is not None else len(self.path_bytes) // 2 - 1
        self.calls = []

    def info(self, handle, class_id, target, size):
        self.calls.append(("info", handle, class_id, size))
        if self.fail_at == len(self.calls):
            return 0
        if class_id == 9:
            output = struct.pack("<II", *next(self.attrs))
        elif class_id == 18:
            output = struct.pack("<Q16s", _SERIAL, self.file_id)
        else:
            raise AssertionError("unexpected FILE_INFO_BY_HANDLE_CLASS")
        if len(output) != size:
            raise AssertionError("unexpected native record size")
        ctypes.memmove(target, output, len(output))
        return 1

    def final_path(self, handle, target, capacity, flags):
        self.calls.append(("path", handle, capacity, flags))
        if self.fail_at == len(self.calls):
            return 0
        if len(self.path_bytes) <= capacity * 2:
            ctypes.memmove(target, self.path_bytes, len(self.path_bytes))
        return self.count

    def inspect(self, handle=_HANDLE):
        return reader.inspect_pinned_local_directory(handle, api_factory=lambda: reader._Apis(self.info, self.final_path))


class DirectoryInspectTests(unittest.TestCase):
    def test_native_abi_same_borrowed_handle_and_private_result(self):
        handle = 0x1234567876543210 if ctypes.sizeof(ctypes.c_void_p) == 8 else _HANDLE
        native = NativePort()
        result = native.inspect(handle)
        self.assertEqual(result.status, reader.DirectoryReadStatus.OBSERVED)
        self.assertEqual(result._identity, DirectoryIdentity(_NAME, _SERIAL, _FILE_ID, 0x10))
        self.assertEqual(native.calls, [("info", handle, 9, 8), ("info", handle, 18, 24),
                                        ("path", handle, 32768, 1), ("info", handle, 9, 8)])
        for private in ("Users", "Private Folder", "67456789", str(_SERIAL), str(handle)):
            self.assertNotIn(private, repr(result))
            self.assertNotIn(private, repr(result._identity))

    def test_volume_root_keeps_exact_guid_syntax(self):
        self.assertEqual(NativePort(name=_ROOT).inspect()._identity.path, _ROOT)

    def test_reparse_and_non_directory_stop_before_name_query(self):
        for attrs, tag in [(0x410, 0xA0000003), (0x410, 0), (0x400, 0xA000000C), (0x20, 0)]:
            with self.subTest(attrs=attrs, tag=tag):
                native = NativePort(before=(attrs, tag))
                self.assertEqual(native.inspect(), reader.DirectoryRead(reader.DirectoryReadStatus.UNSUPPORTED_OBJECT))
                self.assertEqual(native.calls, [("info", _HANDLE, 9, 8)])

    def test_malformed_attributes_or_all_zero_id(self):
        for native, call_count in [(NativePort(before=(0x10, 1)), 1),
                                   (NativePort(file_id=bytes(16)), 2)]:
            self.assertEqual(native.inspect(), reader.DirectoryRead(reader.DirectoryReadStatus.INVALID_NATIVE_EVIDENCE))
            self.assertEqual(len(native.calls), call_count)

    def test_absent_symbol_and_each_failed_native_query_withholds_result(self):
        for step in range(1, 5):
            with self.subTest(step=step):
                native = NativePort(fail_at=step)
                self.assertEqual(native.inspect(), reader.DirectoryRead(reader.DirectoryReadStatus.UNAVAILABLE))
                self.assertEqual(len(native.calls), step)
        load = Mock(side_effect=OSError("private native data"))
        self.assertEqual(reader.inspect_pinned_local_directory(_HANDLE, api_factory=load),
                         reader.DirectoryRead(reader.DirectoryReadStatus.UNAVAILABLE))

    def test_reparse_appearing_or_other_visible_change_is_unstable(self):
        for after in ((0x410, 0xA000000C), (0x11, 0), (0x20, 0), (0x10, 1)):
            with self.subTest(after=after):
                self.assertEqual(NativePort(after=after).inspect(),
                                 reader.DirectoryRead(reader.DirectoryReadStatus.UNSTABLE))

    def test_invalid_handle_numerics_do_not_load_abi(self):
        load = Mock(side_effect=AssertionError("API loaded for an invalid handle"))
        for handle in (None, -1, 0, True, "C:\\folder", ctypes.c_void_p(-1).value, 1 << 128):
            with self.subTest(handle=handle):
                self.assertEqual(reader.inspect_pinned_local_directory(handle, api_factory=load),
                                 reader.DirectoryRead(reader.DirectoryReadStatus.INVALID_NATIVE_EVIDENCE))
        load.assert_not_called()

    def test_path_counts_bounds_terminator_and_utf16_validated(self):
        encoded = _NAME.encode("utf-16-le")
        count = len(encoded) // 2
        for native in (NativePort(count=32768), NativePort(count=2 ** 32), NativePort(count=-1),
                       NativePort(count=True), NativePort(path_bytes=encoded, count=count),
                       NativePort(path_bytes=encoded + b"\0\0", count=count + 1),
                       NativePort(path_bytes=encoded + b"\x00\xd8\0\0", count=count + 1)):
            self.assertEqual(native.inspect(), reader.DirectoryRead(reader.DirectoryReadStatus.INVALID_NATIVE_EVIDENCE))
            self.assertEqual(len(native.calls), 3)
        for reported in (32769, 2 ** 32 - 1):
            native = NativePort(count=reported)
            self.assertEqual(native.inspect(), reader.DirectoryRead(reader.DirectoryReadStatus.UNSUPPORTED_OBJECT))
            self.assertEqual(len(native.calls), 3)  # No allocation or retry from the reported size.

    def test_non_guid_names_fail_closed_instead_of_falling_back(self):
        for name in ("\\\\server\\share\\Private", "\\Device\\HarddiskVolume9\\Private", "C:\\Private",
                     _ROOT.rstrip("\\"), _ROOT + "..\\Private", _ROOT + "Private:stream"):
            with self.subTest(name=name):
                native = NativePort(name=name)
                self.assertNotEqual(native.inspect().status, reader.DirectoryReadStatus.OBSERVED)
                self.assertEqual(len(native.calls), 3)

    def test_lazy_system32_binding_has_only_two_read_calls(self):
        kernel = SimpleNamespace(GetFileInformationByHandleEx=Mock(), GetFinalPathNameByHandleW=Mock())
        with patch.object(ctypes, "WinDLL", create=True, return_value=kernel) as load:
            apis = reader._windows_apis()
        load.assert_called_once_with("kernel32.dll", winmode=0x800)
        self.assertEqual(ctypes.sizeof(apis.info.restype), 4)
        self.assertEqual(apis.info.argtypes, [ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32])
        self.assertEqual(apis.final_path.argtypes, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint16),
                                                  ctypes.c_uint32, ctypes.c_uint32])
        self.assertEqual(ctypes.sizeof(apis.final_path.restype), 4)
        self.assertEqual(reader._FileIdInfo.file_id.offset, 8)
        self.assertEqual(reader._AttributeTagInfo.tag.offset, 4)


if __name__ == "__main__":
    unittest.main()
