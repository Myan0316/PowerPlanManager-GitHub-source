"""Injected Win32 ABI tests only; no files, real ACL reads, or process launch."""
import ctypes as C
import unittest
from unittest.mock import Mock

import support  # noqa: F401
from desktop.scheduling import local_affinity_launch_win_access as probe


_S = probe.AccessObservation
_GUID = "\\\\?\\Volume{9543e5da-e904-4fd7-a9a8-562d4e07d004}\\"
_FOLDERS = ("", "Program Files", "Program Files\\Trusted App", "Program Files\\Trusted App\\App.exe")
_HANDLES = (10, 20, 30, 40)
_TOKEN = 101
_DESCRIPTOR = 7000


def _fill(out, value_type, value):
    C.cast(out, C.POINTER(value_type)).contents.value = value


def _write_utf16(buffer, text):
    units = (text + "\0").encode("utf-16-le")
    C.memmove(buffer, units, len(units))
    return len(units) // 2 - 1


class Fixture:
    def __init__(self):
        self.objects = dict(zip(_HANDLES, (_GUID + path for path in _FOLDERS)))
        self.groups = dict(zip(_HANDLES, (0x120089, 0x120089, 0x1200A9, 0x1200A9)))
        self.ids = dict(zip(_HANDLES, (b"a" * 16, b"b" * 16, b"c" * 16, b"d" * 16)))
        self.attrs = {10: 0x10, 20: 0x10, 30: 0x10, 40: 0x20}
        self.serial = {handle: 41 for handle in _HANDLES}
        self.tags = {}
        self.present, self.dacl, self.defaulted = 1, 9000, 0
        self.sec_status, self.privilege_count, self.granted = 0, 0, 1
        self.structure_size = 80
        self.check_result, self.descriptor_valid, self.response_size = 1, 1, 8
        self.device_name, self.fs_name = "\\Device\\HarddiskVolume4\\", "NTFS"
        self.object_accessed = None
        self.native = probe._Apis(*(Mock(side_effect=operation) for operation in (
            self.get_security, self.valid_descriptor, self.descriptor_length, self.get_dacl,
            self.access_check, self.local_free, self.information, self.final_path,
            self.volume_information, self.drive_type)))

    def get_security(self, handle, obj_type, info, owner, group, dacl, sacl, out):
        assert (obj_type, info, owner, group, dacl, sacl) == (1, 7, None, None, None, None)
        self.object_accessed = handle
        _fill(out, C.c_void_p, _DESCRIPTOR)
        return self.sec_status

    def valid_descriptor(self, descriptor):
        assert descriptor.value == _DESCRIPTOR
        return self.descriptor_valid

    def descriptor_length(self, descriptor):
        assert descriptor.value == _DESCRIPTOR
        return self.structure_size

    def get_dacl(self, descriptor, present, dacl, defaulted):
        assert descriptor.value == _DESCRIPTOR
        _fill(present, C.c_int32, self.present)
        _fill(dacl, C.c_void_p, self.dacl)
        _fill(defaulted, C.c_int32, self.defaulted)
        return 1

    def access_check(self, descriptor, token, desired, mapping, privilege, size, access, allowed):
        rights = C.cast(mapping, C.POINTER(probe._GenericMapping)).contents
        assert (descriptor.value, token, desired) == (_DESCRIPTOR, _TOKEN, 0x02000000)
        assert (rights.read, rights.write, rights.execute, rights.all) == (0x120089, 0x120116, 0x1200A0, 0x1F01FF)
        assert len(privilege) == 512 and C.cast(size, C.POINTER(C.c_uint32)).contents.value == 512
        _fill(privilege, C.c_uint32, self.privilege_count)
        _fill(size, C.c_uint32, self.response_size)
        _fill(access, C.c_uint32, self.groups[self.object_accessed])
        _fill(allowed, C.c_int32, self.granted)
        return self.check_result

    def local_free(self, descriptor):
        assert descriptor.value == _DESCRIPTOR
        return None

    def information(self, handle, selector, out, size):
        if selector == 9:
            assert size == 8
            entry = C.cast(out, C.POINTER(probe._Attributes)).contents
            entry.flags, entry.tag = self.attrs[handle], self.tags.get(handle, 0)
        else:
            assert selector == 18 and size == 24
            entry = C.cast(out, C.POINTER(probe._FileId)).contents
            entry.serial, entry.id[:] = self.serial[handle], self.ids[handle]
        return 1

    def final_path(self, handle, output, capacity, mode):
        assert capacity == 4096 and output[0] == 0xFFFF
        if mode == 2:
            assert handle == 10
            return _write_utf16(output, self.device_name)
        assert mode == 1
        return _write_utf16(output, self.objects[handle])

    def volume_information(self, handle, name, cap, serial, maximum, flags, fs_name, fs_size):
        assert (handle, name, cap, serial, maximum, flags, fs_size) == (10, None, 0, None, None, None, 32)
        _write_utf16(fs_name, self.fs_name)
        return 1

    def drive_type(self, guid):
        assert guid.lower() == _GUID.lower()
        return 3

    def observe(self, handles=_HANDLES, install=1, token=_TOKEN):
        return probe.observe_held_install_chain(handles, install, token, apis_factory=lambda: self.native)


