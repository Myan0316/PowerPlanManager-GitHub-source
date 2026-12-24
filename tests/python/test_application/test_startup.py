import ctypes
from ctypes import wintypes
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import support
import main as app_main
from desktop.app import startup

_spec = importlib.util.spec_from_file_location(
    'package_check', Path(__file__).resolve().parents[2] / 'windows' / 'distribution_cases' / 'package_check.py')
package_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(package_check)


ZONE = ':Zone.Identifier'


def _make_assembly(root, relative):
    path = Path(root) / Path(relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'dll')
    return path


def _add_zone(path):
    with open(str(path) + ZONE, 'w', encoding='ascii') as stream:
        stream.write('[ZoneTransfer]\r\nZoneId=3\r\n')


def _has_zone(path):
    try:
        with open(str(path) + ZONE, 'r', encoding='ascii') as stream:
            return 'ZoneId=3' in stream.read()
    except FileNotFoundError:
        return False


def _make_all(root):
    return [_make_assembly(root, relative) for relative in startup.ALLOWED_ASSEMBLIES]


class StartupTests(unittest.TestCase):
    def test_missing_webview2_has_install_instruction_and_no_fallback(self):
        class Loader:
            pass
        loader = Loader()
        loader.GetAvailableCoreWebView2BrowserVersionString = Mock(return_value=-2147467259)
        import webview
        with patch.object(webview, '__file__', str(Path(__file__)), create=True), \
                patch.object(ctypes, 'WinDLL', return_value=loader):
            with self.assertRaisesRegex(RuntimeError, 'Evergreen Runtime'):
                startup.webview2_version()

    def test_readonly_diagnosis_reports_missing_runtime_as_failure(self):
        with patch.object(startup, 'webview2_version', side_effect=RuntimeError('missing')):
            result = startup.diagnose()
        self.assertFalse(result['passed'])
        self.assertEqual('missing', result['error'])
        self.assertIn('integrity', result)

    def test_source_checkout_is_not_unblocked_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            target = _make_assembly(folder, startup.ALLOWED_ASSEMBLIES[0])
            _add_zone(target)
            result = startup.unblock_package(folder)
            self.assertFalse(result['attempted'])
            self.assertEqual(0, result['removed'])
            self.assertTrue(_has_zone(target))

    def test_unblock_package_removes_download_mark(self):
        with tempfile.TemporaryDirectory() as folder, \
                tempfile.TemporaryDirectory() as outside:
            allowed = _make_all(folder)
            outside_target = _make_assembly(outside, startup.ALLOWED_ASSEMBLIES[0])
            extra = Path(folder) / '_internal' / 'extra.dll'
            extra.write_bytes(b'dll')
            for target in allowed + [outside_target, extra]:
                _add_zone(target)
            result = startup.unblock_package(folder, force=True)
            self.assertTrue(result['attempted'])
            self.assertEqual(3, result['checked'])
            self.assertEqual(3, result['removed'])
            self.assertEqual([], result['failed'])
            for target in allowed:
                self.assertFalse(_has_zone(target))
            self.assertTrue(_has_zone(outside_target))
            self.assertTrue(_has_zone(extra))

    def test_unblock_package_is_clean_without_marks(self):
        with tempfile.TemporaryDirectory() as folder:
            _make_all(folder)
            result = startup.unblock_package(folder, force=True)
            self.assertEqual(3, result['checked'])
            self.assertEqual(0, result['removed'])
            self.assertEqual([], result['failed'])

    def test_unblock_rejects_hardlinked_assembly(self):
        with tempfile.TemporaryDirectory() as folder, \
                tempfile.TemporaryDirectory() as outside:
            target = _make_assembly(folder, startup.ALLOWED_ASSEMBLIES[0])
            link = Path(outside) / 'hardlink.dll'
            try:
                os.link(target, link)
            except OSError as error:
                self.skipTest(f'hard links unavailable: {error}')
            _add_zone(target)
            result = startup.unblock_package(folder, force=True)
            self.assertTrue(any('multiple hard links' in item['error']
                                for item in result['failed']))
            self.assertTrue(_has_zone(target))
            self.assertTrue(_has_zone(link))

    def test_unblock_rejects_reparse_directory(self):
        with tempfile.TemporaryDirectory() as folder, \
                tempfile.TemporaryDirectory() as outside:
            target = _make_assembly(outside, startup.ALLOWED_ASSEMBLIES[0])
            _add_zone(target)
            link = Path(folder) / '_internal'
            try:
                created = subprocess.run(
                    ['cmd.exe', '/c', 'mklink', '/J', str(link), str(outside)],
                    capture_output=True, text=True,
                )
            except OSError as error:
                self.skipTest(f'junction creation unavailable: {error}')
            if created.returncode != 0:
                self.skipTest('junction creation unavailable: ' + created.stderr.strip())
            try:
                result = startup.unblock_package(folder, force=True)
            finally:
                if link.exists():
                    os.rmdir(link)
            self.assertTrue(any('reparse point' in item['error']
                                for item in result['failed']))
            self.assertTrue(_has_zone(target))

    def test_unblock_skips_when_stream_identity_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            target = _make_assembly(folder, startup.ALLOWED_ASSEMBLIES[0])
            _add_zone(target)
            replacement = Path(folder) / 'replacement.dll'
            replacement.write_bytes(b'new')
            _add_zone(replacement)
            original = startup._open_stream_handle

            def swapped(path):
                # Simulate the pathname being redirected to a different file
                # between verification and stream opening. The base handle is
                # still the verified file, so the stream identity must differ.
                return original(replacement)

            with patch.object(startup, '_open_stream_handle', side_effect=swapped):
                result = startup.unblock_package(folder, force=True)
            self.assertTrue(any('identity changed' in item['error']
                                for item in result['failed']))
            self.assertEqual(0, result['removed'])
            self.assertTrue(_has_zone(target))
            self.assertTrue(_has_zone(replacement))

    def test_unblock_rejects_in_package_unrelated_final_path_before_open(self):
        with tempfile.TemporaryDirectory() as folder:
            target = _make_assembly(folder, startup.ALLOWED_ASSEMBLIES[0])
            unrelated = Path(folder) / '_internal' / 'unrelated.dll'
            unrelated.write_bytes(b'unrelated')
            _add_zone(target)
            _add_zone(unrelated)
            with patch.object(startup, '_final_path', return_value=str(unrelated)), \
                    patch.object(startup, '_open_stream_handle') as open_stream:
                result = startup.unblock_package(folder, force=True)
            self.assertTrue(any('does not match whitelist candidate' in item['error']
                                for item in result['failed']))
            open_stream.assert_not_called()
            self.assertEqual(0, result['removed'])
            self.assertTrue(_has_zone(target))
            self.assertTrue(_has_zone(unrelated))

    @unittest.skipUnless(os.name == 'nt', 'Windows path normalization')
    def test_final_path_requires_exact_normalized_candidate(self):
        expected = r'C:\Pkg\_internal\pythonnet\runtime\Python.Runtime.dll'
        same = r'\\?\c:\pkg\_INTERNAL\PYTHONNET\RUNTIME\python.runtime.DLL'
        startup._assert_final_path(expected, same)
        with self.assertRaisesRegex(OSError, 'does not match whitelist candidate'):
            startup._assert_final_path(expected, r'C:\Pkg\unrelated.dll')

    @unittest.skipUnless(os.name == 'nt', 'Windows 8.3 short path normalization')
    def test_unblock_package_accepts_8dot3_short_root_path(self):
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetShortPathNameW.argtypes = [
            ctypes.wintypes.LPCWSTR, ctypes.wintypes.LPWSTR, ctypes.wintypes.DWORD
        ]
        kernel.GetShortPathNameW.restype = ctypes.wintypes.DWORD
        with tempfile.TemporaryDirectory(prefix='longpackagefolder_') as folder:
            allowed = _make_all(folder)
            for target in allowed:
                _add_zone(target)
            buf = ctypes.create_unicode_buffer(32768)
            length = kernel.GetShortPathNameW(folder, buf, len(buf))
            short_folder = buf.value if length else folder
            result = startup.unblock_package(short_folder, force=True)
            self.assertEqual(3, result['checked'])
            self.assertEqual(3, result['removed'])
            self.assertEqual([], result['failed'])
            for target in allowed:
                self.assertFalse(_has_zone(target))

    def test_unblock_path_errors_are_kept_and_other_paths_continue(self):
        with tempfile.TemporaryDirectory() as folder:
            allowed = _make_all(folder)
            for target in allowed:
                _add_zone(target)
            original = startup._safe_assembly

            def guarded(base, relative):
                if relative.name == 'Microsoft.Web.WebView2.WinForms.dll':
                    raise OSError(0, 'simulated locked assembly', str(base / relative))
                return original(base, relative)

            with patch.object(startup, '_safe_assembly', side_effect=guarded):
                result = startup.unblock_package(folder, force=True)
            self.assertEqual(2, result['removed'])
            self.assertEqual(1, len(result['failed']))
            self.assertIn('simulated locked assembly', result['failed'][0]['error'])
            self.assertTrue(_has_zone(allowed[2]))
            self.assertTrue(_has_zone(allowed[0]) is False)
            self.assertTrue(_has_zone(allowed[1]) is False)

    def test_unblock_error_text_keeps_each_path(self):
        result = {'failed': [
            {'path': r'C:\pkg\_internal\a.dll', 'error': 'reparse point rejected'},
            {'path': r'C:\pkg\_internal\b.dll', 'error': 'multiple hard links rejected'},
        ]}
        text = startup.unblock_error_text(result)
        self.assertIn(r'C:\pkg\_internal\a.dll', text)
        self.assertIn('reparse point rejected', text)
        self.assertIn(r'C:\pkg\_internal\b.dll', text)
        self.assertIn('multiple hard links rejected', text)

    def test_unblock_does_not_use_resolve(self):
        with tempfile.TemporaryDirectory() as folder:
            _make_all(folder)
            with patch.object(Path, 'resolve', side_effect=AssertionError('resolve used')):
                result = startup.unblock_package(folder, force=True)
            self.assertEqual([], result['failed'])
            self.assertEqual(3, result['checked'])

    def test_diagnose_carries_unblock_failure(self):
        failed = {'attempted': True, 'root': 'x', 'checked': 0, 'removed': 0,
                  'failed': [{'path': 'x/Python.Runtime.dll',
                              'error': 'reparse point rejected'}]}
        with patch.object(startup, 'webview2_version', side_effect=RuntimeError('missing')):
            result = startup.diagnose(unblock_result=failed)
        self.assertFalse(result['passed'])
        self.assertEqual(failed, result['unblock'])
        self.assertEqual('missing', result['error'])

    def test_process_integrity_level_is_reported(self):
        self.assertIn(startup.process_integrity_level(), {
            'Untrusted', 'Low', 'Medium', 'High', 'System', 'Protected', 'Unknown',
        })

    def test_clr_loader_error_points_to_unblock_and_fresh_extraction(self):
        message = startup.startup_error_message(
            RuntimeError('Failed to resolve Python.Runtime.Loader.Initialize'))
        self.assertIn('仓库之外', message)
        self.assertIn('_internal', message)
        self.assertIn('解除锁定', message)
        self.assertIn('下载', message)
        self.assertNotIn('请确认安装了 Microsoft Edge WebView2', message)
        self.assertIn('Python.Runtime.Loader.Initialize', message)

    def test_low_integrity_error_adds_normal_folder_instruction(self):
        message = startup.startup_error_message(
            RuntimeError('Failed to resolve Python.Runtime.Loader.Initialize'),
            integrity='Low')
        self.assertIn('低完整性', message)
        self.assertIn('桌面', message)

    def test_general_startup_error_preserves_actual_cause(self):
        message = startup.startup_error_message(RuntimeError('找不到网页资源'))
        self.assertIn('找不到网页资源', message)
        self.assertNotIn('受限构建目录', message)


