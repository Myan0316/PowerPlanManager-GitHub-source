"""The desktop may save a group draft but cannot write processes by basename."""
import ctypes
import unittest
from unittest.mock import patch

import support
from core.scheduling import process_metrics

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app.api import PlanApi


class ProcessGroupWriteGuardTests(unittest.TestCase):
    def test_legacy_bridge_cannot_open_targets_in_either_mode(self):
        api = object.__new__(PlanApi)
        with patch.object(ctypes, "WinDLL", side_effect=AssertionError("native access")) as native:
            self.assertEqual(api.get_process_group_write_capabilities(), {
                "affinity": "read_only",
                "cpuset": "read_only",
                "reason": "instance_confirmation_required",
            })
            for mode in ("affinity", "cpuset", "unknown"):
                with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, "不能按文件名修改进程"):
                    api.apply_process_group_rules([{
                        "name": "same.exe", "processors": [0, 3], "mode": mode, "priority": "high",
                    }])
            native.assert_not_called()
        self.assertFalse(hasattr(process_metrics, "apply_process_rules"))
