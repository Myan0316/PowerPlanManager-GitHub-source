"""Opt-in hosted Windows ABI experiment: existing fixed NTFS root only.

No directories are created, no external shares are tested, and no user or
application directory is inspected. DOS namespace and volume observations
are not atomic, and no result is exposed as production storage authority.
"""

import ctypes
from dataclasses import dataclass
import os
import re
import sys
import sysconfig
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401  test path bootstrap

from desktop.rules.rule_profile_binding import DirectoryIdentity
from desktop.rules.rule_profile_win_directory import DirectoryRead, DirectoryReadStatus, inspect_pinned_local_directory


_DOS_DRIVE = re.compile(r"[A-Za-z]:")
_LOCAL_TARGET = re.compile(r"\\Device\\HarddiskVolume[0-9]+", re.IGNORECASE | re.ASCII)
_GUID_ROOT = re.compile(r"\\\\\?\\Volume\{[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\}\\",
                        re.IGNORECASE | re.ASCII)
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_DRIVE_FIXED = 3


def _opted_in(environ, platform, width, architecture):
    return (platform == "win32" and width == 8 and architecture == "win-amd64"
            and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64"
            and environ.get("GITHUB_ACTIONS") == "true" and environ.get("CI") == "true"
            and environ.get("PPM_CI_RULE_PROFILE_ROOT_READ") == "1")


@dataclass(frozen=True)
class _Ports:
    dos_target: object
    volume_for_drive: object
    drive_type: object
    open_root: object
    filesystem: object
    inspect_root: object
    close: object


def _first_mapping(raw):
    # QueryDosDeviceW may return undeleted previous mappings after the first.
    # They cannot make the current mapping acceptable.
    value, terminator, _ = raw.partition("\0")
    return value if value and terminator else None


def _binding(ports, drive):
    target = ports.dos_target(drive)
    if type(target) is not str or _LOCAL_TARGET.fullmatch(target) is None:
        raise AssertionError("drive does not directly name a supported local volume device")
    root = ports.volume_for_drive(drive + "\\")
    if type(root) is not str or _GUID_ROOT.fullmatch(root) is None:
        raise AssertionError("mount manager did not identify an exact volume GUID root")
    # Same direct device behind the drive letter and volume GUID before the
    # first directory metadata call. Do not use the DOS path to open anything.
    guid_target, drive_again = ports.dos_target(root[4:-1]), ports.dos_target(drive)
    if any(type(item) is not str or item.lower() != target.lower() for item in (guid_target, drive_again)):
        raise AssertionError("root and drive mappings did not agree")
    if ports.drive_type(root) != _DRIVE_FIXED:
        raise AssertionError("volume type was not fixed")
    return root, target.lower()


def _prove_root(ports, drive):
    if type(drive) is not str or _DOS_DRIVE.fullmatch(drive) is None:
        raise AssertionError("hosted test requires exactly a DOS system drive letter")
    root, target = _binding(ports, drive)
    handle = ports.open_root(root)
    if type(handle) is not int or not 0 < handle < _INVALID_HANDLE:
        raise AssertionError("read-only volume root handle unavailable")
    try:
        observed = ports.inspect_root(handle)
        if observed.status is not DirectoryReadStatus.OBSERVED or observed._identity is None:
            raise AssertionError(f"existing volume root inspection did not pass: {observed.status.value}")
        if observed._identity.path.lower() != root.lower():
            raise AssertionError("opened directory did not resolve to the same exact volume root")
        if ports.filesystem(handle) != "NTFS":
            raise AssertionError("filesystem was not NTFS on the opened directory")
        again, again_target = _binding(ports, drive)
        if (again.lower(), again_target) != (root.lower(), target):
            raise AssertionError("hosted root mapping changed during the observation")
    finally:
        if not ports.close(handle):
            raise AssertionError("closing the owned root directory handle was not confirmed")


