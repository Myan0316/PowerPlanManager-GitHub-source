from threading import Event, Thread
import unittest
from unittest.mock import Mock

import support
from core.power.draft_copy_review import CopyReviewError, MAX_REVIEW_AGE_MS
from desktop.power.draft_copy_preflight import CopyPreflight
from test_power.test_draft_copy_review import BASE, MAXIMUM, evidence, raw


class CopyPreflightTests(unittest.TestCase):
    def setUp(self):
        self.proposal = raw((MAXIMUM, "%", 90))
        self.clock = Mock(return_value=502)
        self.observe = Mock(return_value=evidence())
        self.review = CopyPreflight(observe=self.observe, clock=self.clock)

    def test_public_result_has_no_internal_snapshot_and_recheck_reads_again(self):
        result = self.review.preview(self.proposal, "待建副本")
        self.assertEqual(set(result), {"status", "review_id", "base_name", "base_id", "copy_name",
                                       "supply", "changes"})
        self.assertEqual(result["status"], "review_only")
        self.assertEqual(result["changes"], [{"name": "最大处理器状态", "before": 100, "after": 90, "unit": "%"}])
        self.observe.assert_called_once_with(BASE)
        self.observe.return_value = evidence(600)
        self.clock.return_value = 601
        self.assertEqual(self.review.recheck(result["review_id"]).target_name, "待建副本")
        self.assertEqual(self.observe.call_count, 2)

    def test_drift_disposes_ticket_and_does_not_fall_back_to_obsolete_evidence(self):
        result = self.review.preview(self.proposal, "待建副本")
        self.observe.return_value = evidence(600)
        self.observe.return_value.snapshot["Settings"][-1]["AcValue"] = 129
        self.clock.return_value = 601
        with self.assertRaisesRegex(CopyReviewError, "已变化"):
            self.review.recheck(result["review_id"])
        self.observe.return_value = evidence(600)
        with self.assertRaisesRegex(CopyReviewError, "不再有效"):
            self.review.recheck(result["review_id"])
        self.assertEqual(self.observe.call_count, 2)

    def test_unknown_replaced_and_expired_ticket_cannot_use_native_reader(self):
        first = self.review.preview(self.proposal, "待建副本")["review_id"]
        second = self.review.preview(self.proposal, "下一副本")["review_id"]
        for invalid in (None, {"confirmed": True}, "f" * 32, first):
            with self.subTest(invalid=invalid), self.assertRaises(CopyReviewError):
                self.review.recheck(invalid)
        self.clock.return_value = 501 + MAX_REVIEW_AGE_MS
        with self.assertRaisesRegex(CopyReviewError, "过期"):
            self.review.recheck(second)
        self.assertEqual(self.observe.call_count, 2)

    def test_invalid_new_draft_does_not_silently_reuse_previous_review(self):
        old = self.review.preview(self.proposal, "待建副本")["review_id"]
        with self.assertRaises(CopyReviewError):
            self.review.preview(raw((MAXIMUM, "%", 80), confirmed=True), "下一副本")
        self.observe.assert_called_once_with(BASE)
        with self.assertRaises(CopyReviewError):
            self.review.recheck(old)

    def test_copy_receipt_does_not_repeat_an_inflight_or_finished_action(self):
        token = self.review.preview(self.proposal, "待建副本")["review_id"]
        action = Mock()

        def run(_review):
            self.assertEqual(self.review.execute_once(token, action), {"status": "pending"})
            return {"status": "verified", "applied": []}

        first = self.review.execute_once(token, run)
        first["applied"].append("UI-only")
        self.assertEqual(self.review.execute_once(token, action), {"status": "verified", "applied": []})
        action.assert_not_called()

    def test_lost_exception_records_uncertain_result_without_replay(self):
        token = self.review.preview(self.proposal, "待建副本")["review_id"]
        action = Mock(side_effect=RuntimeError("transport broke"))
        with self.assertRaises(RuntimeError):
            self.review.execute_once(token, action)
        self.assertEqual(self.review.execute_once(token, action)["status"], "unknown")
        self.review.note_reconciled(token, present=False)
        reconciled = self.review.execute_once(token, action)
        self.assertEqual(reconciled["status"], "reconciled")
        self.assertIn("不代表之前未创建", reconciled["message"])
        action.assert_called_once()

    def test_latest_session_outcome_sees_pending_and_late_completion_without_replaying(self):
        self.assertEqual(self.review.latest_outcome(), {"status": "no_session_receipt"})
        token = self.review.preview(self.proposal, "私有副本名称")["review_id"]
        self.assertEqual(self.review.latest_outcome(), {"status": "no_session_receipt"})
        entered, finish = Event(), Event()
        fault = []

        def action(_review):
            entered.set()
            if not finish.wait(3):
                raise RuntimeError("test barrier")
            return {"status": "verified", "plan_id": BASE, "copy_name": "私有副本名称",
                    "backup_path": "C:/private/base.pow", "message": "private raw error",
                    "applied": [{"raw": "private draft"}]}

        run = Mock(side_effect=action)

        def execute():
            try:
                self.review.execute_once(token, run)
            except Exception as error:
                fault.append(error)

        worker = Thread(target=execute)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.review.latest_outcome(), {"status": "pending"})
            self.assertEqual(self.review.execute_once(token, run), {"status": "pending"})
        finally:
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(fault, [])
        self.assertEqual(self.review.latest_outcome(), {"status": "verified"})
        self.review.claim_activation(token, BASE)
        self.assertEqual(self.review.latest_outcome(), {"status": "verified", "activation": "unconfirmed"})
        self.review.record_activation(token, "verified")
        self.assertEqual(self.review.latest_outcome(), {"status": "verified", "activation": "verified"})
        self.review.preview(self.proposal, "新的预览，并未创建")
        self.assertEqual(self.review.latest_outcome(), {"status": "verified", "activation": "verified"})
        run.assert_called_once()

    def test_latest_session_outcome_is_allowlisted_and_does_not_claim_absent_copy(self):
        token = self.review.preview(self.proposal, "私有副本名称")["review_id"]
        self.review.execute_once(token, lambda _: {"status": "unknown", "plan_id": BASE,
                                                    "message": "raw failure", "activation": "verified"})
        self.assertEqual(self.review.latest_outcome(), {"status": "unknown"})
        self.review.note_reconciled(token, present=False)
        self.assertEqual(self.review.latest_outcome(), {"status": "reconciled"})
        restarted = CopyPreflight(observe=self.observe, clock=self.clock)
        self.assertEqual(restarted.latest_outcome(), {"status": "no_session_receipt"})

    def test_in_flight_preview_cannot_overwrite_later_review(self):
        first_read, unblock = Event(), Event()
        old_error = []

        def observe(_base):
            if not first_read.is_set():
                first_read.set()
                if not unblock.wait(3):
                    raise RuntimeError("test barrier")
            return evidence()

        subject = CopyPreflight(observe=observe, clock=self.clock)

        def old():
            try:
                subject.preview(self.proposal, "第一副本")
            except CopyReviewError as exc:
                old_error.append(str(exc))

        worker = Thread(target=old)
        worker.start()
        try:
            self.assertTrue(first_read.wait(3))
            second = subject.preview(self.proposal, "下一副本")
        finally:
            unblock.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(old_error), 1)
        self.assertIn("已变化", old_error[0])
        self.assertEqual(second["copy_name"], "下一副本")


if __name__ == "__main__":
    unittest.main()
