import threading
import unittest
from unittest.mock import Mock, patch
import support
from core.platform import elevation

class RequestDeadlineTests(unittest.TestCase):
    def test_deadline_remains_active_while_waiting_for_response(self):
        client = elevation.ElevationClient(elevation.SessionConfig(
            operation='activate', plan_id=support.PLAN_A), request_timeout=.03)
        client._started = True
        client._pipe = 1
        stopped = threading.Event()
        client._process = Mock()
        client._process.terminate.side_effect = stopped.set
        def blocked_read(handle):
            if not stopped.wait(1):
                self.fail('response wait lost its deadline')
            raise elevation.PipeClosed()
        with patch.object(elevation, 'write_frame'), patch.object(elevation, 'read_frame', side_effect=blocked_read):
            with self.assertRaises(elevation.ElevationExecutionTimeout) as result:
                client.request('setactive', {})
        self.assertTrue(result.exception.unconfirmed)
        self.assertIsNone(client._timer)

    def test_powercfg_timeout_reaches_unknown_state_guard(self):
        from core.platform import elevation_server, system
        from desktop.app.api import PlanApi
        api=PlanApi()
        with patch.object(system, 'powercfg', side_effect=system.PowerCfgError('timeout', unconfirmed=True)):
            with self.assertRaises(elevation.PrimitiveDenied) as caught:
                elevation_server._run_powercfg('/setactive',support.PLAN_A)
        self.assertTrue(caught.exception.unconfirmed)
        from core.platform.privileged import _translate
        api._note_error(_translate(caught.exception,False), {'kind': 'active'})
        self.assertEqual({'kind': 'active'}, api._pending_recovery)
        with self.assertRaisesRegex(RuntimeError,'结果未确认'):
            api._require_known_state()

    def test_token_open_failure_closes_process_handle_once(self):
        with patch.object(elevation._kernel32,'OpenProcess',return_value=123),              patch.object(elevation._advapi32,'OpenProcessToken',return_value=False),              patch.object(elevation._kernel32,'CloseHandle') as close:
            with self.assertRaises(elevation.ElevationError):
                elevation._token_handle(456)
        close.assert_called_once_with(123)

    def test_windowed_helper_rejects_bad_arguments_without_console_streams(self):
        import sys
        from desktop.helper import main
        with patch.object(sys,'stdout',None), patch.object(sys,'stderr',None):
            result=main(['--elevation-helper','--unknown-option'])
        self.assertEqual(2,result)
