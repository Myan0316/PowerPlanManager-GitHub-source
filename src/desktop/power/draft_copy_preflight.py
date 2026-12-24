"""Hold one short-lived local copy review. A ticket does not authorize writes."""

from copy import deepcopy
from secrets import token_hex
from threading import Lock

from core.power.draft_copy_review import MAX_REVIEW_AGE_MS, CopyReviewError, prepare_copy_review, verify_copy_review
from core.power.preset_draft import parse_draft
from core.common.validation import validate_plan_name
from desktop.power.draft_copy_evidence import capture, monotonic_ms


class CopyVisibilityChanged(CopyReviewError):
    """The native window no longer owns this copy review."""


class CopyPreflight:
    def __init__(self, *, observe=capture, clock=monotonic_ms, visible_scope=lambda: True):
        self._observe = observe
        self._clock = clock
        self._visible_scope = visible_scope
        self._scope = None
        self._lock = Lock()
        self._ticket = None
        self._review = None
        self._revision = 0
        self._receipts = {}
        self._created_reviews = {}

    def _require_scope(self, scope):
        if scope is None or scope != self._visible_scope():
            raise CopyVisibilityChanged("本机窗口状态已变化，请重新预览。")

    def preview(self, raw, name):
        scope = self._visible_scope()
        self._require_scope(scope)
        with self._lock:
            if any(receipt["status"] == "pending" for receipt in self._receipts.values()):
                raise CopyReviewError("本机创建确认正在进行，请先处理当前提示。")
            self._revision += 1
            revision = self._revision
            self._ticket = self._review = None
        try:
            base_id, _, _ = parse_draft(raw)
            name = validate_plan_name(name)
        except ValueError as exc:
            raise CopyReviewError(str(exc)) from None
        review = prepare_copy_review(raw, name, self._observe(base_id), now_ms=self._clock())
        with self._lock:
            if self._revision != revision:
                raise CopyReviewError("草案已变化，请重新核对。")
            token = token_hex(16)
            self._require_scope(scope)
            self._ticket, self._review, self._scope = token, review, scope
        return {
            "status": "review_only", "review_id": token,
            "base_name": review.base_name, "base_id": review.base_id,
            "copy_name": review.target_name, "supply": review.supply,
            "changes": [{"name": row.name, "before": row.before, "after": row.after, "unit": row.unit}
                        for row in review.changes],
        }

    def _current(self, token):
        if type(token) is not str or len(token) != 32 or token != self._ticket or self._review is None:
            raise CopyReviewError("草案预览已被替代或不再有效，请重新预览。")
        self._require_scope(self._scope)
        if not 0 <= self._clock() - self._review.observed_at_ms <= MAX_REVIEW_AGE_MS:
            self._ticket = self._review = None
            raise CopyReviewError("草案预览已过期，请重新预览。")
        return self._review

    def recheck(self, token):
        """Internal only: prove the same review is still current after a fresh read."""
        with self._lock:
            review = self._current(token)
        try:
            verify_copy_review(review, self._observe(review.base_id), now_ms=self._clock())
        except CopyReviewError:
            with self._lock:
                if token == self._ticket:
                    self._ticket = self._review = None
            raise
        with self._lock:
            return self._current(token)
    def result(self, token):
        with self._lock:
            return deepcopy(self._receipts.get(token)) if type(token) is str else None

    def latest_outcome(self):
        """Minimal in-process history for a reopened local panel, never authority."""
        with self._lock:
            receipt = next(reversed(self._receipts.values()), None)
            if receipt is None:
                return {"status": "no_session_receipt"}
            status = receipt.get("status")
            if (type(status) is not str
                    or status not in ("pending", "verified", "partial", "not_executed", "unknown", "reconciled")):
                return {"status": "unknown"}
            view = {"status": status}
            activation = receipt.get("activation")
            if status == "verified" and type(activation) is str and activation in ("verified", "unconfirmed", "failed"):
                view["activation"] = activation
            return view

    def verified_copy(self, token):
        """Internal only: a verified creation can be shown for separate activation."""
        with self._lock:
            receipt = self._receipts.get(token) if type(token) is str else None
            created = self._created_reviews.get(token) if receipt else None
            if (not created or receipt["status"] != "verified" or not receipt.get("plan_id")
                    or "activation" in receipt):
                raise CopyReviewError("此副本没有可用的已核对创建记录。请在计划列表中查看。")
            review, scope = created
            self._require_scope(scope)
            return review, receipt["plan_id"]

    def claim_activation(self, token, plan_id):
        with self._lock:
            receipt = self._receipts.get(token)
            if (not receipt or receipt["status"] != "verified" or receipt.get("plan_id") != plan_id
                    or "activation" in receipt):
                raise CopyReviewError("副本记录已变化，未执行启用。")
            receipt["activation"] = "unconfirmed"

    def record_activation(self, token, status):
        with self._lock:
            if (receipt := self._receipts.get(token)) is not None and "activation" in receipt:
                receipt["activation"] = status

    def note_reconciled(self, token, present):
        """Record facts seen after an unknown operation, without guessing its history."""
        with self._lock:
            receipt = self._receipts.get(token)
            if receipt and receipt["status"] == "unknown":
                receipt.update(status="reconciled", message=(
                    "已刷新并读回目标副本。请核对它当前的设置，不会自动重试。" if present else
                    "刷新后未找到目标副本。不代表之前未创建，不会自动重试。"))

    def execute_once(self, token, action):
        """Admit at most one trusted on-screen action per preview, including cancellation."""
        with self._lock:
            if type(token) is str and token in self._receipts:
                return deepcopy(self._receipts[token])
            review = self._current(token)
            scope = self._scope
            # Do not silently evict an in-flight native confirmation.
            if any(receipt["status"] == "pending" for receipt in self._receipts.values()):
                raise CopyReviewError("另一项副本确认仍在进行。")
            if len(self._receipts) >= 24:
                oldest = next(iter(self._receipts))
                del self._receipts[oldest]
                self._created_reviews.pop(oldest, None)
            self._receipts[token] = {"status": "pending"}
        try:
            result = action(review)
        except BaseException:
            # A lost exception/response does not permit another execution.
            with self._lock:
                self._receipts[token] = {"status": "unknown", "message": "操作结果未返回，请刷新并核对计划。"}
            raise
        with self._lock:
            self._receipts[token] = deepcopy(result)
            if result["status"] == "verified" and result.get("plan_id"):
                self._created_reviews[token] = (review, scope)
            return deepcopy(result)
