"""Fixed contract and offline checks for the portable setting explanations."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

SRC = Path(__file__).resolve().parents[3] / "src"
sys.path.insert(0, str(SRC))

from core.power.read_power_settings import CATALOG
from core.assistant.setting_explanation import UnsupportedSettingError, explain_setting, list_setting_explanations
from query_cli import execute


CPU = "54533251-82be-4824-96c1-47b60b740d00"
DISPLAY = ("7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e")
SLEEP = ("238c9fa8-0aad-41ed-83f4-97be242c8f20", "29f6c1db-86da-48c5-9fdb-f2b67b1f44da")
USB = ("2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226")
MIN_CPU = (CPU, "893dee8e-2bef-41e0-89c6-b55d0929964c")
MAX_CPU = (CPU, "bc5038f7-23e0-4960-96da-33abaf5935ec")
EPP = (CPU, "36687f9e-e3a5-4dbf-b1dc-15eb381c6863")


class SettingExplanationTests(unittest.TestCase):
    def test_fixed_whitelist_matches_the_projection_without_returning_live_fields(self):
        expected = {
            MIN_CPU: "最小处理器状态", MAX_CPU: "最大处理器状态",
            DISPLAY: "关闭显示器", SLEEP: "进入睡眠", USB: "USB 选择性暂停",
        }
        self.assertEqual(set(CATALOG), set(expected))
        for pair, label in expected.items():
            with self.subTest(label=label):
                result = explain_setting(*(part.upper() for part in pair))
                self.assertEqual((result["group_id"], result["setting_id"]), pair)
                self.assertEqual(result["name"], label)
                self.assertEqual(result["meaning"], CATALOG[pair][1])
                self.assertIn("不代表本机支持", result["limitation"])
                self.assertTrue(result["source_url"].startswith("https://learn.microsoft.com/"))
                self.assertTrue(result["guidance"])
                self.assertTrue(result["tradeoff"])
                self.assertEqual(json.loads(json.dumps(result)), result)
                self.assertFalse({"ac_value", "dc_value", "writable", "allowed_values"} & result.keys())

    def test_cpu_percentage_is_nominal_not_observed_or_a_boost_guarantee(self):
        for pair in (MIN_CPU, MAX_CPU):
            with self.subTest(pair=pair):
                result = explain_setting(*pair)
                self.assertEqual(result["unit"], "%")
                self.assertEqual(result["nominal_domain"], {"kind": "integer_range", "minimum": 0, "maximum": 100})
        self.assertIn("不是 CPU 使用率", explain_setting(*MIN_CPU)["tradeoff"])
        self.assertIn("拖慢编译", explain_setting(*MAX_CPU)["tradeoff"])
        self.assertIn("不要用固定百分比", explain_setting(*MAX_CPU)["guidance"])

    def test_timer_domains_are_seconds_and_zeros_have_different_scopes(self):
        for pair in (DISPLAY, SLEEP):
            with self.subTest(pair=pair):
                result = explain_setting(*pair)
                self.assertEqual(result["unit"], "s")
                self.assertEqual(result["nominal_domain"], {"kind": "integer_range", "minimum": 0, "maximum": None})
        self.assertIn("不自动熄屏", explain_setting(*DISPLAY)["meaning"])
        self.assertIn("只关闭此空闲计时", explain_setting(*SLEEP)["meaning"])
        self.assertIn("合盖", explain_setting(*SLEEP)["guidance"])

    def test_epp_is_static_explanation_only_and_shared_with_opt_in_cli(self):
        self.assertNotIn(EPP, CATALOG)
        with self.assertRaises(UnsupportedSettingError):
            explain_setting(DISPLAY[0], EPP[1])
        result = explain_setting(*EPP)
        self.assertIn(result, list_setting_explanations())
        self.assertEqual(result["unit"], "%")
        self.assertEqual(result["nominal_domain"], {"kind": "integer_range", "minimum": 0, "maximum": 100})
        self.assertIn("0% 偏向性能，100% 偏向节能", result["meaning"])
        self.assertIn("不是硬件寄存器", result["meaning"])
        self.assertIn("插电（AC）和使用电池（DC）", result["tradeoff"])
        self.assertIn("可能覆盖计划", result["tradeoff"])
        self.assertIn("读不到就是未知", result["guidance"])
        self.assertIn("不要用 EPP 推断实际频率、温度或游戏帧率", result["guidance"])
        self.assertEqual(result["source_url"], "https://learn.microsoft.com/en-us/windows-hardware/"
                         "customize/power-settings/options-for-perf-state-engine-perfenergypreference")
        self.assertFalse({"ac_value", "dc_value", "writable", "allowed_values"} & result.keys())
        args = ["explain_setting", *EPP]
        self.assertEqual(execute(args, allowed=lambda: False)[0], 3)
        self.assertEqual(execute(args, allowed=lambda: True),
                         (0, {"query": "explain_setting", "result": result}))

    def test_enum_and_response_mutation_is_local_to_the_caller(self):
        result = explain_setting(*USB)
        self.assertIsNone(result["unit"])
        expected = {"kind": "enum", "choices": [{"value": 0, "label": "禁用"}, {"value": 1, "label": "启用"}]}
        self.assertEqual(result["nominal_domain"], expected)
        self.assertIn("不保证解决断连", result["tradeoff"])
        result["nominal_domain"]["choices"][0]["label"] = "不可信内容"
        self.assertEqual(explain_setting(*USB)["nominal_domain"], expected)

    def test_unknown_and_cross_group_guids_are_refused(self):
        unknown = "a12a12ab-1234-4a1b-9b20-abcdefabcd01"
        for pair in ((CPU, unknown), (unknown, MIN_CPU[1]), (CPU, USB[1]), (unknown, unknown)):
            with self.subTest(pair=pair), self.assertRaisesRegex(UnsupportedSettingError, "白名单") as error:
                explain_setting(*pair)
            self.assertNotIn(unknown, str(error.exception))

    def test_invalid_identifiers_do_not_leak_input(self):
        snippet = "私有路径或任意输入"
        for bad in (snippet, None, True, "", "00000000-0000-0000-0000-000000000000", CPU + "\n"):
            for pair in ((bad, MIN_CPU[1]), (CPU, bad)):
                with self.subTest(pair=pair), self.assertRaisesRegex(ValueError, "GUID 无效") as error:
                    explain_setting(*pair)
                self.assertNotIsInstance(error.exception, UnsupportedSettingError)
                self.assertNotIn(snippet, str(error.exception))

    def test_standalone_import_needs_no_system_or_process_backend(self):
        script = """
import sys
class EnforcePureImports:
    def find_spec(self, name, path=None, target=None):
        trusted = {"core.assistant", "core.power", "core.common",
                   "core.assistant.setting_explanation", "core.power.read_power_settings", "core.common.validation"}
        if name.startswith("core.") and name not in trusted:
            raise AssertionError("Unexpected core backend: " + name)
        if name.split(".")[0] in {"ctypes", "subprocess", "winreg", "socket", "desktop"}:
            raise AssertionError("Unexpected native, process or network backend: " + name)
sys.meta_path.insert(0, EnforcePureImports())
sys.path.insert(0, sys.argv[1])
from core.assistant.setting_explanation import explain_setting
assert explain_setting(sys.argv[2], sys.argv[3])["unit"] == "%"
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", script, str(SRC), *MIN_CPU],
                       check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
