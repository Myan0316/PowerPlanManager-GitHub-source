"""Collect internal, read-only Windows evidence for a potential draft copy.

This module has no renderer route, confirmation authority, or system writer.
"""

from collections.abc import Mapping
from time import monotonic_ns

from core.power.draft_copy_review import CopyReviewError, DraftCopyEvidence
from core.common.validation import resolve_guid


def monotonic_ms():
    return monotonic_ns() // 1_000_000


def _inventory(rows, base_id):
    if not isinstance(rows, (list, tuple)) or not rows:
        raise CopyReviewError("无法确认完整的电源计划清单。")
    plans = {}
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get("name")) is not str or type(row.get("active")) is not bool:
            raise CopyReviewError("无法确认电源计划的名称或活动状态。")
        try:
            key = resolve_guid(row.get("id"))
        except ValueError:
            raise CopyReviewError("无法确认电源计划的标识。") from None
        if key in plans:
            raise CopyReviewError("计划清单含重复标识，请重新预览。")
        plans[key] = (row["name"], row["active"])
    if base_id not in plans or sum(active for _, active in plans.values()) != 1:
        raise CopyReviewError("无法同时核对基底和活动计划。")
    return plans


def capture(base_id, *, list_plans=None, snapshot=None, clock=monotonic_ms):
    """Read all settings only for an explicit plan, bracketed by complete inventories."""
    try:
        identifier = resolve_guid(base_id)
    except ValueError:
        raise CopyReviewError("无法确认所选基底。") from None
    if list_plans is None:
        from core.power.power_plans import list_plans
    if snapshot is None:
        from core.power.settings import snapshot
    try:
        before = _inventory(list_plans(), identifier)
        observed_at = clock()
        # True requests the complete /qh setting set, not a visible-only or
        # single-group query. The provider's parsed validity is checked again.
        saved = snapshot(identifier, True)
        after = _inventory(list_plans(), identifier)
    except CopyReviewError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise CopyReviewError("Windows 无法完整读回基底或活动计划，请重新预览。") from exc
    if before != after:
        raise CopyReviewError("核对期间计划清单已变化，请重新预览。")
    if not isinstance(saved, Mapping) or saved.get("PlanId") != identifier or saved.get("SettingsError") != "":
        raise CopyReviewError("未能读回所选基底的全量设置。")
    plans = [{"id": key, "name": name, "active": active}
             for key, (name, active) in after.items()]
    return DraftCopyEvidence(plans=plans, inventory_complete=True, snapshot=saved,
                             snapshot_includes_hidden=True, observed_at_ms=observed_at)
