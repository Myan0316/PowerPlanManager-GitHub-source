"""Hosted acceptance for the real read-only inspector backend, not EnumWindows/UI.

The dedicated test interpreter owns one brief WS_VISIBLE window; it creates no
child process and queries no other window or process. The single injected row
deliberately bypasses enumeration (including its NOACTIVATE exclusion).
Visibility here means IsWindowVisible, not an interactive desktop or pixels.
References: Microsoft Win32 CreateWindowExW, SetWindowPos, DestroyWindow,
GetCurrentProcess, GetPriorityClass, and GetHandleInformation contracts.
"""

import ctypes
from ctypes import wintypes
import ntpath
import os
import sys
import unittest

import support
from desktop.scheduling.app_priority_inspector import PriorityInspector, _Windows


def _enabled(environ, platform, pointer_bytes):
    return (platform == "win32" and pointer_bytes == 8
            and environ.get("PPM_CI_OWNED_PRIORITY_INSPECTOR_TEST") == "1"
            and environ.get("GITHUB_ACTIONS") == "true"
            and environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64")


class InspectorWindowsGateTests(unittest.TestCase):
    def test_native_requires_x64_host_and_explicit_opt_in(self):
        env = {"PPM_CI_OWNED_PRIORITY_INSPECTOR_TEST": "1", "GITHUB_ACTIONS": "true",
               "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64"}
        self.assertTrue(_enabled(env, "win32", 8))
        for key in env:
            with self.subTest(key=key):
                self.assertFalse(_enabled({**env, key: ""}, "win32", 8))
        self.assertFalse(_enabled({**env, "RUNNER_ENVIRONMENT": "self-hosted"}, "win32", 8))
        self.assertFalse(_enabled(env, "linux", 8))
        self.assertFalse(_enabled(env, "win32", 4))


def _bind(dll, name, arguments, result):
    function = getattr(dll, name)
    function.argtypes, function.restype = arguments, result
    return function


@unittest.skipUnless(_enabled(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p)),
                     "requires explicit owned-window read-only acceptance on Windows x64 hosted runner")
class OwnedPriorityInspectorWindowsAcceptance(unittest.TestCase):
    def test_native_owned_window_same_handle_read_and_close(self):
        kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        user = ctypes.WinDLL("user32.dll", winmode=0x800, use_last_error=True)
        handle, word, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
        coord = ctypes.c_int
        create = _bind(user, "CreateWindowExW",
                       [word, wintypes.LPCWSTR, wintypes.LPCWSTR, word, coord, coord, coord, coord,
                        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HWND)
        position = _bind(user, "SetWindowPos",
                         [wintypes.HWND, wintypes.HWND, coord, coord, coord, coord, wintypes.UINT], boolean)
        destroy = _bind(user, "DestroyWindow", [wintypes.HWND], boolean)
        is_window = _bind(user, "IsWindow", [wintypes.HWND], boolean)
        thread_id = _bind(kernel, "GetCurrentThreadId", [], word)
        get_module_name = _bind(kernel, "GetModuleFileNameW", [wintypes.HMODULE, wintypes.LPWSTR, word], word)
        current_process = _bind(kernel, "GetCurrentProcess", [], handle)
        reference_priority = _bind(kernel, "GetPriorityClass", [handle], word)
        handle_info = _bind(kernel, "GetHandleInformation", [handle, ctypes.POINTER(word)], boolean)
        win = _Windows()  # Product bindings; no emulated Win32 responses.
        native_open, native_identity, native_priority, native_close = win.open, win.identity, win.priority, win.close
        events = []
        own_pid = os.getpid()
        image = ctypes.create_unicode_buffer(32768)
        self.assertTrue(0 < get_module_name(None, image, len(image)) < len(image), "own image unavailable")
        own_name = ntpath.basename(image.value).lower()
        title = "PowerPlanManager owned read-only acceptance"
        pseudo_handle = current_process()  # Reference path; not the product's retained handle.
        classes = {0x20: "normal", 0x4000: "below_normal", 0x8000: "above_normal",
                   0x40: "idle", 0x80: "high", 0x100: "realtime"}

        def open_owned(access, inherit, pid):
            self.assertEqual((access, inherit, pid), (0x101000, False, own_pid))
            value = native_open(access, inherit, pid)
            events.append(("open", value))
            return value

        def record_identity(value, row):
            result = native_identity(value, row)
            events.append(("identity", value, result))
            return result

        def record_priority(value):
            result = native_priority(value)
            events.append(("read", value, result))
            return result

        def record_close(value):
            confirmed = bool(native_close(value))
            if confirmed:
                flags = word()
                ctypes.set_last_error(0)
                usable = bool(handle_info(value, ctypes.byref(flags)))
                events.append(("close", value, confirmed, usable, ctypes.get_last_error()))
            else:
                events.append(("close", value, confirmed))
            return confirmed

        win.open, win.identity, win.priority, win.close = open_owned, record_identity, record_priority, record_close
        # A built-in class needs no callback registration. One tiny nonactivating
        # popup is only exposed for synchronous queries in this creating thread.
        hwnd = create(0x08000000, "STATIC", title, 0x80000000, 0, 0, 1, 1,
                      None, None, None, None)  # WS_EX_NOACTIVATE; initially hidden WS_POPUP.
        self.assertTrue(hwnd, f"owned window unavailable (Win32 {ctypes.get_last_error()})")
        try:
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW.
            self.assertTrue(position(hwnd, None, 0, 0, 0, 0, 0x57), "owned window could not be shown")
            row = (hwnd, thread_id(), own_pid, own_name, title)
            obj = PriorityInspector(native=lambda: win, enumerate_windows=lambda **_: (row,))
            try:
                view = obj.refresh(obj.prepare()["ticket"])
                self.assertEqual(view["status"], "ready")
                self.assertEqual(view["choices"],
                                 [{"index": 0, "name": own_name, "title": title, "readable": True}])
                self.assertEqual(len(events), 2)  # Refresh reads identity, never priority.
                retained = events[0][1]
                identity = events[1][2]
                self.assertTrue(retained and retained != pseudo_handle)
                self.assertTrue(identity and identity[0] == own_pid and identity[1] > 0)
                flags = word()
                self.assertTrue(handle_info(retained, ctypes.byref(flags)), "retained handle not valid")
                self.assertFalse(flags.value & 1, "retained handle must not be inheritable")
                before = reference_priority(pseudo_handle)
                self.assertIn(before, classes)
                result = obj.observe(view["view"], 0)
                after = reference_priority(pseudo_handle)
                self.assertEqual(after, before, "owned process priority changed during observation")
                self.assertEqual(result, {"status": "available", "priority": classes[before]})
                self.assertEqual(obj.close(view["view"]), {"status": "closed"})
                self.assertEqual(obj.observe(view["view"], 0), {"status": "unavailable"})
                self.assertEqual(events, [("open", retained), ("identity", retained, identity),
                                          ("identity", retained, identity), ("read", retained, before),
                                          ("identity", retained, identity), ("close", retained, True, False, 6)])
            finally:
                self.assertEqual(obj.close(), {"status": "closed"})
        finally:
            self.assertTrue(destroy(hwnd), f"owned window destroy failed (Win32 {ctypes.get_last_error()})")
            self.assertFalse(is_window(hwnd), "owned window still exists")
        print("PPM_NATIVE_OWNED_PRIORITY_INSPECTOR_PASS scope=backend_owned_window_read_only handle=closed window=destroyed")
