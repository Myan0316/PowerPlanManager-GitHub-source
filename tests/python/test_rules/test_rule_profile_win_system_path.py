"""Detached path evidence; optional real synthetic host, never the user's device."""

import ctypes as C
from contextlib import redirect_stdout
from dataclasses import replace
import io
import os
import re
import subprocess
import sys
import sysconfig
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pathlib import Path

# Direct acceptance invocations use the same shared Python test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import support  # noqa: F401  test path bootstrap
from core.common.paths import data_directory
from desktop.rules import rule_profile_win_system_path as path
from desktop.rules.rule_profile_binding import DirectoryIdentity
from desktop.rules.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus, inspect_pinned_local_directory
from desktop.rules.rule_profile_win_localappdata import (LocalAppDataRead, LocalAppDataStatus, locate_local_app_data,
                                                  _supported_spelling)
from test_rules import test_rule_profile_relative_child_windows as hosted


_GUID = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
_DEVICE = "\\Device\\HarddiskVolume3"
_MAPPED = _DEVICE + "\\Windows\\System32\\kernel32.dll"
_COMPONENTS = ("Users", "账户", "AppData", "Local", "PowerPlanManager")
_KNOWN = "C:\\" + "\\".join(_COMPONENTS[:-1])
_WORKER = "--ppm-hosted-system-profile-directory-worker"
_PASS = frozenset((path.SystemPathStatus.OBSERVED_DIRECTORY, path.SystemPathStatus.PARENT_ONLY))


_ROOT_NAME = re.compile(path._DEVICE + r"\\", re.I | re.ASCII)
_MAX_CAPACITY = path._MAX_CAPACITY
_PENDING = 0x103
_PENDING_STORAGE = []
_U32, _STATUS, _HANDLE, _UTF16 = C.c_uint32, C.c_int32, C.c_void_p, C.c_uint16


class _UnicodeString(C.Structure):
    _fields_ = [("length", C.c_uint16), ("maximum", C.c_uint16), ("buffer", C.POINTER(_UTF16))]


class _ObjectAttributes(C.Structure):
    _fields_ = [("size", _U32), ("parent", _HANDLE), ("name", C.POINTER(_UnicodeString)), ("flags", _U32),
                ("security_descriptor", C.c_void_p), ("security_qos", C.c_void_p)]


class _IoStatus(C.Union):
    _fields_ = [("status", _STATUS), ("reserved", C.c_void_p)]


class _IoBlock(C.Structure):
    _fields_ = [("result", _IoStatus), ("information", C.c_size_t)]


class _DeviceInfo(C.Structure):
    _fields_ = [("type", _U32), ("flags", _U32)]


def _completed(raw, pending_exit, *storage):
    if type(raw) is not int or not -(2 ** 31) <= raw < 2 ** 31:
        raise path._Rejected(path.SystemPathStatus.UNAVAILABLE)
    status = raw & 0xffffffff
    if status == _PENDING:
        _PENDING_STORAGE.extend(storage)
        pending_exit()  # Native caller is a dedicated short-lived process.
        raise path._Rejected(path.SystemPathStatus.UNAVAILABLE)
    return status


def _io_block():
    return _IoBlock(_IoStatus(-1), C.c_size_t(-1).value)


