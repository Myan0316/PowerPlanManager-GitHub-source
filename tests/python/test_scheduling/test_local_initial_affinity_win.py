"""Linux-runnable contract tests for a gated Windows-only adapter.

No native EXE is selected or launched by these tests. Native ordinary-token
and packaged interactive behavior must be validated separately.
"""

import ctypes as C
import struct
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from desktop.scheduling import local_initial_affinity_image as image
from desktop.scheduling import local_initial_affinity_token as admission
from desktop.scheduling import local_initial_affinity_win as win
from desktop.rules import rule_profile_win_token as base_token


DOS = r"C:\用户目录\Example App.exe"
GUID = "\\\\" + "?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\"
DEVICE = "\\Device\\HarddiskVolume4\\"
PROOF = image._Proof(DOS, GUID + DOS[3:], DEVICE + DOS[3:], ())


def rejected(*args, **kwargs):
    raise image._Rejected()


def stream(name="::$DATA", *, next_offset=0, size=800, allocation=4096):
    field = name.encode("utf-16-le")
    return struct.pack("<IIqq", next_offset, len(field), size, allocation) + field


def groups(*entries):
    start = admission._Groups.values.offset
    size = C.sizeof(base_token._SidAndAttributes)
    buffer = C.create_string_buffer(2048)
    C.c_uint32.from_buffer(buffer).value = len(entries)
    at = start + size * len(entries)
    for index, (sid, attrs) in enumerate(entries):
        _, rev, authority, *subs = sid.split("-")
        source = bytes([int(rev), len(subs)]) + int(authority).to_bytes(6, "big")
        source += b"".join(int(part).to_bytes(4, "little") for part in subs)
        C.memmove(C.addressof(buffer) + at, source, len(source))
        item = base_token._SidAndAttributes.from_buffer(buffer, start + index * size)
        item.sid, item.attributes = C.addressof(buffer) + at, attrs
        at += len(source)
    return buffer, at


def privileges(*entries):
    buffer = C.create_string_buffer(2048)
    C.c_uint32.from_buffer(buffer).value = len(entries)
    start, size = admission._Privileges.values.offset, C.sizeof(admission._Privilege)
    for index, (luid, attrs) in enumerate(entries):
        item = admission._Privilege.from_buffer(buffer, start + index * size)
        item.luid.low, item.luid.high, item.attributes = *luid, attrs
    return buffer, start + size * len(entries)