def _native_ports():
    kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800)
    text, wchar = ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_wchar)
    dword, boolean, handle = ctypes.c_uint32, ctypes.c_int32, ctypes.c_void_p
    pdword = ctypes.POINTER(dword)

    def bind(name, result, *arguments):
        fn = getattr(kernel, name)
        fn.restype, fn.argtypes = result, arguments
        return fn

    query_dos = bind("QueryDosDeviceW", dword, text, wchar, dword)
    from_mount = bind("GetVolumeNameForVolumeMountPointW", boolean, text, wchar, dword)
    drive_type = bind("GetDriveTypeW", dword, text)
    create_file = bind("CreateFileW", handle, text, dword, dword, ctypes.c_void_p, dword, dword, handle)
    volume_info = bind("GetVolumeInformationByHandleW", boolean, handle, wchar, dword,
                       pdword, pdword, pdword, wchar, dword)
    close = bind("CloseHandle", boolean, handle)

    def dos_target(device):
        buffer = ctypes.create_unicode_buffer(512)
        count = query_dos(device, buffer, len(buffer))
        return _first_mapping(buffer[:count]) if 0 < count <= len(buffer) else None

    def volume_for_drive(root):
        buffer = ctypes.create_unicode_buffer(64)
        return buffer.value if from_mount(root, buffer, len(buffer)) else None

    def open_root(root):
        # Metadata only, read/write sharing (no DELETE access/share),
        # OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT, no inheritance.
        return create_file(root, 0x80, 0x3, None, 3, 0x02200000, None)

    def filesystem(directory_handle):
        buffer = ctypes.create_unicode_buffer(32)
        return buffer.value if volume_info(directory_handle, None, 0, None, None, None, buffer, len(buffer)) else None

    return _Ports(dos_target, volume_for_drive, drive_type, open_root, filesystem,
                  inspect_pinned_local_directory, close)


@unittest.skipUnless(_opted_in(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p), sysconfig.get_platform()),
                     "requires separately opted-in hosted Windows x64 read-only root test")
class WindowsLocalVolumeRootTests(unittest.TestCase):
    def test_existing_local_fixed_ntfs_root_identity(self):
        # Only the synthetic hosted VM's system drive is selected; SystemDrive
        # is a hint, not accepted as evidence of its identity or locality.
        _prove_root(_native_ports(), os.environ.get("SystemDrive"))
        print("PPM_NATIVE_RULE_PROFILE_ROOT_PASS scope=existing_fixed_ntfs_root writes=none", flush=True)


