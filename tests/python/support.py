"""Small shared helpers for the Python migration tests.

No test imports the real powercfg, registry writer or native visibility writer.
Tests patch those boundaries; paths are redirected to a temporary LOCALAPPDATA.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

PLAN_A = "11111111-1111-4111-8111-111111111111"
PLAN_B = "22222222-2222-4222-8222-222222222222"
GROUP = "7516b95f-f776-4464-8c53-06167f40cc99"
RANGE = "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"
ENUM = "309dce9b-bef4-4119-9921-a851fb12f0f4"
SLEEP_GROUP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
SLEEP_AFTER = "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"


def query_output(plan, language="en"):
    ac, dc = plan["ac"], plan["dc"]
    if "sleep" in plan:
        display = query_output({"ac": ac, "dc": dc}, language)
        sleep = query_output(plan["sleep"], language).splitlines(keepends=True)[1:]
        return display + "".join(sleep).replace(GROUP, SLEEP_GROUP).replace(RANGE, SLEEP_AFTER).replace(
            "(Display)", "(Sleep)").replace("(Display timeout)", "(Sleep after)").replace(
            "(显示)", "(睡眠)").replace("(显示超时)", "(睡眠超时)")
    if language == "zh":
        return f"""电源方案 GUID: {PLAN_B}  (测试计划)
  子组 GUID: {GROUP}  (显示)
    电源设置 GUID: {RANGE}  (显示超时)
      最小可能的设置: 0x00000000
      最大可能的设置: 0x00000e10
      可能的设置增量: 0x00000005
      可能的设置单位: 秒
    当前交流电源设置索引: 0x{ac:08x}
    当前直流电源设置索引: 0x{dc:08x}
"""
    return f"""Power Scheme GUID: {PLAN_B}  (Test plan)
  Subgroup GUID: {GROUP}  (Display)
    Power Setting GUID: {RANGE}  (Display timeout)
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0x00000e10
      Possible Setting Increment: 0x00000005
      Possible Setting Unit: Seconds
    Current AC Power Setting Index: 0x{ac:08x}
    Current DC Power Setting Index: 0x{dc:08x}