def _nt_open(create_file, pending_exit, parent, name):
    if (type(name) is not str or (parent is None and not _ROOT_NAME.fullmatch(name))
            or (parent is not None and (not path._handle_valid(parent) or "\\" in name
                                        or not _supported_spelling("C:\\" + name)))):
        raise path._Rejected(path.SystemPathStatus.UNSUPPORTED)
    encoded = name.encode("utf-16-le", "strict")
    buffer = (_UTF16 * (len(encoded) // 2 + 1))()
    C.memmove(buffer, encoded, len(encoded))
    view = _UnicodeString(len(encoded), C.sizeof(buffer), buffer)
    attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(view), 0x40, None, None)
    out, io = _HANDLE(), _io_block()
    raw = create_file(C.byref(out), 0x00100080, C.byref(attrs), C.byref(io), None, 0, 3, 1, 0x00200020, None, 0)
    status = _completed(raw, pending_exit, out, io, attrs, view, buffer)
    # On failure the direct call's status is used, never an uninitialised IOSB.
    return status, out.value, (status == 0 and io.result.status == 0 and io.information == 1)


def _device_ok(query, pending_exit, handle):
    info, io = _DeviceInfo(), _io_block()
    raw = query(handle, C.byref(io), C.byref(info), C.sizeof(info), 4)  # FileFsDeviceInformation
    status = _completed(raw, pending_exit, io, info)
    if status or io.result.status or io.information != 8:
        return False
    # A disk with only known benign characteristics. NTFS is verified via a
    # separate same-handle query. Do not synthesize a GetDriveTypeW value.
    benign = 0x2 | 0x20 | 0x100 | 0x20000
    return info.type == 7 and not info.flags & ~benign


def _native_ports_from_libraries(k, n, pending_exit):
    if _PENDING_STORAGE:
        raise path._Rejected(path.SystemPathStatus.UNAVAILABLE)
    text, wide = C.c_wchar_p, C.POINTER(C.c_wchar)
    dword_p = C.POINTER(_U32)

    def bind(dll, name, result, *arguments):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, arguments
        return fn

    current = bind(k, "GetCurrentProcess", _HANDLE)
    mapped = bind(k, "K32GetMappedFileNameW", _U32, _HANDLE, C.c_void_p, wide, _U32)
    dos = bind(k, "QueryDosDeviceW", _U32, text, wide, _U32)
    final = bind(k, "GetFinalPathNameByHandleW", _U32, _HANDLE, wide, _U32, _U32)
    volume = bind(k, "GetVolumeInformationByHandleW", _STATUS, _HANDLE, wide, _U32,
                  dword_p, dword_p, dword_p, wide, _U32)
    close = bind(k, "CloseHandle", _STATUS, _HANDLE)
    query = bind(n, "NtQueryVolumeInformationFile", _STATUS, _HANDLE, C.POINTER(_IoBlock),
                 C.c_void_p, _U32, _STATUS)
    create = bind(n, "NtCreateFile", _STATUS, C.POINTER(_HANDLE), _U32, C.POINTER(_ObjectAttributes),
                  C.POINTER(_IoBlock), C.c_void_p, _U32, _U32, _U32, _U32, C.c_void_p, _U32)

    def bounded_text(call):
        out = C.create_unicode_buffer(_MAX_CAPACITY)
        C.memset(out, 0xFF, C.sizeof(out))
        count = call(out)
        if not 0 < count < len(out) or out[count] != "\0":
            return None
        value = out[:count]
        return value if "\0" not in value and "\uffff" not in value else None

    def dos_target(letter):
        out = C.create_unicode_buffer(512)
        size = dos(letter, out, len(out))
        target, terminator, _ = out[:size].partition("\0") if 0 < size <= len(out) else ("", "", "")
        return target if target and terminator else None

    def fixed_ntfs(handle):
        out = C.create_unicode_buffer(32)
        return (_device_ok(query, pending_exit, handle)
                and volume(handle, None, 0, None, None, None, out, len(out)) != 0 and out.value == "NTFS")

    # k is a retained System32 loader handle, not an arbitrary address, and
    # current() is borrowed. This query never reopens the mapped DLL by name.
    return path._Ports(locate_local_app_data, lambda: str(data_directory()),
                  lambda: bounded_text(lambda out: mapped(current(), k._handle, out, len(out))), dos_target,
                  lambda parent, name: _nt_open(create, pending_exit, parent, name),
                  lambda handle: bounded_text(lambda out: final(handle, out, len(out), 2)),  # VOLUME_NAME_NT
                  fixed_ntfs, inspect_pinned_local_directory, close)


def _hosted_enabled():
    env = dict(os.environ, PPM_CI_RULE_PROFILE_CHILD_READ=os.environ.get("PPM_CI_RULE_SYSTEM_PATH_READ", ""))
    return hosted._opted_in(env, sys.platform, C.sizeof(C.c_void_p), sysconfig.get_platform())


def _worker_command():
    return [sys.executable, "-E", "-S", "-B", "-X", "utf8", os.path.abspath(__file__), _WORKER]


@unittest.skipUnless(_hosted_enabled(), "requires separately opted-in hosted Windows x64 profile path sample")
class WindowsSystemProfilePathTests(unittest.TestCase):
    def test_reads_only_the_real_synthetic_hosts_app_directory(self):
        result = subprocess.run(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=20, close_fds=True, check=False)
        evidence_lines = {f"PPM_NATIVE_RULE_SYSTEM_PATH_PASS scope=synthetic_host status={item.value} writes=none\n"
                          for item in _PASS}
        self.assertEqual(result.returncode, 0, "dedicated native path worker failed")
        self.assertFalse(result.stderr, "dedicated native path worker wrote to stderr")
        self.assertTrue(result.stdout in evidence_lines, "no exact dedicated worker evidence")
        sys.stdout.write(result.stdout)


def _native_worker():
    if __name__ != "__main__" or sys.argv[1:] != [_WORKER] or not _hosted_enabled():
        return 2
    # All real DLL loading and the process-exit callback are behind this
    # standalone worker gate, never the portable module or unittest process.
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    ntdll = C.WinDLL("ntdll.dll", winmode=0x800)
    result = path.classify_supplied_system_path(_native_ports_from_libraries(kernel, ntdll, lambda: os._exit(87)))
    status = result.classification
    if status not in _PASS:
        print(status.value, file=sys.stderr)
        return 1
    print(f"PPM_NATIVE_RULE_SYSTEM_PATH_PASS scope=synthetic_host status={status.value} writes=none", flush=True)
    return 0


class _Fixture:
    def __init__(self):
        self.live = set()
        self.opened = []
        self.closed = []
        self.names = {part: index for index, part in enumerate(_COMPONENTS, 1)}
        self.identities = {20 + index: DirectoryIdentity(_GUID + "\\".join(_COMPONENTS[:index]), 52,
                                                         (index + 1).to_bytes(16, "little"), 0x10)
                           for index in range(len(_COMPONENTS) + 1)}
        self.ports = path._Ports(Mock(return_value=LocalAppDataRead(LocalAppDataStatus.CANDIDATE, _KNOWN)),
                                 Mock(return_value=_KNOWN + "\\PowerPlanManager"), Mock(return_value=_MAPPED),
                                 Mock(return_value=_DEVICE), Mock(side_effect=self.open),
                                 Mock(return_value=_DEVICE + "\\"), Mock(return_value=True),
                                 Mock(side_effect=self.directory), Mock(side_effect=self.close))

    def open(self, parent, name):
        index = 0 if parent is None else self.names[name]
        if (parent is not None and (parent not in self.live or parent != 20 + index - 1)) or (parent is None and name != _DEVICE.lower() + "\\"):
            raise AssertionError("not opened through its held direct parent")
        self.opened.append((parent, name))
        if 20 + index not in self.identities:
            return path._NAME_NOT_FOUND, None, False
        handle = 20 + index
        self.live.add(handle)
        return 0, handle, True

    def close(self, handle):
        self.live.remove(handle)
        self.closed.append(handle)
        return 1

    def directory(self, handle):
        if handle not in self.live:
            raise AssertionError("examined a closed handle")
        return DirectoryRead(DirectoryReadStatus.OBSERVED, self.identities[handle])

    def check(self):
        return path.classify_supplied_system_path(self.ports).classification


class SystemProfilePathTests(unittest.TestCase):
    def test_full_chain_has_one_native_root_relative_components_and_reverse_closure(self):
        fixture = _Fixture()
        self.assertEqual(fixture.check(), path.SystemPathStatus.OBSERVED_DIRECTORY)
        self.assertEqual(fixture.opened, [(None, _DEVICE.lower() + "\\")] + list(zip(range(20, 25), _COMPONENTS)))
        self.assertEqual(fixture.closed, [25, 24, 23, 22, 21, 20])
        self.assertEqual(fixture.live, set())
        self.assertEqual(fixture.ports.dos_target.call_args_list[0].args, ("C:",))
        self.assertEqual(fixture.ports.directory.call_count, 12)
        self.assertEqual(fixture.ports.fixed_ntfs.call_count, 2)

    def test_final_absence_is_bracketed_but_missing_ancestor_is_unavailable(self):
        fixture = _Fixture()
        del fixture.identities[25]
        self.assertEqual(fixture.check(), path.SystemPathStatus.PARENT_ONLY)
        self.assertEqual(fixture.opened[-2:], [(24, "PowerPlanManager")] * 2)
        self.assertEqual(fixture.closed, [24, 23, 22, 21, 20])
        fixture = _Fixture()
        del fixture.identities[24]
        self.assertEqual(fixture.check(), path.SystemPathStatus.UNAVAILABLE)
        self.assertNotIn((24, "PowerPlanManager"), fixture.opened)

    def test_final_sibling_appearance_closes_only_its_object_and_confirms_nothing(self):
        fixture = _Fixture()
        app = fixture.identities.pop(25)

        def open_existing(parent, name):
            value = fixture.open(parent, name)
            if name == "PowerPlanManager":
                fixture.identities[25] = app
            return value

        fixture.ports.open_existing.side_effect = open_existing
        self.assertEqual(fixture.check(), path.SystemPathStatus.CHANGED)
        self.assertEqual(fixture.closed, [25, 24, 23, 22, 21, 20])
        self.assertNotIn(25, [call.args[0] for call in fixture.ports.directory.call_args_list])

    def test_alias_redirect_shell_disagreement_and_non_system_mapping_do_not_open(self):
        for field, wrong in (("configured", "Z:\\Redirected\\PowerPlanManager"),
                             ("dos_target", "\\Device\\Mup\\outside\\share"),
                             ("dos_target", _DEVICE + "\\redirect"),
                             ("dos_target", "\\Device\\HarddiskVolume5"),
                             ("mapped_system_dll", "\\??\\C:\\Windows\\System32\\kernel32.dll"),
                             ("mapped_system_dll", _DEVICE + "\\Temp\\kernel32.dll"),
                             ("known", LocalAppDataRead(LocalAppDataStatus.CANDIDATE, "C:\\Users\\..\\Local"))):
            with self.subTest(field=field):
                fixture = _Fixture()
                getattr(fixture.ports, field).return_value = wrong
                self.assertNotIn(fixture.check(), _PASS)
                fixture.ports.open_existing.assert_not_called()

    def test_wrong_root_unsupported_storage_and_visible_change_fail_before_confirmation(self):
        for field, wrong in (("root_nt_name", "\\Device\\HarddiskVolume8\\"), ("fixed_ntfs", False)):
            fixture = _Fixture()
            getattr(fixture.ports, field).return_value = wrong
            self.assertEqual(fixture.check(), path.SystemPathStatus.UNSUPPORTED)
            self.assertEqual(fixture.closed, [20])
        fixture = _Fixture()
        fixture.ports.dos_target.side_effect = [_DEVICE, "\\Device\\HarddiskVolume6"]
        self.assertNotIn(fixture.check(), _PASS)
        self.assertEqual(fixture.closed, [25, 24, 23, 22, 21, 20])

    def test_each_directory_reparse_case_alias_and_cross_volume_rejected(self):
        for index in (20, 22, 25):
            fixture = _Fixture()
            fixture.identities[index] = replace(fixture.identities[index], attributes=0x410)
            self.assertNotIn(fixture.check(), _PASS)
            self.assertEqual(fixture.closed, list(range(index, 19, -1)))
        for changes in ({"path": _GUID + "users"}, {"file_id": (1).to_bytes(16, "little")}, {"volume_serial": 53}):
            fixture = _Fixture()
            fixture.identities[21] = replace(fixture.identities[21], **changes)
            self.assertEqual(fixture.check(), path.SystemPathStatus.CHANGED)
            self.assertEqual(fixture.closed, [21, 20])

    def test_non_owned_output_not_closed_and_cleanup_failure_fails_whole_sample(self):
        fixture = _Fixture()
        fixture.ports.open_existing.side_effect = [(0xC0000022, 99, False)]
        self.assertEqual(fixture.check(), path.SystemPathStatus.UNAVAILABLE)
        self.assertEqual(fixture.closed, [])
        fixture = _Fixture()

        def failed_close(handle):
            return fixture.close(handle) and handle != 25

        fixture.ports.close.side_effect = failed_close
        self.assertEqual(fixture.check(), path.SystemPathStatus.UNAVAILABLE)
        self.assertEqual(fixture.closed, [25, 24, 23, 22, 21, 20])

    def test_filefsdeviceinfo_native_layout_flags_and_completion(self):
        trace = []

        def query(handle, iosb, buffer, size, class_id):
            trace.append((handle, size, class_id))
            info = C.cast(buffer, C.POINTER(_DeviceInfo)).contents
            out = C.cast(iosb, C.POINTER(_IoBlock)).contents
            info.type, info.flags = kind, flags
            out.result.status, out.information = completion, returned
            return status

        for case in ((7, 0x120, 0, 8, 0), (7, 0x10, 0, 8, 0), (7, 1, 0, 8, 0), (7, 0x40, 0, 8, 0),
                     (7, 0x80000000, 0, 8, 0), (2, 0, 0, 8, 0), (7, 0, 0, 7, 0), (7, 0, 0, 9, 0),
                     (7, 0, -1, 8, 0), (7, 0, 0, 8, -1)):
            kind, flags, completion, returned, status = case
            self.assertEqual(_device_ok(query, Mock(), 20), case == (7, 0x120, 0, 8, 0))
        self.assertEqual(trace, [(20, 8, 4)] * 10)

    def test_nt_open_forms_and_unicode_abi(self):
        def create(output, access, attr_pointer, io_pointer, *rest):
            attrs = C.cast(attr_pointer, C.POINTER(_ObjectAttributes)).contents
            name = attrs.name.contents
            self.assertEqual((access, rest), (0x00100080, (None, 0, 3, 1, 0x00200020, None, 0)))
            self.assertEqual((attrs.parent, attrs.flags, attrs.security_descriptor, attrs.security_qos), (20, 0x40, None, None))
            self.assertEqual(C.string_at(name.buffer, name.length).decode("utf-16-le"), "账户")
            self.assertEqual((name.length, name.maximum), (4, 6))
            io = C.cast(io_pointer, C.POINTER(_IoBlock)).contents
            io.result.status, io.information = 0, 1
            C.cast(output, C.POINTER(C.c_void_p)).contents.value = 21
            return 0

        self.assertEqual(_nt_open(create, Mock(), 20, "账户"), (0, 21, True))
        for parent, name in ((None, "C:\\"), (None, "\\??\\C:\\"), (None, "\\Device\\Mup\\remote\\"),
                             (None, _DEVICE + "\\nested"), (20, "file:stream"), (20, "a\\b"), (20, "..")):
            call = Mock()
            with self.assertRaises(path._Rejected):
                _nt_open(call, Mock(), parent, name)
            call.assert_not_called()

    def test_native_ports_mapped_address_is_the_retained_system32_local_own_module(self):
        def mapped(process, address, output, size):
            self.assertEqual((process, address, size), (123, 456, 4096))
            output[:len(_MAPPED) + 1] = _MAPPED + "\0"
            return len(_MAPPED)

        kernel = SimpleNamespace(_handle=456, GetCurrentProcess=Mock(return_value=123),
                                 K32GetMappedFileNameW=Mock(side_effect=mapped), QueryDosDeviceW=Mock(),
                                 GetFinalPathNameByHandleW=Mock(), GetVolumeInformationByHandleW=Mock(), CloseHandle=Mock())
        nt = SimpleNamespace(NtQueryVolumeInformationFile=Mock(), NtCreateFile=Mock())
        self.assertEqual(_native_ports_from_libraries(kernel, nt, Mock()).mapped_system_dll(), _MAPPED)
        for fn in (kernel.QueryDosDeviceW, kernel.GetFinalPathNameByHandleW, kernel.CloseHandle, nt.NtCreateFile):
            fn.assert_not_called()

    def test_no_default_native_calls_and_no_implicit_hosted_execution(self):
        fixture, abort = _Fixture(), Mock()
        with patch.object(C, "WinDLL", create=True, side_effect=AssertionError("unisolated native load")) as load, patch(
                __name__ + "._hosted_enabled", return_value=True), patch.object(sys, "argv", [__file__, _WORKER]):
            self.assertEqual(path.classify_supplied_system_path(None).classification, path.SystemPathStatus.UNAVAILABLE)
            sample = path.classify_supplied_system_path(fixture.ports)
            self.assertEqual(sample.classification, path.SystemPathStatus.OBSERVED_DIRECTORY)
            self.assertEqual(sample.source, "supplied_port_observations")
            for forbidden in ({"pending_exit": abort}, {"ports_factory": Mock()}, {"api_factory": Mock()}):
                with self.assertRaises(TypeError):
                    path.classify_supplied_system_path(fixture.ports, **forbidden)
            self.assertEqual(_native_worker(), 2)
        load.assert_not_called()
        abort.assert_not_called()
        self.assertFalse(hasattr(path, "observe_system_local_app_directory"))

    def test_pending_retains_io_storage_until_isolated_worker_exits(self):
        abort = Mock()
        with patch(__name__ + "._PENDING_STORAGE", []) as retained:
            with self.assertRaises(path._Rejected):
                _device_ok(Mock(return_value=0x103), abort, 20)
            abort.assert_called_once_with()
            self.assertEqual(len(retained), 2)
            with self.assertRaises(path._Rejected):
                _native_ports_from_libraries(None, None, abort)

    def test_real_worker_process_never_loads_native_without_hosted_opt_in(self):
        env = dict(os.environ, PPM_CI_RULE_SYSTEM_PATH_READ="0")
        result = subprocess.run(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=20, close_fds=True, env=env, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "", ""))

    def test_direct_native_test_method_only_runs_bounded_worker_and_forwards_exact_zero_exit(self):
        test = WindowsSystemProfilePathTests("test_reads_only_the_real_synthetic_hosts_app_directory")
        genuine = "PPM_NATIVE_RULE_SYSTEM_PATH_PASS scope=synthetic_host status=parent_only writes=none\n"
        for code, stdout, stderr, forwarded in ((0, genuine, "", genuine), (87, genuine, "", ""),
                                                (1, genuine, "", ""), (0, genuine * 2, "", ""),
                                                (0, genuine, "unexpected", ""), (0, "", "", "")):
            output = io.StringIO()
            response = subprocess.CompletedProcess([], code, stdout, stderr)
            with patch.object(subprocess, "run", return_value=response) as launch, patch.object(
                    C, "WinDLL", create=True, side_effect=AssertionError("native call in test parent")) as native, redirect_stdout(output):
                if forwarded:
                    test.test_reads_only_the_real_synthetic_hosts_app_directory()
                else:
                    with self.assertRaises(AssertionError):
                        test.test_reads_only_the_real_synthetic_hosts_app_directory()
            launch.assert_called_once_with(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                           encoding="utf-8", timeout=20, close_fds=True, check=False)
            native.assert_not_called()
            self.assertEqual(output.getvalue(), forwarded)


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER]:
        raise SystemExit(_native_worker())
    unittest.main()
