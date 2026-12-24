"""Check the actual source entry and an injected query without changing settings."""

from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

SRC = Path(__file__).resolve().parents[3] / "src"
sys.path.insert(0, str(SRC))

import query_cli
from core.common.app_settings import defaults, validate_settings


class QueryCliTests(unittest.TestCase):
    def test_default_and_legacy_configuration_remain_off(self):
        self.assertIs(defaults()["ExternalReadOnly"], False)
        self.assertIs(validate_settings({})["ExternalReadOnly"], False)
        self.assertIs(validate_settings({"ExternalReadOnly": True})["ExternalReadOnly"], True)
        for value in ("true", 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_settings({"ExternalReadOnly": value})

    def test_actual_entry_only_honors_explicit_true_and_does_not_write(self):
        with TemporaryDirectory() as temp:
            settings = Path(temp) / "PowerPlanManager" / "settings.json"
            env = dict(os.environ, LOCALAPPDATA=temp)

            def call():
                result = subprocess.run(
                    [sys.executable, str(SRC / "query_cli.py"), "get_capabilities"],
                    env=env, text=True, capture_output=True, timeout=15, check=False)
                self.assertEqual(result.stderr, "")
                return result.returncode, json.loads(result.stdout)

            self.assertEqual(call(), (3, {"status": "denied", "reason": "external_read_not_enabled"}))
            self.assertEqual(list(Path(temp).iterdir()), [])
            settings.parent.mkdir()
            for raw, expected in [('{"ExternalReadOnly":"true"}', 3),
                                  ('{"ExternalReadOnly":true,"ExternalReadOnly":true}', 3),
                                  ('{"ExternalReadOnly":true}', 0),
                                  ('{"ExternalReadOnly":false}', 3)]:
                settings.write_text(raw, encoding="utf-8")
                code, data = call()
                self.assertEqual(code, expected)
                if code == 0:
                    self.assertEqual(data["result"]["external_access"], "read_only")
                self.assertEqual(settings.read_text(encoding="utf-8"), raw)
                self.assertEqual(list(settings.parent.iterdir()), [settings])

    def test_unknown_and_extra_arguments_never_reach_permission_or_providers(self):
        allowed = Mock()
        provider = Mock()
        for args in ([], ["activate"], ["get_power_state", "--enable"], ["get_cpu_topology", "{}"],
                     ["get_capabilities", "--elevation-helper"]):
            self.assertEqual(query_cli.execute(args, allowed=allowed, make_queries=provider)[0], 2)
        allowed.assert_not_called()
        provider.assert_not_called()

    def test_revoke_during_read_discards_result(self):
        consent = Mock(side_effect=[True, False])
        provider = Mock()
        provider.return_value.get_power_state.return_value = {"active_plan_id": "restricted"}
        code, data = query_cli.execute(["get_power_state"], allowed=consent, make_queries=provider)
        self.assertEqual(code, 3)
        self.assertNotIn("active_plan_id", data)
        provider.return_value.get_power_state.assert_called_once_with()
        provider.return_value.get_sensor_snapshot.assert_not_called()

    def test_topology_rechecks_permission_after_dispatch_and_discards_snapshot(self):
        provider = Mock()
        denied = (3, {"status": "denied", "reason": "external_read_not_enabled"})
        self.assertEqual(query_cli.execute(["get_cpu_topology"], allowed=lambda: False,
                                           make_queries=provider), denied)
        provider.assert_not_called()
        provider.return_value.get_cpu_topology.return_value = {"cores": [{"core_index": 1}]}
        self.assertEqual(query_cli.execute(["get_cpu_topology"], allowed=Mock(side_effect=[True, False]),
                                           make_queries=provider), denied)
        provider.return_value.get_cpu_topology.assert_called_once_with()

    def test_actual_topology_entry_is_opt_in_and_returns_the_shared_schema(self):
        with TemporaryDirectory() as temp:
            settings = Path(temp) / "PowerPlanManager" / "settings.json"

            def call(*suffix):
                result = subprocess.run([sys.executable, str(SRC / "query_cli.py"), "get_cpu_topology", *suffix],
                                        env=dict(os.environ, LOCALAPPDATA=temp), text=True,
                                        capture_output=True, timeout=15, check=False)
                self.assertEqual(result.stderr, "")
                return result.returncode, json.loads(result.stdout)

            self.assertEqual(call(), (3, {"status": "denied", "reason": "external_read_not_enabled"}))
            self.assertEqual(list(Path(temp).iterdir()), [])
            settings.parent.mkdir()
            consent = '{"ExternalReadOnly":true}'
            settings.write_text(consent, encoding="utf-8")
            self.assertEqual(call("{}"), (2, {"status": "error", "reason": "unknown_query_or_arguments"}))
            code, data = call()
            self.assertEqual((code, data["query"]), (0, "get_cpu_topology"))
            snapshot = data["result"]
            self.assertEqual(snapshot["schema_version"], 1)
            self.assertEqual(snapshot["source"], "windows.get_logical_processor_information_ex")
            self.assertEqual(snapshot["ccd"], {"status": "unknown", "reason": "not_proven"})
            self.assertEqual(snapshot["core_type"], {"status": "unknown", "reason": "not_proven"})
            if os.name != "nt":
                self.assertEqual((snapshot["status"], snapshot["reason"]), ("unavailable", "unsupported_platform"))
                self.assertIsNone(snapshot["physical_core_count"])
                self.assertIsNone(snapshot["logical_processor_count"])
                self.assertEqual(snapshot["groups"], [])
                self.assertEqual(snapshot["cores"], [])
            self.assertEqual(settings.read_text(encoding="utf-8"), consent)
            self.assertEqual(list(settings.parent.iterdir()), [settings])

    def test_explicit_base_never_bypasses_permission_or_dispatches_invalid_input(self):
        base = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
        provider = Mock()
        provider.return_value.list_power_settings.return_value = {"scope": "selected_plan_allowlist"}
        code, _ = query_cli.execute(["list_power_settings", base], allowed=lambda: False, make_queries=provider)
        self.assertEqual(code, 3)
        code, result = query_cli.execute(["list_power_settings", "/setactive"],
                                         allowed=lambda: True, make_queries=provider)
        self.assertEqual((code, result["reason"]), (2, "invalid_plan_id"))
        provider.assert_not_called()
        code, result = query_cli.execute(["list_power_settings", base],
                                         allowed=lambda: True, make_queries=provider)
        self.assertEqual((code, result["result"]["scope"]), (0, "selected_plan_allowlist"))
        provider.return_value.list_power_settings.assert_called_once_with(base.lower())

    def test_plan_review_obeys_same_permission_and_only_dispatches_optional_guid(self):
        provider = Mock()
        base = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
        self.assertEqual(query_cli.execute(["review_plan"], allowed=lambda: False, make_queries=provider)[0], 3)
        self.assertEqual(query_cli.execute(["review_plan", "--confirmed"],
                                           allowed=lambda: True, make_queries=provider)[0], 2)
        provider.assert_not_called()
        code, _ = query_cli.execute(["review_plan", base], allowed=lambda: True, make_queries=provider)
        self.assertEqual(code, 0)
        provider.return_value.review_plan.assert_called_once_with(base.lower())

    def test_static_explanation_checks_consent_twice_and_never_opens_providers(self):
        provider = Mock()
        arguments = ["explain_setting", "54533251-82BE-4824-96C1-47B60B740D00",
                     "BC5038F7-23E0-4960-96DA-33ABAF5935EC"]
        self.assertEqual(query_cli.execute(arguments, allowed=lambda: False, make_queries=provider)[0], 3)
        self.assertEqual(query_cli.execute(arguments, allowed=Mock(side_effect=[True, False]),
                                           make_queries=provider)[0], 3)
        code, result = query_cli.execute(arguments, allowed=lambda: True, make_queries=provider)
        self.assertEqual((code, result["result"]["name"]), (0, "最大处理器状态"))
        self.assertNotIn("ac_value", result["result"])
        for suffix, reason in ((arguments[1:2], "unknown_query_or_arguments"),
                               ([arguments[1], "--confirmed"], "invalid_setting_id"),
                               ([arguments[2], arguments[2]], "unsupported_setting")):
            with self.subTest(reason=reason):
                code, reply = query_cli.execute([arguments[0], *suffix], allowed=lambda: True,
                                                 make_queries=provider)
                self.assertEqual((code, reply["reason"]), (2, reason))
        provider.assert_not_called()

    def test_help_has_machine_readable_output(self):
        out = StringIO()
        self.assertEqual(query_cli.main(["--help"], out), 0)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertEqual(set(json.loads(out.getvalue())["queries"]), {
            "get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings", "review_plan",
            "explain_setting", "preview_preset", "propose_preset", "get_cpu_topology",
            "preview_app_rules", "preview_cpu_policy"})

    def test_hypothetical_payload_rejection_stays_before_provider_reads(self):
        provider = Mock()
        denied = (3, {"status": "denied", "reason": "external_read_not_enabled"})
        for name, reason in (("preview_app_rules", "invalid_app_rule_draft"),
                             ("preview_cpu_policy", "invalid_cpu_policy_draft")):
            with self.subTest(name=name):
                raw = '{"confirmed":true}'
                self.assertEqual(query_cli.execute([name, raw], allowed=lambda: False,
                                                   make_queries=provider), denied)
                self.assertEqual(query_cli.execute([name, raw], allowed=lambda: True,
                                                   make_queries=provider),
                                 (2, {"status": "error", "reason": reason}))
                permitted = Mock()
                self.assertEqual(query_cli.execute([name], allowed=permitted,
                                                   make_queries=provider)[0], 2)
                permitted.assert_not_called()
        provider.assert_not_called()

    def test_revocation_during_hypothetical_rule_read_discards_preview(self):
        plan = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        raw = json.dumps({"schema_version": 1, "initial_plan_id": plan, "apps": ["test.exe"],
                          "rules": [{"apps": [0], "target_plan_id": plan, "restore": "previous",
                                     "restore_plan_id": None, "cooldown_seconds": 3}],
                          "steps": [{"at_seconds": 0, "running": [0], "foreground": None, "supply": "ac"}]})
        provider = Mock()
        provider.return_value.read_rule_preview_inventory.return_value = ({"id": plan, "active": True},)
        permitted = Mock(side_effect=[True, False])
        self.assertEqual(query_cli.execute(["preview_app_rules", raw], allowed=permitted, make_queries=provider),
                         (3, {"status": "denied", "reason": "external_read_not_enabled"}))
        provider.return_value.read_rule_preview_inventory.assert_called_once_with()

    def test_draft_adapter_is_permission_gated_and_opening_no_writer(self):
        plan_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        draft = {"plan_id": plan_id, "schema_version": 1, "supply": "dc", "changes": [{
            "group_id": "7516b95f-f776-4464-8c53-06167f40cc99",
            "setting_id": "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", "value": 110, "unit": "s",
        }]}
        raw = json.dumps(draft)
        proposal = json.dumps({"draft": draft, "intent": "更早熄屏", "reasons": ["试用电池时调整熄屏"]})
        provider = Mock()
        for name, payload in (("preview_preset", raw), ("propose_preset", proposal)):
            self.assertEqual(query_cli.execute([name, payload], allowed=lambda: False, make_queries=provider)[0], 3)
            self.assertEqual(query_cli.execute([name, "{\"confirmed\":true}"], allowed=lambda: True,
                                               make_queries=provider)[0], 2)
        provider.assert_not_called()
        provider.return_value.list_power_settings.return_value = {"status": "unavailable", "plan_id": plan_id}
        self.assertEqual(query_cli.execute(["propose_preset", proposal], allowed=Mock(side_effect=[True, False]),
                                           make_queries=provider)[0], 3)
        provider.return_value.list_power_settings.assert_called_once_with(plan_id)


if __name__ == "__main__":
    unittest.main()
