"""Pure, backend-only input binding for a proposed inactive power plan copy."""

from collections.abc import Mapping
from hashlib import sha256
import json
from dataclasses import asdict, dataclass, replace

from core.power.preset_draft import parse_draft, preview_draft
from core.power.read_power_settings import project, uint32
from core.common.validation import resolve_guid, validate_plan_name


MAX_REVIEW_AGE_MS = 120_000


class CopyReviewError(ValueError):
    """The proposal cannot be reviewed against verified local evidence."""


@dataclass(frozen=True)
class DraftCopyEvidence:
    """Fresh backend evidence from native plan inventory and unscoped /qh.

    The two scope flags are set by the collector, not supplied by the UI. The
    caller obtains a complete inventory and checks active/base identity across
    its Windows reads. Times use the same backend monotonic millisecond clock.
    """

    plans: tuple | list
    inventory_complete: bool
    snapshot: Mapping
    snapshot_includes_hidden: bool
    observed_at_ms: int


@dataclass(frozen=True)
class DraftCopyChange:
    group_id: str
    setting_id: str
    name: str
    before: int
    after: int
    unit: str | None


@dataclass(frozen=True)
class _SettingBinding:
    group_id: str
    setting_id: str
    ac_value: int
    dc_value: int
    unit: str | None
    minimum: int | None
    maximum: int | None
    increment: int | None
    choices: tuple[tuple[int | None, str | None], ...] | None
    metadata_error: str | None


@dataclass(frozen=True)
class DraftCopyReview:
    """Backend comparison state only; not a confirmation or write grant."""

    base_id: str
    base_name: str
    active_id: str
    target_name: str
    supply: str
    changes: tuple[DraftCopyChange, ...]
    observed_at_ms: int
    settings: tuple[_SettingBinding, ...]


def _require_recent(timestamp, now):
    if (type(now) is not int or type(timestamp) is not int
            or not 0 <= timestamp <= now or now - timestamp > MAX_REVIEW_AGE_MS):
        raise CopyReviewError("审查证据已过期或时间无法核对，请重新预览。")


def _guid(value):
    try:
        return resolve_guid(value)
    except ValueError:
        raise CopyReviewError("系统证据含无效的计划或设置标识。") from None


def _inventory(evidence, base_id, target_name):
    if evidence.inventory_complete is not True or not isinstance(evidence.plans, (tuple, list)):
        raise CopyReviewError("无法核对完整计划清单，请刷新后重新预览。")
    plans = {}
    active = []
    for row in evidence.plans:
        if not isinstance(row, Mapping):
            raise CopyReviewError("计划清单含无法核对的条目。")
        ident = _guid(row.get("id"))
        name = row.get("name")
        enabled = row.get("active")
        if (ident in plans or type(enabled) is not bool or not isinstance(name, str) or not name.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in name)):
            raise CopyReviewError("计划清单含重复标识或无法核对的条目。")
        plans[ident] = name
        if enabled:
            active.append(ident)
    if base_id not in plans or len(active) != 1:
        raise CopyReviewError("无法唯一核对基底和当前启用的计划。")
    if any(name.strip().casefold() == target_name.strip().casefold() for name in plans.values()):
        raise CopyReviewError("目标副本名称已被使用，请更换名称后重新预览。")
    return plans[base_id], active[0]


def _settings(evidence, base_id):
    data = evidence.snapshot
    if (evidence.snapshot_includes_hidden is not True or not isinstance(data, Mapping)
            or data.get("SettingsError") != "" or not isinstance(data.get("Settings"), list)
            or not data["Settings"] or _guid(data.get("PlanId")) != base_id):
        raise CopyReviewError("未取得基底完整参数快照（含隐藏项）。")
    result, projection = {}, []
    for row in data["Settings"]:
        if not isinstance(row, Mapping):
            raise CopyReviewError("基底参数条目不完整。")
        group, setting = _guid(row.get("GroupId")), _guid(row.get("SettingId"))
        key = (group, setting)
        if key in result:
            raise CopyReviewError("基底参数含重复设置标识。")
        ac, dc = row.get("AcValue"), row.get("DcValue")
        if not uint32(ac) or not uint32(dc):
            raise CopyReviewError("基底参数的交流或直流现值不完整。")

        # Bind sufficient data to detect changes to all inherited settings.
        # Only proposed parameters and their dependencies must also have a
        # valid write domain; an untouched OEM setting can lack that domain.
        unit, options = row.get("Unit"), row.get("Choices")
        metadata_error = row.get("MetadataError")
        low, high, step = (row.get(field) for field in ("Min", "Max", "Increment"))
        if (any(value is not None and not uint32(value) for value in (low, high, step))
                or unit is not None and not isinstance(unit, str)
                or metadata_error is not None and not isinstance(metadata_error, str)
                or options is not None and not isinstance(options, list)):
            raise CopyReviewError("基底参数的元数据格式无法核对。")
        choices = None
        if options is not None:
            choices = []
            for choice in options:
                if not isinstance(choice, Mapping):
                    raise CopyReviewError("基底参数的枚举格式无法核对。")
                value = choice.get("Value")
                raw_value = choice.get("RawValue") if value is None else None
                if (value is not None and not uint32(value)
                        or raw_value is not None and not isinstance(raw_value, str)):
                    raise CopyReviewError("基底参数的枚举格式无法核对。")
                choices.append((value, raw_value))
            choices = tuple(sorted(choices, key=lambda entry: (
                -1 if entry[0] is None else entry[0], entry[1] is not None, entry[1] or "")))
        result[key] = _SettingBinding(group, setting, ac, dc, unit, low, high, step, choices, metadata_error)
        projection.append({"GroupId": group, "SettingId": setting, "AcValue": ac, "DcValue": dc,
                           "Min": low, "Max": high, "Increment": step, "MetadataError": metadata_error,
                           "Choices": None if choices is None else [{"Value": value} for value, _ in choices]})
    return tuple(result[key] for key in sorted(result)), projection