class MainDispatchTests(unittest.TestCase):
    def test_helper_invalid_args_never_runs_unblock(self):
        with patch.object(startup, 'unblock_package') as unblock:
            code = app_main.main(['--elevation-helper', '--unknown-option'])
        self.assertEqual(2, code)
        unblock.assert_not_called()

    def test_helper_flag_precedes_self_test_in_all_orders(self):
        cases = [
            ['--unblock-self-test', '--elevation-helper'],
            ['--elevation-helper', '--unblock-self-test'],
            ['--unblock-self-test', 'payload.json', '--elevation-helper'],
            ['--elevation-helper', 'payload.json', '--unblock-self-test'],
        ]
        for arguments in cases:
            with patch.object(startup, 'unblock_package') as unblock, \
                    patch.object(startup, 'save_report') as save:
                code = app_main.main(arguments)
            self.assertEqual(2, code, arguments)
            unblock.assert_not_called()
            save.assert_not_called()

    def test_cleanup_failure_is_visible_with_per_path_detail(self):
        failed = {
            'attempted': True, 'root': r'C:\pkg', 'checked': 0, 'removed': 0,
            'failed': [{'path': r'C:\pkg\_internal\webview\lib\Core.dll',
                        'error': 'reparse point rejected'}],
        }
        with patch.object(startup, 'unblock_package', return_value=failed), \
                patch.object(startup, 'show_startup_error') as shown:
            code = app_main.main(['--unknown-option'])
        self.assertEqual(1, code)
        shown.assert_called_once()
        message = str(shown.call_args.args[0])
        self.assertIn(r'C:\pkg\_internal\webview\lib\Core.dll', message)
        self.assertIn('reparse point rejected', message)

    def test_diagnose_failure_writes_unblock_detail(self):
        failed = {
            'attempted': True, 'root': r'C:\pkg', 'checked': 0, 'removed': 0,
            'failed': [{'path': r'C:\pkg\Python.Runtime.dll',
                        'error': 'multiple hard links rejected'}],
        }
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'diagnose.json'
            with patch.object(startup, 'unblock_package', return_value=failed), \
                    patch.object(startup, 'diagnose', return_value={
                        'passed': False, 'unblock': failed}):
                code = app_main.main(['--diagnose', str(output)])
            self.assertEqual(1, code)
            import json
            data = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(failed, data['unblock'])


