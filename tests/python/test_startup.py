import ctypes
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import support
from desktop import startup

class StartupTests(unittest.TestCase):
    def test_missing_webview2_has_install_instruction_and_no_fallback(self):
        class Loader:
            pass
        loader=Loader()
        from unittest.mock import Mock
        loader.GetAvailableCoreWebView2BrowserVersionString=Mock(return_value=-2147467259)
        import webview
        with patch.object(webview,'__file__',str(Path(__file__)),create=True), patch.object(ctypes,'WinDLL',return_value=loader):
            with self.assertRaisesRegex(RuntimeError,'Evergreen Runtime'):
                startup.webview2_version()

    def test_readonly_diagnosis_reports_missing_runtime_as_failure(self):
        with patch.object(startup,'webview2_version',side_effect=RuntimeError('missing')):
            result=startup.diagnose()
        self.assertFalse(result['passed'])
        self.assertEqual('missing',result['error'])
        self.assertIn('integrity',result)

    def test_source_checkout_is_not_unblocked_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'Python.Runtime.dll'
            target.write_bytes(b'dll')
            with open(str(target)+':Zone.Identifier','w',encoding='ascii') as stream:
                stream.write('[ZoneTransfer]\r\nZoneId=3\r\n')
            result=startup.unblock_package(folder)
            self.assertFalse(result['attempted'])
            self.assertEqual(0,result['removed'])
            with open(str(target)+':Zone.Identifier','r',encoding='ascii') as stream:
                self.assertIn('ZoneId=3',stream.read())

    def test_unblock_package_removes_download_mark(self):
        with tempfile.TemporaryDirectory() as folder:
            first=Path(folder)/'Python.Runtime.dll'
            second=Path(folder)/'Microsoft.Web.WebView2.Core.dll'
            first.write_bytes(b'dll')
            second.write_bytes(b'dll')
            for target in (first,second):
                with open(str(target)+':Zone.Identifier','w',encoding='ascii') as stream:
                    stream.write('[ZoneTransfer]\r\nZoneId=3\r\n')
            result=startup.unblock_package(folder,force=True)
            self.assertTrue(result['attempted'])
            self.assertEqual(2,result['removed'])
            self.assertEqual([],result['failed'])
            for target in (first,second):
                with self.assertRaises(FileNotFoundError):
                    open(str(target)+':Zone.Identifier','r',encoding='ascii')

    def test_unblock_package_is_clean_without_marks(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/'app.js').write_text('x',encoding='utf-8')
            result=startup.unblock_package(folder,force=True)
            self.assertEqual(0,result['removed'])
            self.assertEqual([],result['failed'])

    def test_process_integrity_level_is_reported(self):
        self.assertIn(startup.process_integrity_level(),{
            'Untrusted','Low','Medium','High','System','Protected','Unknown',
        })

    def test_clr_loader_error_points_to_unblock_and_fresh_extraction(self):
        message=startup.startup_error_message(RuntimeError('Failed to resolve Python.Runtime.Loader.Initialize'))
        self.assertIn('仓库之外',message)
        self.assertIn('_internal',message)
        self.assertIn('解除锁定',message)
        self.assertIn('下载',message)
        self.assertNotIn('请确认安装了 Microsoft Edge WebView2',message)
        self.assertIn('Python.Runtime.Loader.Initialize',message)

    def test_low_integrity_error_adds_normal_folder_instruction(self):
        message=startup.startup_error_message(
            RuntimeError('Failed to resolve Python.Runtime.Loader.Initialize'),
            integrity='Low')
        self.assertIn('低完整性',message)
        self.assertIn('桌面',message)

    def test_general_startup_error_preserves_actual_cause(self):
        message=startup.startup_error_message(RuntimeError('找不到网页资源'))
        self.assertIn('找不到网页资源',message)
        self.assertNotIn('受限构建目录',message)