"""


def make_setting(group=GROUP, setting=RANGE, language="en"):
    return query_output({"ac": 60, "dc": 30}, language)


class MockPowerCfg:
    """A fake powercfg command surface with failure injection."""

    def __init__(self, *, with_idle_sleep=False):
        self.plans = {
            PLAN_A: {"name": "平衡 (默认)", "ac": 60, "dc": 30},
            PLAN_B: {"name": "测试计划", "ac": 60, "dc": 30},
        }
        if with_idle_sleep:
            for row in self.plans.values():
                row["sleep"] = {"ac": 1800, "dc": 900}
        self.active = PLAN_A
        self.calls = []
        self.fail_export = False
        self.empty_export = False
        self.fail_delete = False
        self.fail_duplicate = False
        self.fail_rename = False
        self.silent_rename = False
        self.fail_import = False
        self.malformed_list = False
        self.conflict_after_export = False
        self.rename_after_export = False
        self.activate_after_export = False
        self.fail_ac = False
        self.fail_dc = False
        self.external_ac_on_dc_failure = False
        self.silent_ac = False
        self.silent_dc = False
        self._ac_writes = 0
        self._dc_writes = 0

    def native_plan_name(self, plan_id):
        """Independent Unicode name boundary; never call the real Windows API."""
        return self.plans[plan_id]["name"]

    def __call__(self, *arguments, **options):
        arguments = tuple(str(argument) for argument in arguments)
        self.calls.append(arguments)
        verb = arguments[0].lower()
        if verb == "/list":
            if self.malformed_list:
                return "no parseable plans"
            lines = []
            for plan_id in sorted(self.plans):
                plan = self.plans[plan_id]
                mark = " *" if plan_id == self.active else ""
                lines.append(f"Power Scheme GUID: {plan_id}  ({plan['name']}){mark}")
            return "\r\n".join(lines)
        if verb == "/getactivescheme":
            plan = self.plans[self.active]
            return f"Power Scheme GUID: {self.active} ({plan['name']})"
        if verb in ("/query", "/qh"):
            plan_id = arguments[1]
            if plan_id not in self.plans:
                raise RuntimeError("MOCK: plan not found")
            return query_output(
                self.plans[plan_id], options.get("language", "en")
            )
        if verb == "/setactive":
            self.active = arguments[1]
            return ""
        if verb == "/duplicatescheme":
            if self.fail_duplicate:
                raise RuntimeError("MOCK: access denied duplicate.")
            source_id, new_id = arguments[1], arguments[2]
            if new_id in self.plans:
                raise RuntimeError("MOCK: duplicate would overwrite.")
            source = self.plans[source_id]
            self.plans[new_id] = {"name": source["name"], "ac": source["ac"], "dc": source["dc"]}
            if "sleep" in source:
                self.plans[new_id]["sleep"] = source["sleep"].copy()
            return f"Power Scheme GUID: {new_id}"
        if verb == "/changename":
            if self.fail_rename:
                raise RuntimeError("MOCK: access denied rename.")
            if not self.silent_rename:
                self.plans[arguments[1]]["name"] = arguments[2]
            return ""
        if verb == "/export":
            if self.fail_export:
                raise RuntimeError("MOCK: export failed.")
            if not self.empty_export:
                Path(arguments[1]).write_text(
                    json.dumps(self.plans[arguments[2]]), encoding="utf-8"
                )
            if self.conflict_after_export:
                self.plans[arguments[2]]["ac"] = 155
            if self.rename_after_export:
                self.plans[arguments[2]]["name"] = "externally changed"
            if self.activate_after_export:
                self.active = arguments[2]
            return ""
        if verb == "/import":
            if self.fail_import:
                raise RuntimeError("MOCK: invalid power file.")
            new_id = arguments[2]
            if new_id in self.plans:
                raise RuntimeError("MOCK: import would overwrite.")
            source = json.loads(Path(arguments[1]).read_text(encoding="utf-8"))
            self.plans[new_id] = {
                "name": source["name"], "ac": source["ac"], "dc": source["dc"]
            }
            return ""
        if verb == "/delete":
            if self.fail_delete:
                raise RuntimeError("MOCK: delete failed.")
            if arguments[1] == self.active:
                raise RuntimeError("MOCK: attempted to delete active plan.")
            self.plans.pop(arguments[1], None)
            return ""
        if verb == "/setacvalueindex":
            self._ac_writes += 1
            if self.fail_ac:
                self.fail_ac = False
                raise RuntimeError("MOCK: AC write failed.")
            if self.silent_ac:
                return ""
            target = self.plans[arguments[1]]
            (target["sleep"] if arguments[3] == SLEEP_AFTER else target)["ac"] = int(arguments[4])
            return ""
        if verb == "/setdcvalueindex":
            self._dc_writes += 1
            if self.fail_dc or self.external_ac_on_dc_failure:
                if self.external_ac_on_dc_failure:
                    self.plans[arguments[1]]["ac"] = 155
                self.fail_dc = False
                self.external_ac_on_dc_failure = False
                raise RuntimeError("MOCK: DC write failed.")
            if self.silent_dc:
                return ""
            target = self.plans[arguments[1]]
            (target["sleep"] if arguments[3] == SLEEP_AFTER else target)["dc"] = int(arguments[4])
            return ""
        raise RuntimeError(f"MOCK rejects unsupported command: {' '.join(arguments)}")

    def verbs(self):
        return [arguments[0].lower() for arguments in self.calls]

    def writes(self):
        write_verbs = {
            "/setactive", "/changename", "/duplicatescheme", "/import",
            "/delete", "/setacvalueindex", "/setdcvalueindex",
        }
        return [arguments for arguments in self.calls if arguments[0].lower() in write_verbs]