class HeldLaunchAccessTests(unittest.TestCase):
    def test_two_rounds_same_chain_abi_owners_and_read_only_borrowed_handles(self):
        f = Fixture()
        self.assertEqual(f.observe(), _S.NO_MUTATION_RIGHT_OBSERVED)
        self.assertEqual([call.args[0] for call in f.native.get_security.call_args_list], list(_HANDLES) * 2)
        self.assertEqual([call.args[:2] for call in f.native.information.call_args_list],
                         [(handle, selector) for handle in _HANDLES for selector in (9, 18)] * 2)
        self.assertEqual(f.native.local_free.call_count, 8)
        self.assertEqual(f.native.drive_type.call_count, 2)

    def test_root_holder_disagreement_never_checks_an_unknown_or_remote_drive_path(self):
        for target in ("\\\\server\\share\\", "Z:\\", _GUID + "subdir"):
            f = Fixture()
            f.objects[10] = target
            self.assertEqual(f.observe(), _S.CHAIN_UNSUPPORTED)
            f.native.drive_type.assert_not_called()
        for field, value in (("device_name", "\\Device\\Mup\\server\\share\\"),
                             ("device_name", "\\Device\\CdRom3\\"),
                             ("device_name", "\\Device\\HarddiskVolume3\\other"),
                             ("fs_name", "ReFS"), ("fs_name", "NTFSjunk")):
            f = Fixture()
            setattr(f, field, value)
            self.assertEqual(f.observe(), _S.CHAIN_UNSUPPORTED)
            f.native.drive_type.assert_not_called()
        f = Fixture()
        f.native.drive_type.side_effect = None
        f.native.drive_type.return_value = 4
        self.assertEqual(f.observe(), _S.CHAIN_UNSUPPORTED)
        f.native.get_security.assert_not_called()

    def test_every_ancestor_identity_tag_shape_and_volume_are_required(self):
        for changed in ("tag", "reparse", "file_became_dir", "wrong_serial", "clone_id", "wrong_parent"):
            f = Fixture()
            if changed == "tag":
                f.tags[20] = 0xA0000003
            elif changed == "reparse":
                f.attrs[30] |= 0x400
            elif changed == "file_became_dir":
                f.attrs[40] |= 0x10
            elif changed == "wrong_serial":
                f.serial[30] = 42
            elif changed == "clone_id":
                f.ids[40] = f.ids[30]
            else:
                f.objects[40] = _GUID + "Program Files\\Other App\\App.exe"
            self.assertEqual(f.observe(), _S.CHAIN_UNSUPPORTED, changed)
        f = Fixture()
        f.objects[40] = _GUID + "Program Files\\Trusted App\\Installer.cmd"
        self.assertEqual(f.observe(), _S.CHAIN_UNSUPPORTED)

    def test_ancestor_delete_child_and_protected_parent_write_are_rejected(self):
        for handle, new_right in ((10, 0x40), (20, 0x40), (20, 0x02), (30, 0x04),
                                  (30, 0x100), (40, 0x02), (40, 0x10000), (40, 0x40000), (40, 0x80000)):
            f = Fixture()
            f.groups[handle] |= new_right
            self.assertEqual(f.observe(), _S.MUTATION_ALLOWED, (handle, new_right))
        f = Fixture()
        f.groups[10] |= 0x04  # an unrelated C:\ sibling is not the selected installation
        self.assertEqual(f.observe(), _S.NO_MUTATION_RIGHT_OBSERVED)

    def test_repeat_effective_rights_identity_and_native_device_drift_fail(self):
        for field, new_value in (("groups", 0x1200A9), ("ids", b"z" * 16)):
            f = Fixture()

            def final(handle, out, capacity, mode):
                if handle == 40:
                    if mode == 1 and f.native.final_path.call_count == 5:
                        getattr(f, field)[20] = new_value
                return f.final_path(handle, out, capacity, mode)

            # Change an already-read entry after the first snapshot's file read.
            f.native.final_path.side_effect = final
            self.assertEqual(f.observe(), _S.CHAIN_CHANGED)
        f = Fixture()

        def native_name(handle, out, capacity, mode):
            if mode == 2 and f.native.final_path.call_count > 2:
                f.device_name = "\\Device\\HarddiskVolume9\\"
            return f.final_path(handle, out, capacity, mode)

        f.native.final_path.side_effect = native_name
        self.assertEqual(f.observe(), _S.CHAIN_CHANGED)

    def test_acl_unsupported_privileged_or_stale_native_outparameters_never_pass(self):
        for field, value in (("check_result", 0), ("granted", 0), ("privilege_count", 1),
                             ("response_size", 513), ("response_size", 7),
                             ("descriptor_valid", 0), ("structure_size", 65537),
                             ("present", -1), ("defaulted", -1)):
            f = Fixture()
            setattr(f, field, value)
            self.assertEqual(f.observe(), _S.UNAVAILABLE, field)
            f.native.local_free.assert_called_once()
        for field, value in (("present", 0), ("dacl", None)):
            f = Fixture()
            setattr(f, field, value)
            self.assertEqual(f.observe(), _S.MUTATION_ALLOWED, field)
            f.native.access_check.assert_not_called()
        f = Fixture()
        f.sec_status = 5
        self.assertEqual(f.observe(), _S.UNAVAILABLE)
        f.native.local_free.assert_not_called()  # failed output ownership cannot be inferred
        f = Fixture()
        f.native.local_free.side_effect = None
        f.native.local_free.return_value = _DESCRIPTOR
        self.assertEqual(f.observe(), _S.UNAVAILABLE)
        f.native.local_free.assert_called_once()

    def test_invalid_handles_roles_and_denied_read_control_do_not_fake_protection(self):
        for args in (((10, 20, 20, 40), 1, _TOKEN), ((10, 20, 30, 40), False, _TOKEN),
                     (_HANDLES, 0, _TOKEN), (_HANDLES, 3, _TOKEN), (_HANDLES, 1, 30),
                     ((-1, 20, 30, 40), 1, _TOKEN), (_HANDLES, 1, C.c_void_p(-2).value)):
            f = Fixture()
            self.assertEqual(f.observe(*args), _S.UNAVAILABLE)
            f.native.final_path.assert_not_called()
        f = Fixture()
        f.groups[40] = 0x120080  # only READ_CONTROL/attrs/synchronize; not executable or readable image
        self.assertEqual(f.observe(), _S.UNAVAILABLE)
