import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import support
from core.platform import system


class SystemCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.executable = Path(self.temp.name) / "powercfg.exe"
        self.executable.write_bytes(b"")
        self.path_patch = patch.object(system, "powercfg_path", return_value=self.executable)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)

    def test_arguments_are_a_list_without_shell_and_no_window(self):
        with patch.object(system.subprocess, "run", return_value=SimpleNamespace(
            returncode=0, stdout="ok", stderr=""
        )) as run:
            output = system.powercfg("/changename", support.PLAN_B, '中文 "quoted" & %')
        self.assertEqual("ok", output)
        args, kwargs = run.call_args
        self.assertEqual(
            [str(self.executable), "/changename", support.PLAN_B, '中文 "quoted" & %'],
            args[0],
        )
        self.assertNotIn("shell", kwargs)
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(system.CREATE_NO_WINDOW, kwargs["creationflags"])
        self.assertEqual(15.0, kwargs["timeout"])

    def test_nonzero_exit_and_privilege_hint_are_reported(self):
        with patch.object(system.subprocess, "run", return_value=SimpleNamespace(
            returncode=5, stdout="", stderr="Access is denied"
        )):
            with self.assertRaisesRegex(RuntimeError, "管理员"):
                system.powercfg("/setactive", support.PLAN_B)

    def test_timeout_is_reported_as_unconfirmed(self):
        with patch.object(system.subprocess, "run", side_effect=subprocess.TimeoutExpired(
            "powercfg", 1
        )):
            with self.assertRaisesRegex(system.PowerCfgError, "超时") as caught:
                system.powercfg("/setactive", support.PLAN_B)
            self.assertTrue(caught.exception.unconfirmed)

    def test_nul_argument_is_rejected_before_execution(self):
        with patch.object(system.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "空字符"):
                system.powercfg("/changename", support.PLAN_B, "bad\x00name")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