class ImageTests(unittest.TestCase):
    def test_exact_absolute_local_exe_spelling_with_unicode(self):
        self.assertEqual(image._split(DOS), ("C:\\", ("用户目录", "Example App.exe")))
        self.assertTrue(image._GUID_ROOT.fullmatch(GUID))
        self.assertTrue(image._NT_ROOT.fullmatch(DEVICE))
        self.assertEqual(image._split(r"d:\app.EXE"), ("D:\\", ("app.EXE",)))

    def test_never_accepts_shortcuts_ads_device_url_unc_or_traversal(self):
        for path in (
            r"\\srv\share\app.exe", r"\\?\C:\app.exe", r"\\.\C:\app.exe", r"C:app.exe",
            r"app.exe", r"C:\a\app.exe:foo.exe", r"C:\foo.exe.lnk", r"C:\..\bad.exe",
            r"C:\NUL.exe", r"C:\CON .exe", r"C:\a\COM¹.exe", r"C:\a.\x.exe",
            r"C:/app.exe", "https://example.invalid/a.exe", "C:\\a\u202ex.exe",
            "C:\\aa\0.exe", "C:\\a\ud800.exe", "C:\\" + "\U00010400" * 240 + ".exe",
            r"C:\image.exe ", r"C:\folder \app.exe", r"C:\a\script.bat",
        ):
            with self.subTest(value=repr(path)):
                self.assertIsNone(image._split(path))

    def test_default_stream_required_and_any_named_stream_rejected(self):
        self.assertTrue(image._only_unnamed_stream(stream()))
        for raw in (stream(":Zone.Identifier:$DATA"), stream(":zone.identifier:$DATA", size=0),
                    stream(":Other:$DATA"), stream(next_offset=40), stream(size=0),
                    stream(allocation=-1), stream()[:-1], b"", b"\0" * 4096):
            with self.subTest(raw=raw[:32]):
                self.assertFalse(image._only_unnamed_stream(raw))

    def test_bridge_to_shell_not_invoked_when_drive_is_network(self):
        k = Mock()
        k.GetDriveTypeW.return_value = 4
        with self.assertRaises(image._Rejected):
            image._open_image(k, DOS)
        k.CreateFileW.assert_not_called()

    def test_reparse_ancestor_is_rejected_before_opening_descendant(self):
        k = Mock()
        k.GetDriveTypeW.return_value = 3
        k.CreateFileW.return_value = 37
        k.CloseHandle.return_value = 1
        def attr(handle, kind, out, size):
            C.cast(out, C.POINTER(image._Tag)).contents.attributes = 0x410
            return 1
        k.GetFileInformationByHandleEx.side_effect = attr
        with self.assertRaises(image._Rejected):
            image._open_image(k, DOS)
        k.CreateFileW.assert_called_once()
        k.CloseHandle.assert_called_once_with(37)

    def test_image_requires_default_stream_and_executable_pe_not_dll(self):
        k = Mock()
        def info(handle, kind, output, n):
            self.assertEqual((handle, kind), (37, 7))
            C.memmove(output, stream(), len(stream()))
            return 1
        k.GetFileInformationByHandleEx.side_effect = info
        dos = b"MZ" + b"\0" * 58 + (128).to_bytes(4, "little")
        header = b"PE\0\0" + (0x8664).to_bytes(2, "little") + b"\0" * 14 + struct.pack("<HHH", 240, 2, 0x20B)
        with patch.object(image, "_read_at", side_effect=[dos, header]) as read:
            image._image_supported(k, 37)
            self.assertEqual([call.args[2] for call in read.call_args_list], [0, 128])
        dll = header[:22] + struct.pack("<HH", 0x2002, 0x20B)
        with patch.object(image, "_read_at", side_effect=[dos, dll]), self.assertRaises(image._Rejected):
            image._image_supported(k, 37)
        k.GetFileInformationByHandleEx.side_effect = None
        k.GetFileInformationByHandleEx.return_value = 0
        with patch.object(image, "_read_at") as read, self.assertRaises(image._Rejected):
            image._image_supported(k, 37)
        read.assert_not_called()


class TokenTests(unittest.TestCase):
    def test_only_real_standard_default_or_limited_deny_only_admin(self):
        admin, users = "S-1-5-32-544", "S-1-5-32-545"
        ordinary = [(users, 4)]
        self.assertTrue(admission._has_safe_groups(*groups(*ordinary), 1))
        self.assertTrue(admission._has_safe_groups(*groups(*ordinary, (admin, 16)), 3))
        for entries, kind in (
            (ordinary, 2), (ordinary, 3), (ordinary + [(admin, 16)], 1),
            (ordinary + [(admin, 4)], 3), (ordinary + [(admin, 20)], 3),
            (ordinary + [(admin, 0)], 3), (ordinary + ordinary, 1),
        ):
            with self.subTest(entries=entries, kind=kind):
                self.assertFalse(admission._has_safe_groups(*groups(*entries), kind))

    def test_only_allowlisted_privileges_even_for_disabled_entries(self):
        allowed = {(14, 0), (23, 0)}
        self.assertEqual(admission._ordinary_privileges(*privileges(((23, 0), 3)), allowed),
                         frozenset({((23, 0), 3)}))
        for value in ((((20, 0), 0),), (((14, 0), 4),), (((14, 0), 0), ((14, 0), 0))):
            with self.subTest(value=value):
                self.assertIsNone(admission._ordinary_privileges(*privileges(*value), allowed))

    def test_bad_token_group_pointer_is_rejected_without_dereferencing(self):
        data, used = groups(("S-1-5-32-545", 4))
        for address in (1, C.addressof(data), C.addressof(data) + used - 1):
            base_token._SidAndAttributes.from_buffer(data, admission._Groups.values.offset).sid = address
            self.assertFalse(admission._has_safe_groups(data, used, 1))


