import ctypes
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

    def test_clr_loader_error_points_to_fresh_extraction(self):
        message=startup.startup_error_message(RuntimeError('Failed to resolve Python.Runtime.Loader.Initialize'))
        self.assertIn('仓库之外',message)
        self.assertIn('_internal',message)
        self.assertNotIn('请确认安装了 Microsoft Edge WebView2',message)
        self.assertIn('Python.Runtime.Loader.Initialize',message)

    def test_general_startup_error_preserves_actual_cause(self):
        message=startup.startup_error_message(RuntimeError('找不到网页资源'))
        self.assertIn('找不到网页资源',message)
        self.assertNotIn('受限构建目录',message)
