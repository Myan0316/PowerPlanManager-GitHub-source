import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import support
from core.rules.switch_explanation import TimelineReportPreview, explain, possible_plan_conflict, timeline_preview


class SwitchExplanationTests(unittest.TestCase):
    def setUp(self):
        self.status = {"enabled": True, "paused": False, "issue": "", "engaged": True,
                       "switched": True, "count": 2, "overridden": False, "cooling": False,
                       "process": r"C:\private\example.exe", "target": support.PLAN_A}

    def explain(self, **fields):
        return explain({**self.status, **fields}, unknown=False)

    def test_match_reports_count_and_separates_confirmed_app_switch_from_already_active(self):
        matched = self.explain()
        self.assertEqual((matched["basis"], matched["matched_count"], matched["restore"]),
                         ("app_switched_to_target", 2, "after_all_matches_exit"))
        self.assertEqual(self.explain(switched=False)["basis"], "target_already_active")
        self.assertNotIn("private", json.dumps(matched))
        self.assertNotIn(support.PLAN_A, json.dumps(matched))

    def test_exit_only_waits_for_recheck_and_unobserved_time_is_not_zero(self):
        cooling = self.explain(cooling=True, count=0, cooldownRemaining=2.1)
        self.assertEqual((cooling["state"], cooling["remaining_seconds"], cooling["restore"]),
                         ("cooling", 3, "recheck_after_cooldown"))
        self.assertIsNone(self.explain(cooling=True, cooldownRemaining=float('nan'))["remaining_seconds"])

    def test_yield_precedes_cooling_and_does_not_assign_an_actor(self):
        yielded = self.explain(overridden=True, cooling=True, skipped=False)
        self.assertEqual((yielded["basis"], yielded["restore"]), ("round_released", "keep_current"))
        self.assertEqual(self.explain(overridden=True, skipped=True)["basis"], "restored_early")

    def test_unknown_and_stale_outweigh_known_rule_flags(self):
        self.assertEqual(explain(None, unknown=True)["basis"], "desktop_session_not_observed")
        self.assertEqual(explain(self.status, unknown=True)["state"], "unavailable")
        self.assertEqual(explain(self.status, unknown=False, config_issue=True)["state"], "unavailable")
        self.assertEqual(self.explain(issue="private error")["basis"], "state_not_verified")
        self.assertEqual(self.explain(switched=0)["state"], "unavailable")

    def test_paused_off_waiting_are_distinct(self):
        self.assertEqual(self.explain(paused=True)["state"], "paused")
        self.assertEqual(self.explain(enabled=False)["state"], "disabled")
        self.assertEqual(self.explain(engaged=False)["state"], "waiting")

    def test_timeline_masks_identifiers_and_separates_unknown_origin_from_verified_changes(self):
        events = [
            {"type": "engaged", "observed_at_ms": 5000, "previous": support.PLAN_A,
             "plan": support.PLAN_B, "switched": True, "message": r"C:\private\game.exe"},
            {"type": "override", "observed_at_ms": 6000, "expected": support.PLAN_B,
             "plan": support.PLAN_A, "origin": "unconfirmed_external", "device": "private"},
            {"type": "override", "observed_at_ms": 7000, "expected": support.PLAN_A,
             "plan": support.PLAN_B, "origin": "application_action"},
            {"type": "paused", "observed_at_ms": 8000, "plan": support.PLAN_A, "unconfirmed": True},
        ]
        report = timeline_preview(events, version="0.5.1")
        encoded = json.dumps(report)
        self.assertFalse(any(protected in encoded for protected in ("private", support.PLAN_A, support.PLAN_B)))
        switched, external, own_action, paused = report["events"]
        self.assertEqual((switched["previous_plan"], switched["observed_plan"]), ("计划 1", "计划 2"))
        self.assertEqual((external["expected_plan"], external["observed_plan"]), ("计划 2", "计划 1"))
        self.assertIsNone(external["previous_plan"])
        self.assertIn("来源未确认", external["evidence"])
        self.assertEqual(own_action["evidence"], "本应用内操作已确认")
        self.assertIsNone(paused["observed_plan"])

    def test_timeline_bounded_and_noop_does_not_claim_switch(self):
        idle = {"type": "engaged", "plan": support.PLAN_A, "switched": False}
        history = [{**idle, "observed_at_ms": n} for n in range(30)]
        events = timeline_preview(history, version="0.5.1")["events"]
        self.assertEqual((len(events), events[0]["observed_at_ms"]), (20, 10))
        self.assertEqual(events[-1]["evidence"], "未切换，计划已符合目标")
        self.assertEqual(timeline_preview([{"type": "private", "observed_at_ms": 0}, None],
                                          version="0.5.1")["events"], [])

    def test_only_exact_preview_written_and_not_overwritten(self):
        model = TimelineReportPreview()
        observed = [{"type": "available", "observed_at_ms": 1}]
        preview = model.preview(lambda: observed, version="test")
        token = preview.pop("preview_id")
        observed.append({"type": "unavailable", "observed_at_ms": 2})
        self.assertFalse(model.save(token, lambda: None))
        with TemporaryDirectory() as temp:
            target = Path(temp) / "preview.json"
            target.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "未覆盖"):
                model.save(token, lambda: target)
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")
            new_file = Path(temp) / "new.json"
            self.assertTrue(model.save(token, lambda: new_file))
            self.assertEqual(json.loads(new_file.read_text(encoding="utf-8")), preview)
            with self.assertRaisesRegex(ValueError, "重新预览"):
                model.save(token, lambda: self.fail("stale token opened picker"))

    def test_clear_while_save_dialog_open_never_writes(self):
        model = TimelineReportPreview()
        observed = [{"type": "available", "observed_at_ms": 1}]
        token = model.preview(lambda: observed, version="test")["preview_id"]
        with TemporaryDirectory() as temp:
            target = Path(temp) / "preview.json"
            def pick():
                model.clear(observed.clear)
                return target
            with self.assertRaisesRegex(ValueError, "没有保存"):
                model.save(token, pick)
            self.assertFalse(target.exists())
            self.assertIsNone(model.preview(lambda: observed, version="test")["preview_id"])

    def test_alternation_needs_external_evidence_without_exposing_ids(self):
        a, b = support.PLAN_A, support.PLAN_B
        first = {"type": "engaged", "previous": a, "plan": b, "switched": True, "observed_at_ms": 10_000}
        external = {"type": "override", "expected": b, "plan": a, "origin": "unconfirmed_external",
                    "observed_at_ms": 20_000}
        last = {**first, "observed_at_ms": 30_000}
        match = possible_plan_conflict([first, external, last], now_ms=40_000)
        self.assertEqual(match["status"], "possible_conflict")
        self.assertFalse(match["origin_confirmed"])
        self.assertNotIn(a, json.dumps(match))
        self.assertNotIn(b, json.dumps(match))
        same = {**external, "plan": b}
        self.assertIsNone(possible_plan_conflict([first, same, last], now_ms=40_000))
        owned = {"type": "restored", "previous": b, "plan": a, "switched": True, "observed_at_ms": 20_000}
        self.assertIsNone(possible_plan_conflict([first, owned, last], now_ms=40_000))
        self.assertIsNone(possible_plan_conflict([first, external, last], now_ms=70_001))
        unknown = {"type": "paused", "unconfirmed": True, "observed_at_ms": 25_000}
        self.assertIsNone(possible_plan_conflict([first, external, unknown, last], now_ms=40_000))
        future = {**unknown, "observed_at_ms": 50_000}
        self.assertIsNone(possible_plan_conflict([first, external, future, last], now_ms=40_000))