def _review_evidence(evidence, base_id, target_name, now_ms):
    if type(evidence) is not DraftCopyEvidence:
        raise CopyReviewError("缺少本机审查证据。")
    _require_recent(evidence.observed_at_ms, now_ms)
    base_name, active_id = _inventory(evidence, base_id, target_name)
    binding, projection = _settings(evidence, base_id)
    return base_name, active_id, binding, projection


def prepare_copy_review(raw, target_name, evidence, *, now_ms) -> DraftCopyReview:
    """Validate strict draft JSON and bind a nonempty one-side list of changes."""
    try:
        base_id, supply, proposed = parse_draft(raw)
        target_name = validate_plan_name(target_name)
    except ValueError as error:
        raise CopyReviewError(str(error)) from None
    base_name, active_id, binding, normalized = _review_evidence(evidence, base_id, target_name, now_ms)

    projected = project(normalized)
    if projected is None:
        raise CopyReviewError("无法核对草案涉及的参数。")
    settings, _ = projected
    preview = preview_draft(raw, lambda _id: {
        "status": "available" if all(row["value_status"] == "available" for row in settings) else "partial",
        "reason": None, "plan_id": base_id, "observed_at_ms": evidence.observed_at_ms, "settings": settings,
    })
    if preview["status"] != "preview_only" or not preview["changes"]:
        raise CopyReviewError(" ".join(preview["issues"]) or "没有可创建副本的有效变化。")
    keys = tuple(proposed)
    changes = tuple(sorted((
        DraftCopyChange(*keys[row["input_index"]], row["name"], row["before"], row["after"], row["unit"])
        for row in preview["changes"]
    ), key=lambda change: (change.group_id, change.setting_id)))
    return DraftCopyReview(base_id, base_name, active_id, target_name, supply, changes,
                           evidence.observed_at_ms, binding)


def verify_copy_review(review, evidence, *, now_ms) -> None:
    """Reject stale reviews, incomplete fresh reads or any material drift."""
    if type(review) is not DraftCopyReview:
        raise CopyReviewError("缺少本机生成的审查对象，请重新预览。")
    _require_recent(review.observed_at_ms, now_ms)
    base_name, active_id, settings, _ = _review_evidence(evidence, review.base_id, review.target_name, now_ms)
    if evidence.observed_at_ms <= review.observed_at_ms:
        raise CopyReviewError("需要重新读取本机计划和参数，不能重用旧快照。")
    if (base_name, active_id, settings) != (review.base_name, review.active_id, review.settings):
        raise CopyReviewError("基底名称、当前启用计划或本机参数已变化，请重新预览。")



def verify_copy_contents(review, copy_id, snapshot, *, changes_applied):
    """Prove every inherited value matches, before writing and after read-back.

    The caller must supply its unscoped native snapshot of the owned copy, not
    a renderer report. No operation, activation or authorization occurs here.
    """
    if type(review) is not DraftCopyReview or type(changes_applied) is not bool:
        raise CopyReviewError("缺少有效的本机副本核对范围。")
    copy_id = _guid(copy_id)
    if copy_id in (review.base_id, review.active_id):
        raise CopyReviewError("副本标识与原计划冲突。")
    evidence = DraftCopyEvidence(plans=(), inventory_complete=False, snapshot=snapshot,
                                 snapshot_includes_hidden=True, observed_at_ms=review.observed_at_ms)
    observed, _ = _settings(evidence, copy_id)
    targets = {(row.group_id, row.setting_id): row.after for row in review.changes} if changes_applied else {}
    field = {"ac": "ac_value", "dc": "dc_value"}[review.supply]
    expected = tuple(replace(item, **{field: targets[key]}) if (key := (item.group_id, item.setting_id)) in targets
                     else item for item in review.settings)
    if observed != expected:
        raise CopyReviewError("副本读回与确认的基底和变化不一致，不应启用或重试。")



def _settings_digest(rows):
    body = json.dumps([asdict(row) for row in rows], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(body.encode("utf-8")).hexdigest()


def reviewed_source_digest(review):
    if type(review) is not DraftCopyReview:
        raise CopyReviewError("缺少本机审查对象。")
    return _settings_digest(review.settings)


def observed_source_digest(plan_id, snapshot):
    plan_id = _guid(plan_id)
    internal = DraftCopyEvidence(plans=(), inventory_complete=False, snapshot=snapshot,
                                 snapshot_includes_hidden=True, observed_at_ms=0)
    settings, _ = _settings(internal, plan_id)
    return _settings_digest(settings)


def bound_copy_digest(payload):
    """Bind the normalized reviewed source and exact ordered write manifest."""
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(body.encode("utf-8")).hexdigest()
