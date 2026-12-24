"""Release parity and helper boundary regressions. No UAC or system writes."""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import support
from core.common import appearance
from core.platform import elevation, elevation_server
from desktop.app import startup


class ReleaseParityTests(unittest.TestCase):
    def test_appearance_retains_previous_version_and_failed_backup_keeps_current(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'appearance.json'
            appearance.save_appearance('Light', 'Rose', path)
            previous = path.read_bytes()
            appearance.save_appearance('Dark', 'Forest', path)
            backup = path.with_name(path.name + '.bak')
            self.assertEqual(previous, backup.read_bytes())
            current = path.read_bytes()
            with patch.object(appearance.shutil, 'copyfile', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    appearance.save_appearance('System', 'Ocean', path)
            self.assertEqual(current, path.read_bytes())
            self.assertEqual(previous, backup.read_bytes())
            self.assertEqual([], list(Path(directory).glob('*.tmp')))
            appearance.save_appearance('System', 'Ocean', path)
            self.assertEqual(current, backup.read_bytes())

    def test_dependency_and_low_process_guidance_preserves_actual_error(self):
        for detail, expected in [('WebView2 missing', 'Evergreen'),
                                 ('Failed to create netfx runtime', '.NET Framework 4.8'),
                                 ('resource missing', '普通 Windows 终端')]:
            with self.subTest(detail=detail):
                message = startup.startup_error_message(RuntimeError(detail), integrity='Low')
                self.assertIn(expected, message)
                self.assertIn(detail, message)
                self.assertIn('低完整性', message)


class HelperArgumentsTests(unittest.TestCase):
    @staticmethod
    def windows_arguments(command):
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        count = ctypes.c_int()
        result = shell.CommandLineToArgvW(command, ctypes.byref(count))
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return [result[i] for i in range(count.value)]
        finally:
            kernel.LocalFree(result)

    def test_special_names_survive_windows_argv_and_helper_parser(self):
        for frozen in (False, True):
            for name in ('-省电', '--operation', '中文 "引号" & more', '尾随 \\', '-x y'):
                with self.subTest(frozen=frozen, name=name), \
                        patch.object(elevation.sys, 'frozen', frozen, create=True):
                    config = elevation.SessionConfig(operation='rename', plan_id=support.PLAN_A, name=name)
                    _, parameters, _ = elevation._helper_command(
                        config, elevation.new_pipe_name(), support.PLAN_B,
                        int(time.time()) + 60, 123, 456)
                    arguments = self.windows_arguments('program.exe ' + parameters)
                    parsed = elevation_server.parse_helper_args(arguments[1:] if frozen else arguments[3:])
                    self.assertEqual(name, parsed.session.name)
                    self.assertEqual('rename', parsed.session.operation)
                    self.assertEqual(support.PLAN_A, parsed.session.plan_id)

    def test_helper_rejects_expired_and_unbounded_lifetimes(self):
        base = ['--elevation-helper', '--pipe', elevation.new_pipe_name(),
                '--session', support.PLAN_B, '--parent-pid', '123',
                '--parent-created', '456', '--operation', 'activate', '--plan-id', support.PLAN_A]
        with patch.object(elevation_server.time, 'time', return_value=1000):
            for expires in (999, 1301, 10**100):
                with self.subTest(expires=expires), self.assertRaises(argparse.ArgumentTypeError):
                    elevation_server.parse_helper_args(base + ['--expires', str(expires)])
            self.assertEqual(1300, elevation_server.parse_helper_args(base + ['--expires', '1300']).expires)
