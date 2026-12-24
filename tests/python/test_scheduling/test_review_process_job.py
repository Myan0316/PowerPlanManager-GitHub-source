"""Helper expiry must not leave an already-started system command running."""

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import support
from core.platform import elevation, elevation_server
from core.scheduling import process_job


class ProcessJobTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.CreateJobObjectW.return_value = 123
        self.api.SetInformationJobObject.return_value = 1
        self.api.AssignProcessToJobObject.return_value = 1
        self.api.GetCurrentProcess.return_value = -1
        self.enterContext(patch.object(process_job, "_kernel32", return_value=self.api))
        self.enterContext(patch.object(process_job, "_helper_job", None))
        self.enterContext(patch.object(ctypes, "get_last_error", return_value=5, create=True))

    def test_job_is_private_non_inheritable_and_owned_until_process_exit(self):
        def limits(handle, kind, pointer, size):
            self.assertEqual(123, handle)
            self.assertEqual(9, kind)
            data = ctypes.cast(pointer, ctypes.POINTER(process_job._ExtendedLimitInformation)).contents
            self.assertEqual(0x2000, data.BasicLimitInformation.LimitFlags)
            self.assertEqual(ctypes.sizeof(data), size)
            return 1

        self.api.SetInformationJobObject.side_effect = limits
        process_job.contain_current_process()
        process_job.contain_current_process()
        self.api.CreateJobObjectW.assert_called_once_with(None, None)
        self.api.AssignProcessToJobObject.assert_called_once_with(123, -1)
        self.api.CloseHandle.assert_not_called()
        self.assertEqual(123, process_job._helper_job)

    def test_setup_failure_closes_only_unassigned_job_and_does_not_continue(self):
        for method, message in (("CreateJobObjectW", "创建"),
                                ("SetInformationJobObject", "设置"),
                                ("AssignProcessToJobObject", "约束")):
            with self.subTest(method=method):
                self.api.reset_mock()
                self.api.CreateJobObjectW.return_value = 123
                self.api.SetInformationJobObject.return_value = 1
                self.api.AssignProcessToJobObject.return_value = 1
                getattr(self.api, method).return_value = 0
                with self.assertRaisesRegex(RuntimeError, message):
                    process_job.contain_current_process()
                self.assertIsNone(process_job._helper_job)
                if method == "CreateJobObjectW":
                    self.api.CloseHandle.assert_not_called()
                else:
                    self.api.CloseHandle.assert_called_once_with(123)
                if method != "AssignProcessToJobObject":
                    self.api.AssignProcessToJobObject.assert_not_called()

    def test_x64_extended_limit_structure_has_windows_abi(self):
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            self.skipTest("The portable release targets Windows x64.")
        self.assertEqual(64, ctypes.sizeof(process_job._BasicLimitInformation))
        self.assertEqual(48, ctypes.sizeof(process_job._IoCounters))
        self.assertEqual(144, ctypes.sizeof(process_job._ExtendedLimitInformation))
        self.assertEqual(64, process_job._ExtendedLimitInformation.IoInfo.offset)
        self.assertEqual(112, process_job._ExtendedLimitInformation.ProcessMemoryLimit.offset)


class HelperContainmentEntryTests(unittest.TestCase):
    def test_containment_precedes_serving_and_preserves_existing_checks(self):
        order = []
        config = object()
        with patch.object(elevation_server, "parse_helper_args", return_value=config) as parse, \
                patch.object(elevation, "is_process_elevated", return_value=True), \
                patch.object(process_job, "contain_current_process", side_effect=lambda: order.append("job")), \
                patch.object(elevation_server, "serve", side_effect=lambda *a, **k: order.append("serve") or 0) as serve:
            self.assertEqual(0, elevation_server.main(["bound-helper-arguments"]))
        parse.assert_called_once_with(["bound-helper-arguments"])
        serve.assert_called_once_with(config, self_terminate_on_expiry=True)
        self.assertEqual(["job", "serve"], order)

    def test_job_failure_stops_before_pipe_or_commands(self):
        with patch.object(elevation_server, "parse_helper_args", return_value=object()), \
                patch.object(elevation, "is_process_elevated", return_value=True), \
                patch.object(process_job, "contain_current_process", side_effect=RuntimeError("job refused")), \
                patch.object(elevation_server, "serve") as serve, \
                patch.object(elevation_server, "_error") as error:
            self.assertEqual(3, elevation_server.main([]))
        serve.assert_not_called()
        self.assertIn("未执行写入", error.call_args.args[0])

    def test_non_elevated_entry_does_not_join_a_job(self):
        with patch.object(elevation_server, "parse_helper_args", return_value=object()), \
                patch.object(elevation, "is_process_elevated", return_value=False), \
                patch.object(process_job, "contain_current_process") as contain, \
                patch.object(elevation_server, "serve") as serve, \
                patch.object(elevation_server, "_error"):
            self.assertEqual(4, elevation_server.main([]))
        contain.assert_not_called()
        serve.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Requires native Windows Job Objects; no power settings are changed.")