class SmokeConclusionTests(unittest.TestCase):
    def test_low_medium_high_unknown_are_distinguished(self):
        cases = [
            ('Low', True, 'NOT VERIFIED (Low integrity)', False, 'Low'),
            ('Low', False, 'NOT VERIFIED (Low integrity)', False, 'Low'),
            ('Medium', True, 'PASS', True, 'Medium'),
            ('Medium', False, 'FAILED (Medium)', False, 'Medium'),
            ('High', True, 'NOT VERIFIED (High integrity)', False, 'High'),
            ('Unknown', True, 'NOT VERIFIED (Unknown integrity)', False, 'Unknown'),
        ]
        for integrity, passed, medium, verified, environment in cases:
            with self.subTest(integrity=integrity, passed=passed):
                result = package_check.native_smoke_conclusion(
                    integrity, {'passed': passed, 'returncode': 0 if passed else 1})
                self.assertEqual(medium, result['native_smoke_medium'])
                self.assertEqual(verified, result['native_smoke_medium_verified'])
                self.assertEqual(environment, result['native_smoke_environment'])
                self.assertEqual(passed, result['native_smoke_passed'])
                if passed:
                    self.assertIn('PASS', result['native_smoke'])
                else:
                    self.assertIn('FAILED', result['native_smoke'])
                if integrity not in ('Low', 'Medium'):
                    self.assertNotIn('validation PASS', result['native_smoke'])


if __name__ == '__main__':
    unittest.main()