class RootProofContractTests(unittest.TestCase):
    _root = "\\\\?\\Volume{67456789-12ab-cdef-1234-56789abcdef0}\\"
    _target = "\\Device\\HarddiskVolume3"
    _handle = 71

    def ports(self):
        return _Ports(Mock(return_value=self._target), Mock(return_value=self._root), Mock(return_value=3),
                      Mock(return_value=self._handle), Mock(return_value="NTFS"),
                      Mock(return_value=DirectoryRead(DirectoryReadStatus.OBSERVED,
                                                     DirectoryIdentity(self._root, 9, bytes(range(16)), 16))),
                      Mock(return_value=1))

    def test_root_only_normal_path_and_owned_handle_cleanup(self):
        ports = self.ports()
        _prove_root(ports, "C:")
        self.assertEqual([call.args for call in ports.dos_target.call_args_list],
                         [(name,) for name in ["C:", self._root[4:-1], "C:"] * 2])
        self.assertEqual([call.args for call in ports.volume_for_drive.call_args_list], [("C:\\",)] * 2)
        self.assertEqual([call.args for call in ports.drive_type.call_args_list], [(self._root,)] * 2)
        ports.open_root.assert_called_once_with(self._root)
        ports.inspect_root.assert_called_once_with(self._handle)
        ports.filesystem.assert_called_once_with(self._handle)
        ports.close.assert_called_once_with(self._handle)

    def test_remote_subst_and_invalid_drive_names_fail_before_mount_query(self):
        for drive in (None, "C:dir", "C:\\mounted", "\\\\server\\share", "\\\\?\\C:\\"):
            ports = self.ports()
            with self.assertRaisesRegex(AssertionError, "DOS system drive letter"):
                _prove_root(ports, drive)
            ports.dos_target.assert_not_called()
        for target in ("\\Device\\Mup\\server\\share", "\\Device\\LanmanRedirector", "\\??\\X:\\folder",
                       self._target + "\\folder", "\\??\\Volume{other}", None):
            ports = self.ports()
            ports.dos_target.return_value = target
            with self.assertRaisesRegex(AssertionError, "directly name"):
                _prove_root(ports, "C:")
            ports.volume_for_drive.assert_not_called()
            ports.drive_type.assert_not_called()
            ports.open_root.assert_not_called()

    def test_current_mapping_only_and_preopen_rechecks(self):
        self.assertEqual(_first_mapping("remote\0good-old\0\0"), "remote")
        self.assertIsNone(_first_mapping("unterminated"))
        for change in ((self._target, self._target, "\\Device\\HarddiskVolume4"),
                       (self._target, "\\Device\\HarddiskVolume4", self._target)):
            ports = self.ports()
            ports.dos_target.side_effect = change
            with self.assertRaisesRegex(AssertionError, "mappings did not agree"):
                _prove_root(ports, "C:")
            ports.open_root.assert_not_called()
        for wrong in (self._root.rstrip("\\"), self._root + "folder", "\\\\server\\share", "C:\\"):
            ports = self.ports()
            ports.volume_for_drive.return_value = wrong
            with self.assertRaisesRegex(AssertionError, "exact volume GUID root"):
                _prove_root(ports, "C:")
            ports.open_root.assert_not_called()

    def test_nonfixed_and_non_ntfs_fail_closed(self):
        for not_fixed in (0, 1, 2, 4, 5, 6):
            ports = self.ports()
            ports.drive_type.return_value = not_fixed
            with self.assertRaisesRegex(AssertionError, "volume type was not fixed"):
                _prove_root(ports, "C:")
            ports.open_root.assert_not_called()
        ports = self.ports()
        ports.filesystem.return_value = "ReFS"
        with self.assertRaisesRegex(AssertionError, "filesystem was not NTFS"):
            _prove_root(ports, "C:")
        ports.close.assert_called_once_with(self._handle)

    def test_reparse_invalid_identity_and_mapping_change_close_the_handle(self):
        for mode in ("reparse", "wrong open", "different root", "different type", "close failed"):
            with self.subTest(mode=mode):
                ports = self.ports()
                if mode == "reparse":
                    ports.inspect_root.return_value = DirectoryRead(DirectoryReadStatus.UNSUPPORTED_OBJECT)
                elif mode == "wrong open":
                    ports.inspect_root.return_value = DirectoryRead(DirectoryReadStatus.OBSERVED,
                        DirectoryIdentity(self._root + "Sensitive", 9, bytes(range(16)), 16))
                elif mode == "different root":
                    ports.volume_for_drive.side_effect = self._root, self._root.replace("67456789", "abcdef31")
                elif mode == "different type":
                    ports.drive_type.side_effect = 3, 4
                else:
                    ports.close.return_value = 0
                with self.assertRaises(AssertionError) as error:
                    _prove_root(ports, "C:")
                self.assertNotIn("Sensitive", str(error.exception))
                ports.close.assert_called_once_with(self._handle)
                if mode in ("reparse", "wrong open"):
                    ports.filesystem.assert_not_called()
        for bad_handle in (None, 0, _INVALID_HANDLE):
            ports = self.ports()
            ports.open_root.return_value = bad_handle
            with self.assertRaisesRegex(AssertionError, "handle unavailable"):
                _prove_root(ports, "C:")
            ports.inspect_root.assert_not_called()
            ports.close.assert_not_called()

    def test_requires_explicit_actual_host_configuration(self):
        env = {"RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
               "GITHUB_ACTIONS": "true", "CI": "true", "PPM_CI_RULE_PROFILE_ROOT_READ": "1"}
        self.assertTrue(_opted_in(env, "win32", 8, "win-amd64"))
        for key in env:
            self.assertFalse(_opted_in({**env, key: ""}, "win32", 8, "win-amd64"))
        self.assertFalse(_opted_in(env, "linux", 8, "win-amd64"))
        self.assertFalse(_opted_in(env, "win32", 4, "win-amd64"))

    def test_native_bindings_keep_read_access_canonical_open_and_fixed_bounds(self):
        def written(text):
            def fill(_name, output, capacity):
                self.assertLessEqual(len(text), capacity)
                output[:len(text)] = text
                return len(text)
            return fill

        def filesystem(_handle, label, label_size, serial, max_component, flags, output, capacity):
            self.assertEqual((label, label_size, serial, max_component, flags), (None, 0, None, None, None))
            return written("NTFS\0")(None, output, capacity)

        kernel = SimpleNamespace(QueryDosDeviceW=Mock(side_effect=written(self._target + "\0old\0\0")),
                                 GetVolumeNameForVolumeMountPointW=Mock(side_effect=written(self._root + "\0")),
                                 GetDriveTypeW=Mock(return_value=3), CreateFileW=Mock(return_value=self._handle),
                                 GetVolumeInformationByHandleW=Mock(side_effect=filesystem),
                                 CloseHandle=Mock(return_value=1))
        result = self.ports().inspect_root.return_value
        with patch.object(ctypes, "WinDLL", create=True, return_value=kernel) as load, patch(
                __name__ + ".inspect_pinned_local_directory", return_value=result):
            _prove_root(_native_ports(), "C:")
        load.assert_called_once_with("kernel32.dll", winmode=0x800)
        kernel.CreateFileW.assert_called_once_with(self._root, 0x80, 3, None, 3, 0x02200000, None)
        kernel.CloseHandle.assert_called_once_with(self._handle)
        self.assertEqual(kernel.QueryDosDeviceW.call_args.args[-1], 512)
        self.assertEqual(kernel.GetVolumeNameForVolumeMountPointW.call_args.args[-1], 64)
        self.assertEqual(kernel.GetVolumeInformationByHandleW.call_args.args[-1], 32)
        self.assertIs(kernel.CreateFileW.restype, ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(kernel.GetVolumeInformationByHandleW.restype), 4)


if __name__ == "__main__":
    unittest.main()
