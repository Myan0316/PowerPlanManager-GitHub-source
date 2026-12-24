import copy
import json
import unittest
from unittest.mock import Mock

import support
from core.assistant.agent_rule_preview import APP_RULES_INPUT_SCHEMA, MAX_INPUT, preview_app_rules


A, B, C, D, LOCAL_OTHER = (f"00000000-0000-0000-0000-{i:012}" for i in range(1, 6))


def scenario():
    return {
        "schema_version": 1, "initial_plan_id": A, "apps": ["game.exe", "render.exe"],
        "rules": [
            {"apps": [0], "target_plan_id": B, "restore": "previous", "restore_plan_id": None,
             "cooldown_seconds": 3, "condition": {"app_match": "foreground", "power": "ac"}},
            {"apps": [1], "target_plan_id": C, "restore": "plan", "restore_plan_id": D,
             "cooldown_seconds": 5, "condition": {"app_match": "running", "power": "battery"}},
        ],
        "steps": [
            {"at_seconds": 0, "running": [0, 1], "foreground": 0, "supply": "ac"},
            {"at_seconds": 4, "running": [0, 1], "foreground": 1, "supply": "battery"},
            {"at_seconds": 6, "running": [], "foreground": None, "supply": "ac"},
            {"at_seconds": 9, "running": [], "foreground": None, "supply": "ac"},
        ],
    }


def inventory():
    return [{"id": plan, "active": plan == LOCAL_OTHER, "name": "Private local label",
             "path": r"C:\private\unused.exe"}
            for plan in (A, B, C, D, LOCAL_OTHER)]


class AgentRulePreviewTests(unittest.TestCase):
    def test_ordered_handoff_and_first_winner_restore_are_synthetic(self):
        source = inventory()
        before = copy.deepcopy(source)
        read = Mock(return_value=source)
        result = preview_app_rules(json.dumps(scenario()), read)
        read.assert_called_once_with()
        self.assertEqual(source, before)
        self.assertEqual({key: result[key] for key in
                          ("status", "reason", "initial_plan_id", "hypothetical", "read_only", "executed")},
                         {"status": "preview_ready", "reason": None, "initial_plan_id": A,
                          "hypothetical": True, "read_only": True, "executed": False})
        steps = result["steps"]
        self.assertEqual([(step["active_before"], step["active_after"], step["winner"], step["reason"])
                          for step in steps],
                         [(A, B, 0, "first_winner"), (B, C, 1, "handoff"),
                          (C, C, None, "all_apps_exited"), (C, A, None, "restore")])
        self.assertEqual([step["restore_target"] for step in steps], [A] * 4)
        self.assertEqual([step["restore_rule"] for step in steps], [0] * 4)
        self.assertEqual([step["cooldown_seconds"] for step in steps], [3] * 4)
        encoded = json.dumps(result)
        for private in (LOCAL_OTHER, "Private local label", "private", "game.exe", "render.exe"):
            self.assertNotIn(private, encoded)

    def test_foreground_condition_requires_same_app_and_explicit_restore_survives(self):
        request = scenario()
        request["steps"][0]["foreground"] = None  # known other window, not unknown
        request["steps"][-1]["at_seconds"] = 11
        result = preview_app_rules(json.dumps(request), lambda: tuple(inventory()))
        steps = result["steps"]
        self.assertEqual(steps[0]["active_after"], A)
        self.assertEqual(steps[0]["reason"], "no_match")
        self.assertEqual((steps[1]["winner"], steps[1]["restore_basis"], steps[1]["restore_target"]),
                         (1, "explicit", D))
        self.assertEqual((steps[-1]["reason"], steps[-1]["active_after"]), ("restore", D))

    def test_rejects_partial_ambiguous_or_write_like_input_before_any_read(self):
        candidates = (
            lambda data: data.update(schema_version=True),
            lambda data: data.update(enabled=True),
            lambda data: data["rules"][0].update(path=r"C:\game.exe"),
            lambda data: data["rules"][0].update(restore_plan_id=D),
            lambda data: data["rules"][0].update(cooldown_seconds=False),
            lambda data: data["rules"][0].update(apps=[0, 0]),
            lambda data: data["rules"][0].update(apps=[5]),
            lambda data: data["rules"][0]["condition"].update(power="dc"),
            lambda data: data["apps"].__setitem__(0, r"C:\game.exe"),
            lambda data: data["apps"].__setitem__(0, "game.exe\n"),
            lambda data: data["apps"].__setitem__(0, "Render.EXE"),
            lambda data: data["apps"].__setitem__(0, "\u0130.exe"),
            lambda data: data["steps"][0].update(foreground=True),
            lambda data: data["steps"][0].update(running=[1]),
            lambda data: data["steps"][0].pop("supply"),
            lambda data: data["steps"][0].update(supply="unknown"),
            lambda data: data["steps"][0].update(at_seconds=1),
            lambda data: data["steps"][1].update(at_seconds=0),
            lambda data: data["steps"][0].update(manual_plan=D),
        )
        raw_cases = ['{"schema_version":1,"schema_version":1}', 'NaN', '[' * 3000, " " * (MAX_INPUT + 1)]
        for change in candidates:
            data = scenario()
            change(data)
            raw_cases.append(json.dumps(data))
        read = Mock()
        for raw in raw_cases:
            with self.subTest(raw=raw[:75]), self.assertRaises(ValueError):
                preview_app_rules(raw, read)
        read.assert_not_called()

    def test_incomplete_or_ambiguous_inventory_fails_closed_and_does_not_leak(self):
        request = json.dumps(scenario())
        rows = inventory()
        providers = (
            lambda: None, lambda: [*rows, rows[0]], lambda: rows[:-1],
            lambda: [*rows, {"id": "bad", "active": False}],
            Mock(side_effect=PermissionError("private path")),
        )
        for read in providers:
            with self.subTest(read=read):
                result = preview_app_rules(request, read)
                self.assertEqual((result["status"], result["reason"], result["steps"]),
                                 ("blocked", "inventory_unverified", []))
                self.assertNotIn("private", json.dumps(result))
        result = preview_app_rules(request, lambda: [row for row in rows if row["id"] != D])
        self.assertEqual((result["status"], result["reason"], result["steps"]),
                         ("blocked", "plan_not_found", []))

    def test_tool_schema_is_closed_at_every_payload_object(self):
        root = APP_RULES_INPUT_SCHEMA
        rule = root["properties"]["rules"]["items"]
        for item in (root, rule, root["properties"]["steps"]["items"], rule["properties"]["condition"]):
            self.assertFalse(item["additionalProperties"])
        self.assertEqual(root["required"], ["schema_version", "initial_plan_id", "apps", "rules", "steps"])


if __name__ == "__main__":
    unittest.main()
