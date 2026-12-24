"""Time the unchanged per-item save path with 30 synthetic settings and no real powercfg."""
from collections import Counter
import json
import os
import tempfile
from time import perf_counter
from unittest.mock import patch

import support
from core.platform import elevation
from core.power import power_plans, settings
from core.platform import system


class SimulatedPlan(support.MockPowerCfg):
    def __init__(self):
        super().__init__()
        self.items = {f"00000000-0000-4000-8000-{i:012d}": {"ac": 60, "dc": 30}
                      for i in range(30)}
        self.elapsed = Counter()

    def __call__(self, *args, **kwargs):
        verb = args[0].lower()
        start = perf_counter()
        try:
            if verb in ("/query", "/qh"):
                self.calls.append(args)
                return "".join(support.query_output(item).replace(support.RANGE, guid)
                               for guid, item in self.items.items())
            if verb == "/setacvalueindex":
                self.calls.append(args)
                self.items[args[3]]["ac"] = int(args[4])
                return ""
            return super().__call__(*args, **kwargs)
        finally:
            self.elapsed[verb] += perf_counter() - start


def measure(count):
    fake = SimulatedPlan()
    fake.active = support.PLAN_B
    with tempfile.TemporaryDirectory() as profile, patch.dict(os.environ, LOCALAPPDATA=profile), \
            patch.object(system, "powercfg", fake), \
            patch.object(power_plans, "_read_plan_name", fake.native_plan_name), \
            patch.object(power_plans, "read_timeouts", return_value={}), \
            patch.object(elevation.ElevationClient, "start", side_effect=AssertionError("No UAC")):
        drafts = settings.snapshot(fake.active)["Settings"][:count]
        fake.calls.clear()
        fake.elapsed.clear()
        start = perf_counter()
        for item in drafts:
            result = settings.save_setting(fake.active, item, 120, 30)
            if not result["Changed"] or fake.items[item["SettingId"]] != {"ac": 120, "dc": 30}:
                raise AssertionError("Unexpected simulated save result")
        elapsed = perf_counter() - start
        calls = Counter(fake.verbs())
        return {"simulated": True, "items": count, "after_confirmation_ms": round(elapsed * 1000, 2),
                "command_counts": calls, "uac": 0, "mock_command_ms": {
                    name: round(value * 1000, 2) for name, value in fake.elapsed.items()}}


if __name__ == "__main__":
    print(json.dumps([measure(count) for count in (1, 10, 30)], indent=2))
