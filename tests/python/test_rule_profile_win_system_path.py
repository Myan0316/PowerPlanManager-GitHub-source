"""Detached path evidence; optional real synthetic host, never the user's device."""

import ctypes as C
from dataclasses import replace
import os
import subprocess
import sys
import sysconfig
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401  test path bootstrap
from desktop import rule_profile_win_system_path as path
from desktop.rule_profile_binding import DirectoryIdentity
from desktop.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus
from desktop.rule_profile_win_localappdata import LocalAppDataRead, LocalAppDataStatus
import test_rule_profile_relative_child_windows as hosted


_GUID = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
_DEVICE = "\\Device\\HarddiskVolume3"
_MAPPED = _DEVICE + "\\Windows\\System32\\kernel32.dll"
_COMPONENTS = ("Users", "账户", "AppData", "Local", "PowerPlanManager")
_KNOWN = "C:\\" + "\\".join(_COMPONENTS[:-1])
_WORKER = "--ppm-hosted-system-profile-directory-worker"
_PASS = frozenset((path.SystemPathStatus.OBSERVED_DIRECTORY, path.SystemPathStatus.PARENT_ONLY))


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
    status = path.observe_system_local_app_directory(pending_exit=lambda: os._exit(87))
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
        return path.observe_system_local_app_directory(ports_factory=lambda: self.ports)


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
            info = C.cast(buffer, C.POINTER(path._DeviceInfo)).contents
            out = C.cast(iosb, C.POINTER(path._IoBlock)).contents
            info.type, info.flags = kind, flags
            out.result.status, out.information = completion, returned
            return status

        for case in ((7, 0x120, 0, 8, 0), (7, 0x10, 0, 8, 0), (7, 1, 0, 8, 0), (7, 0x40, 0, 8, 0),
                     (7, 0x80000000, 0, 8, 0), (2, 0, 0, 8, 0), (7, 0, 0, 7, 0), (7, 0, 0, 9, 0),
                     (7, 0, -1, 8, 0), (7, 0, 0, 8, -1)):
            kind, flags, completion, returned, status = case
            self.assertEqual(path._device_ok(query, Mock(), 20), case == (7, 0x120, 0, 8, 0))
        self.assertEqual(trace, [(20, 8, 4)] * 10)

    def test_nt_open_forms_and_unicode_abi(self):
        def create(output, access, attr_pointer, io_pointer, *rest):
            attrs = C.cast(attr_pointer, C.POINTER(path._ObjectAttributes)).contents
            name = attrs.name.contents
            self.assertEqual((access, rest), (0x00100080, (None, 0, 3, 1, 0x00200020, None, 0)))
            self.assertEqual((attrs.parent, attrs.flags, attrs.security_descriptor, attrs.security_qos), (20, 0x40, None, None))
            self.assertEqual(C.string_at(name.buffer, name.length).decode("utf-16-le"), "账户")
            self.assertEqual((name.length, name.maximum), (4, 6))
            io = C.cast(io_pointer, C.POINTER(path._IoBlock)).contents
            io.result.status, io.information = 0, 1
            C.cast(output, C.POINTER(C.c_void_p)).contents.value = 21
            return 0

        self.assertEqual(path._nt_open(create, Mock(), 20, "账户"), (0, 21, True))
        for parent, name in ((None, "C:\\"), (None, "\\??\\C:\\"), (None, "\\Device\\Mup\\remote\\"),
                             (None, _DEVICE + "\\nested"), (20, "file:stream"), (20, "a\\b"), (20, "..")):
            call = Mock()
            with self.assertRaises(path._Rejected):
                path._nt_open(call, Mock(), parent, name)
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
        with patch.object(C, "WinDLL", create=True, side_effect=[kernel, nt]) as load:
            self.assertEqual(path._windows_ports(Mock()).mapped_system_dll(), _MAPPED)
        self.assertEqual([(call.args, call.kwargs) for call in load.call_args_list],
                         [(('kernel32.dll',), {'winmode': 0x800}), (('ntdll.dll',), {'winmode': 0x800})])
        for fn in (kernel.QueryDosDeviceW, kernel.GetFinalPathNameByHandleW, kernel.CloseHandle, nt.NtCreateFile):
            fn.assert_not_called()

    def test_no_default_native_calls_and_no_implicit_hosted_execution(self):
        with patch.object(C, "WinDLL", create=True, side_effect=AssertionError("unisolated native load")) as load:
            self.assertEqual(path.observe_system_local_app_directory(), path.SystemPathStatus.UNAVAILABLE)
            self.assertEqual(_native_worker(), 2)
        load.assert_not_called()

    def test_pending_retains_io_storage_until_isolated_worker_exits(self):
        abort = Mock()
        with patch.object(path, "_PENDING_STORAGE", []) as retained:
            with self.assertRaises(path._Rejected):
                path._device_ok(Mock(return_value=0x103), abort, 20)
            abort.assert_called_once_with()
            self.assertEqual(len(retained), 2)
            with patch.object(path, "_windows_ports", side_effect=AssertionError("retry after pending")) as retry:
                self.assertEqual(path.observe_system_local_app_directory(pending_exit=abort), path.SystemPathStatus.UNAVAILABLE)
            retry.assert_not_called()

    def test_real_worker_process_never_loads_native_without_hosted_opt_in(self):
        env = dict(os.environ, PPM_CI_RULE_SYSTEM_PATH_READ="0")
        result = subprocess.run(_worker_command(), stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", timeout=20, close_fds=True, env=env, check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, "", ""))


if __name__ == "__main__":
    if sys.argv[1:2] == [_WORKER]:
        raise SystemExit(_native_worker())
    unittest.main()