class LaunchTests(unittest.TestCase):
    def configure(self):
        native = Mock()
        native.choose.return_value = image._Image(PROOF, [10, 11])
        native.context.side_effect = [win._Context("ordinary", 0b1100, 0b1111),
                                      win._Context("ordinary", 0b1100, 0b1111),
                                      win._Context("ordinary", 0b0100, 0b1111)]
        native.consent.return_value = native.verified.return_value = True
        def dispatch(permit, child):
            child.process, child.thread, child.pid, child.tid = 21, 22, 101, 102
            return True
        native.dispatch.side_effect = dispatch
        native.close.return_value = True
        return native

    def test_adapter_does_not_expose_standalone_public_dispatch(self):
        # A future gate change must not resurrect the old coordinate-only
        # entry, which skipped fixed host and exclusive session admission.
        with patch.object(win, "_RELEASE_ENABLED", True):
            self.assertFalse(hasattr(win, "run_local_initial_affinity_once"))

    def test_dedicated_start_is_once_and_new_child_handles_only(self):
        native = self.configure()
        self.assertIs(win._attempt(native, 2), win.LaunchStatus.VERIFIED)
        self.assertEqual([x[0] for x in native.mock_calls],
                         ["context", "choose", "consent", "context", "prepare", "select",
                          "recheck", "context", "dispatch", "verified", "close"])
        native.select.assert_called_once_with(4)
        native.close.assert_called_once_with([10, 11, 21, 22])

    def test_rejection_precedes_picker_for_context_failures(self):
        for bad in (True, -1, 64, {}, 3.0):
            native = self.configure()
            self.assertIs(win._attempt(native, bad), win.LaunchStatus.NOT_STARTED)
            native.context.assert_not_called()
        native = self.configure()
        native.context.side_effect = rejected
        self.assertIs(win._attempt(native, 2), win.LaunchStatus.NOT_STARTED)
        native.choose.assert_not_called()
        native.dispatch.assert_not_called()

    def test_cancel_does_not_update_mask_or_launch(self):
        for choose_cancelled in (True, False):
            native = self.configure()
            if choose_cancelled:
                native.choose.return_value = None
            else:
                native.consent.return_value = False
            self.assertIs(win._attempt(native, 2), win.LaunchStatus.CANCELLED)
            native.select.assert_not_called()
            native.dispatch.assert_not_called()
            native.close.assert_called_once_with([] if choose_cancelled else [10, 11])

    def test_only_explicit_no_is_cancelled_confirmation_failure_is_not_started(self):
        for reply, expected in ((7, win.LaunchStatus.CANCELLED), (0, win.LaunchStatus.NOT_STARTED),
                                (2, win.LaunchStatus.NOT_STARTED), (-1, win.LaunchStatus.NOT_STARTED)):
            with self.subTest(reply=reply):
                native = self.configure()
                bindings = object.__new__(win._Windows)
                native.consent.side_effect = bindings.consent
                user = Mock()
                user.MessageBoxW.return_value = reply
                with patch.object(C, "WinDLL", return_value=user, create=True):
                    self.assertIs(win._attempt(native, 2), expected)
                native.prepare.assert_not_called()
                native.select.assert_not_called()
                native.dispatch.assert_not_called()
                native.close.assert_called_once_with([10, 11])

    def test_explicit_native_yes_maps_to_consent(self):
        bindings = object.__new__(win._Windows)
        user = Mock()
        user.MessageBoxW.return_value = 6
        with patch.object(C, "WinDLL", return_value=user, create=True):
            self.assertIs(bindings.consent(image._Image(PROOF), 2), True)

    def test_wrong_native_consent_type_is_not_started(self):
        native = self.configure()
        native.consent.return_value = 1
        self.assertIs(win._attempt(native, 2), win.LaunchStatus.NOT_STARTED)
        native.dispatch.assert_not_called()

    def test_changed_observation_or_expired_consent_cannot_dispatch(self):
        for kind in ("path", "changed-token", "changed-mask", "deadline"):
            native = self.configure()
            values = [10, 10, 10]
            if kind == "path":
                native.recheck.side_effect = rejected
            if kind == "changed-token":
                native.context.side_effect = [win._Context("ordinary", 12, 15), win._Context("changed", 12, 15)]
            if kind == "changed-mask":
                native.context.side_effect = [win._Context("ordinary", 12, 15)] * 3
            if kind == "deadline":
                values = [10, 10, 55]
            self.assertIs(win._attempt(native, 2, clock=lambda: values.pop(0)), win.LaunchStatus.NOT_STARTED)
            native.dispatch.assert_not_called()

    def test_failed_or_ambiguous_creation_never_retries_or_claims_not_started(self):
        for failure in ("api-false", "api-exception", "readback", "cleanup", "cleanup-exception"):
            native = self.configure()
            if failure in ("api-false", "api-exception"):
                def invalid_dispatch(unused, child):
                    child.process, child.thread = 41, 42  # Not owned on failure.
                    if failure == "api-exception":
                        raise OSError()
                    return False
                native.dispatch.side_effect = invalid_dispatch
            if failure == "readback":
                native.verified.side_effect = rejected
            if failure == "cleanup":
                native.close.return_value = False
            if failure == "cleanup-exception":
                native.close.side_effect = OSError
            with self.subTest(kind=failure):
                self.assertIs(win._attempt(native, 2), win.LaunchStatus.UNCONFIRMED)
                self.assertEqual(native.dispatch.call_count, 1)
                native.close.assert_called_once_with([10, 11] if failure.startswith("api") else [10, 11, 21, 22])

    def test_system_job_unknown_or_present_never_reaches_token_or_mask(self):
        for api_result, job in ((0, 0), (1, -1), (1, 1)):
            native = object.__new__(win._Windows)
            native._k = Mock()
            native._k.GetCurrentProcess.return_value = win._CALLER
            def check(process, unused, output):
                C.cast(output, C.POINTER(win._I32)).contents.value = job
                return api_result
            native._k.IsProcessInJob.side_effect = check
            with patch.object(admission, "_observe_ordinary") as observe, self.assertRaises(image._Rejected):
                native.context()
            observe.assert_not_called()

    def test_create_has_no_inherited_control_channel_or_suspended_child(self):
        native = object.__new__(win._Windows)
        native._k = Mock()
        native._k.CreateProcessW.return_value = 1
        command = C.create_unicode_buffer('"C:\\用户目录\\Example App.exe"')
        data = win._environment({"SYSTEMROOT": "C:\\Windows"})
        prepared = win._Dispatch(PROOF.volume_path, command, "C:\\Windows\\System32", data)
        self.assertTrue(native.dispatch(prepared, win._ProcessInformation()))
        args = native._k.CreateProcessW.call_args.args
        self.assertEqual(args[:8], (PROOF.volume_path, command, None, None, False, 0x10400, data, prepared.cwd))
        self.assertEqual(C.cast(args[8], C.POINTER(win._StartupInfo)).contents.dwFlags, 0)

    def test_runtime_variables_are_not_passed_and_compat_bypass_is_refused(self):
        output = win._environment({"Z": "value", "_PYI_ARCHIVE_FILE": "frozen", "A": "中文",
                                  "PYINSTALLER_RESET_ENVIRONMENT": "0"})
        self.assertEqual(output[:], "A=中文\0Z=value\0\0")
        with self.assertRaises(image._Rejected):
            win._environment({"__compat_layer": "RunAsInvoker"})

    def test_child_receipt_rejects_quick_exit_wrong_mask_and_wrong_image(self):
        child = win._ProcessInformation(21, 22, 55, 56)
        k = Mock()
        k.GetCurrentProcessId.return_value = 7
        def image_name(handle, mode, output, count):
            self.assertEqual((handle, mode), (21, 1))
            output.value = PROOF.native_path
            C.cast(count, C.POINTER(win._U32)).contents.value = len(PROOF.native_path)
            return 1
        k.QueryFullProcessImageNameW.side_effect = image_name
        k.WaitForSingleObject.return_value = win._WAIT_TIMEOUT
        with patch.object(win, "_process_identity", return_value=(55, 200)), \
                patch.object(win, "_group_masks", return_value=(4, 15)):
            self.assertTrue(win._verified(k, child, PROOF.native_path, 4, 15))
            with self.assertRaises(image._Rejected):
                win._verified(k, child, DEVICE + "Other.exe", 4, 15)
            with self.assertRaises(image._Rejected):
                win._verified(k, child, PROOF.native_path, 8, 15)
            k.WaitForSingleObject.return_value = 0
            with self.assertRaises(image._Rejected):
                win._verified(k, child, PROOF.native_path, 4, 15)


if __name__ == "__main__":
    unittest.main()
