import base64
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch, MagicMock
import support
from core.power import backup_export
from core.platform import elevation, elevation_server
from core.power import plans
from core.platform import system


class BackupExportTests(unittest.TestCase):
    def test_data_roundtrip_and_invalid_bounds(self):
        data=b'test backup'*100
        self.assertEqual(data,backup_export.decode_data({'Data':base64.b64encode(zlib.compress(data)).decode()}))
        for value in ['', '!!!', base64.b64encode(zlib.compress(b'short')).decode(), base64.b64encode(zlib.compress(data)+b'extra').decode(), 'A'*60000]:
            with self.subTest(value=value[:12]), self.assertRaises((ValueError,zlib.error)):
                backup_export.decode_data({'Data':value})
        with patch.object(backup_export.paths,'MAX_PLAN_FILE',32), self.assertRaises(ValueError):
            backup_export.decode_data({'Data':base64.b64encode(zlib.compress(data)).decode()})

    def test_export_binding_rejects_paths_and_other_plans(self):
        config=elevation.SessionConfig(operation='export',plan_id=support.PLAN_A)
        for payload in [{'PlanId':support.PLAN_B},{'PlanId':support.PLAN_A,'Path':'C:/Windows/anything'}]:
            with self.assertRaises(elevation.PrimitiveDenied):
                elevation_server.execute_local(config,'export',payload)
        with self.assertRaises(elevation.PrimitiveDenied):
            elevation_server.execute_local(config,'delete',{'PlanId':support.PLAN_A,'ExpectedName':'name'})

    def test_privilege_fallback_publishes_in_caller_and_preserves_destination_on_cancel(self):
        data=b'export-data'*100
        client=MagicMock();client.__enter__.return_value=client
        client.request.return_value={'Data':base64.b64encode(zlib.compress(data)).decode()}
        def denied(*args):
            Path(args[1]).write_bytes(b'')
            raise system.PowerCfgError('denied',access_denied=True)
        with tempfile.TemporaryDirectory() as directory, patch.object(plans,'get_managed_plan',return_value={'id':support.PLAN_A}), patch.object(system,'powercfg',side_effect=denied), patch.object(elevation,'is_process_elevated',return_value=False), patch.object(elevation,'ElevationClient',return_value=client):
            target=Path(directory)/'备份.pow'
            plans.export_plan(support.PLAN_A,str(target))
            self.assertEqual(data,target.read_bytes())
            client.request.assert_called_once_with('export',{'PlanId':support.PLAN_A})
            client.request.side_effect=elevation.ElevationCancelled('cancelled')
            with self.assertRaises(elevation.ElevationCancelled):
                plans.export_plan(support.PLAN_A,str(target),overwrite=True)
            self.assertEqual(data,target.read_bytes())
            self.assertEqual([target],list(Path(directory).iterdir()))

    def test_no_escalation_for_policy_timeout_or_already_elevated(self):
        for elevated,error in [(False,system.PowerCfgError('policy',policy_denied=True,access_denied=True)),(False,system.PowerCfgError('timeout',unconfirmed=True,access_denied=True)),(True,system.PowerCfgError('denied',access_denied=True))]:
            with tempfile.TemporaryDirectory() as directory, patch.object(plans,'get_managed_plan',return_value={'id':support.PLAN_A}), patch.object(system,'powercfg',side_effect=error), patch.object(elevation,'is_process_elevated',return_value=elevated), patch.object(elevation,'ElevationClient') as client:
                with self.assertRaises(system.PowerCfgError): plans.export_plan(support.PLAN_A,str(Path(directory)/'x.pow'))
                client.assert_not_called()

if __name__=='__main__': unittest.main()