class NativeHelperChildLifetimeTests(unittest.TestCase):
    CHILD = """
from pathlib import Path
import os, sys, time
root = Path(sys.argv[1])
(root / 'child-pid-pending').write_text(str(os.getpid()))
(root / 'child-pid-pending').replace(root / 'child-pid')
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    if (root / 'release').is_file():
        (root / 'late-write').write_text('should never be written')
        break
    time.sleep(.01)
"""

    HELPER = """
import ctypes, json, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from core.platform import system
from core.scheduling import process_job
process_job.contain_current_process()
kernel32 = process_job._kernel32()
kernel32.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
kernel32.GetHandleInformation.restype = ctypes.c_int32
flags = ctypes.c_uint32()
if not kernel32.GetHandleInformation(process_job._helper_job, ctypes.byref(flags)):
    raise ctypes.WinError(ctypes.get_last_error())
root = Path(sys.argv[2])
(root / 'job-info').write_text(json.dumps({'inheritable': bool(flags.value & 1)}))
with patch.object(system, 'powercfg_path', return_value=Path(sys.executable)):
    system.powercfg('-c', sys.argv[3], str(root))
"""

    def test_force_killing_helper_also_ends_waiting_child_without_late_write(self):
        with tempfile.TemporaryDirectory(prefix="ppm-job-test-") as temp:
            root = Path(temp)
            owner = subprocess.Popen(
                [sys.executable, "-c", self.HELPER, str(support.SRC), temp, self.CHILD],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            child_handle = None
            try:
                deadline = time.monotonic() + 10
                while not (root / "child-pid").is_file() and time.monotonic() < deadline:
                    if owner.poll() is not None:
                        self.fail("Contained helper exited before its child started: " + owner.stderr.read().decode(errors="replace"))
                    time.sleep(.01)
                self.assertTrue((root / "child-pid").is_file(), "Marker child did not start")
                self.assertFalse(json.loads((root / "job-info").read_text())["inheritable"])
                child_pid = int((root / "child-pid").read_text())
                # Keep an owned process handle, so no PID reuse can affect
                # either the termination assertion or failure cleanup.
                child_handle = elevation._kernel32.OpenProcess(0x00100001, False, child_pid)
                self.assertTrue(child_handle)
                owner.kill()
                owner.wait(timeout=5)
                self.assertEqual(0, elevation._kernel32.WaitForSingleObject(child_handle, 5000),
                                 "The system-command child survived helper termination")
                (root / "release").write_text("refresh has finished")
                self.assertFalse((root / "late-write").exists())
            finally:
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=5)
                if child_handle:
                    if elevation._kernel32.WaitForSingleObject(child_handle, 0) != 0:
                        elevation._kernel32.TerminateProcess(child_handle, 1)
                        elevation._kernel32.WaitForSingleObject(child_handle, 5000)
                    elevation._kernel32.CloseHandle(child_handle)
                owner.stderr.close()

    def test_normal_helper_exit_can_deliver_its_result(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); "
                  "from core.scheduling.process_job import contain_current_process; "
                  "contain_current_process(); print('response delivered', flush=True)")
        result = subprocess.run([sys.executable, "-c", script, str(support.SRC)],
                                capture_output=True, text=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("response delivered", result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
