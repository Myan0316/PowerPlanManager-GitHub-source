"""Internal creation of an inactive copy after an explicit native confirmation.

No desktop, CLI, or external agent calls this module directly. The desktop
coordinator must own a one-use receipt and invoke it only after confirmation.
"""

from dataclasses import replace

from core.power import batch_protocol
from core.platform import elevation
from core.power import plans, power_plans
from core.platform import privileged
from core.power import settings
from core.power.draft_copy_review import (MAX_REVIEW_AGE_MS, DraftCopyReview, bound_copy_digest,
                                    reviewed_source_digest, verify_copy_contents)
from core.common.validation import resolve_guid


def create_inactive(review, new_id, *, recheck, check_visibility=None):
    """Create but never activate a copy; preserve exact evidence on failures."""
    if type(review) is not DraftCopyReview or not review.changes:
        raise ValueError("缺少有效的本机草案核对。")
    new_id = resolve_guid(new_id)
    result = {"plan_id": new_id, "copy_name": review.target_name, "status": "not_executed",
              "stage": "review", "backup_path": None, "applied": [], "message": ""}
    requested = False
    created = False

    def verify_pending():
        if recheck() is not review:
            raise ValueError("预览已变化，未执行。请重新核对。")

    try:
        if new_id in (review.base_id, review.active_id) or new_id in {p["id"] for p in power_plans.list_plans()}:
            raise ValueError("新计划标识已被使用，未执行复制。")
        verify_pending()
        base = plans.get_managed_plan(review.base_id, review.base_name)

        originals = {(item.group_id, item.setting_id): item for item in review.settings}
        changes = []
        by_side = []
        for row in review.changes:
            original = originals[(row.group_id, row.setting_id)]
            old_values = {"ac": original.ac_value, "dc": original.dc_value}
            if old_values[review.supply] != row.before:
                raise ValueError("草案原值与已核对的基底不一致。")
            changes.append(row)
            by_side.append({"groupId": row.group_id, "settingId": row.setting_id,
                            "expected": old_values, "target": {review.supply: row.after}})
        ordered = batch_protocol.ordered_steps({"items": by_side})
        if len(ordered) != len(changes):
            raise ValueError("缺少有效草案变更。")

        writes = []
        for index, side in ordered:
            change = changes[index]
            current = by_side[index]["expected"]
            writes.append({"PlanId": new_id, "GroupId": change.group_id, "SettingId": change.setting_id,
                           "Side": side.capitalize(), "Value": change.after,
                           "ExpectedAc": current["ac"], "ExpectedDc": current["dc"]})
        manifest = {"SourceId": review.base_id, "NewId": new_id,
                    "ExpectedActive": review.active_id, "ExpectedSourceName": review.base_name,
                    "SourceSettingsDigest": reviewed_source_digest(review), "Writes": writes,
                    "ExpiresMonotonicMs": review.observed_at_ms + MAX_REVIEW_AGE_MS}
        guard = {}
        if check_visibility is not None:
            check_visibility()
            guard["before_draft_dispatch"] = check_visibility
        with privileged.open_session("draftCopy", plan_id=review.base_id,
                                     new_id=new_id, name=review.target_name,
                                     batch_digest=bound_copy_digest(manifest), **guard) as session:
            if check_visibility is not None:
                check_visibility()
            result["stage"] = "backup"
            result["backup_path"] = plans.backup_plan(
                base, denied_export=lambda plan_id: session.request("export", {"PlanId": plan_id}))
            verify_pending()

            result["stage"] = "duplicate"
            requested = True
            session.duplicate_reviewed(manifest)
            created = True
            copied = plans._confirm_plan(new_id)
            verify_copy_contents(review, new_id, settings.snapshot(new_id, True), changes_applied=False)

            result["stage"] = "rename"
            session.rename(new_id, review.target_name, copied["name"])
            plans._confirm_plan(new_id, review.target_name)
            result["stage"] = "write"
            for (index, _side), write in zip(ordered, writes):
                session.set_plan_value(new_id, write["GroupId"], write["SettingId"], write["Side"],
                                       write["Value"], write["ExpectedAc"], write["ExpectedDc"])
                result["applied"].append(changes[index])

            result["stage"] = "verify"
            plans._confirm_plan(new_id, review.target_name)
            verify_copy_contents(review, new_id, settings.snapshot(new_id, True), changes_applied=True)
            if power_plans.get_active_plan_id() == new_id:
                raise elevation.ElevationUnconfirmed("副本被其他程序启用，请核对当前活动计划。")
        result.update(status="verified", stage="complete")
    except Exception as fault:
        result["message"] = str(fault)
        unconfirmed = bool(getattr(fault, "unconfirmed", False))
        if requested:
            if (unconfirmed or not isinstance(fault, elevation.ElevationError)
                    or (not created and fault.code not in settings.NO_WRITE_CODES)):
                result["status"] = "unknown"
            elif created:
                try:
                    plans._confirm_plan(new_id)
                    checked = replace(review, changes=tuple(result["applied"]))
                    verify_copy_contents(checked, new_id, settings.snapshot(new_id, True), changes_applied=True)
                    if power_plans.get_active_plan_id() == new_id:
                        raise elevation.ElevationUnconfirmed("副本被其他程序启用。")
                    result["status"] = "partial"
                except Exception:
                    result["status"] = "unknown"
    result["applied"] = [{"name": row.name, "before": row.before, "after": row.after, "unit": row.unit}
                         for row in result["applied"]]
    if result["status"] == "not_executed":
        result["plan_id"] = None
    return result
