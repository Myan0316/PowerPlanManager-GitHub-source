"""Read-only compare-before-apply contract for a future local mode transition.

This module does not issue authorizations or execute proposals. A trusted local
caller must obtain the actual user's choice, recheck fresh evidence under the
shared operation guard, and enforce no replay and write recovery. The reviewed
state is an in-process value, not a credential, receipt, or durable journal.
"""
from dataclasses import dataclass
from enum import Enum

from core.rules.rule_activation_review import _inventory, review_activation
from core.rules.rule_book import RuleBook, parse_book, to_object
from core.common.validation import resolve_guid


class LocalChoice(Enum):
    SWITCH_IDLE = "switch_idle"
    PRESERVE_LEGACY = "preserve_legacy"
    STOP_AND_KEEP = "stop_and_keep"
    STOP_AND_RESTORE = "stop_and_restore"
    CANCEL = "cancel"


@dataclass(frozen=True)
class LegacyRound:
    round_id: int
    last_owned_plan: str
    restore_target: str
    overridden: bool = False


@dataclass(frozen=True)
class LiveEvidence:
    # These are state revisions, not read counts. An integrating caller must
    # advance them on observed updates, including away-and-back changes.
    mode: str
    config_generation: int
    inventory_generation: int
    write_unconfirmed: bool = False
    round: LegacyRound | None = None


@dataclass(frozen=True)
class ReviewedModeChange:
    drafts: RuleBook
    inventory: tuple[tuple[str, str], ...]
    active_plan: str
    live: LiveEvidence


@dataclass(frozen=True)
class ModeReview:
    status: str
    reason: str | None
    observation: ReviewedModeChange | None = None


@dataclass(frozen=True)
class RequiredRestore:
    expected_active: str
    target: str
    round_id: int


@dataclass(frozen=True)
class ModeDecision:
    status: str
    reason: str
    steps: tuple[str, ...] = ()
    restore: RequiredRestore | None = None


def _valid_live(live):
    if (type(live) is not LiveEvidence or type(live.mode) is not str
            or type(live.config_generation) is not int or live.config_generation < 0
            or type(live.inventory_generation) is not int or live.inventory_generation < 0
            or type(live.write_unconfirmed) is not bool):
        return False
    if live.round is None:
        return True
    current = live.round
    if (type(current) is not LegacyRound or type(current.round_id) is not int
            or current.round_id < 1 or type(current.overridden) is not bool):
        return False
    try:
        return all(resolve_guid(value) == value for value in (current.last_owned_plan, current.restore_target))
    except ValueError:
        return False


def review_mode_change(book, plans, live):
    """Capture evidence for later comparison; return no authority to act."""
    if not _valid_live(live):
        return ModeReview("blocked", "invalid_live_evidence")
    if live.mode != "legacy":
        return ModeReview("blocked", "legacy_mode_not_selected")
    if live.write_unconfirmed:
        return ModeReview("blocked", "write_unconfirmed")
    review = review_activation(book, plans)
    if review["status"] != "review_ready":
        return ModeReview("blocked", review["reason"])
    inventory, active = _inventory(plans)
    normalized = parse_book(to_object(book))
    return ModeReview("review_ready", None, ReviewedModeChange(
        normalized, tuple(sorted(inventory.items())), active, live))


def plan_mode_change(reviewed, book, plans, live, *, local_choice=None):
    """Describe a possible local transition without changing either mode."""
    if local_choice is None or local_choice == LocalChoice.PRESERVE_LEGACY:
        return ModeDecision("unchanged", "legacy_preserved")
    if local_choice == LocalChoice.CANCEL:
        return ModeDecision("unchanged", "cancelled")
    if type(local_choice) is not LocalChoice:
        return ModeDecision("blocked", "invalid_local_choice")
    if type(reviewed) is not ReviewedModeChange:
        return ModeDecision("blocked", "review_required")
    fresh = review_mode_change(book, plans, live)
    if fresh.observation is None:
        return ModeDecision("blocked", fresh.reason)
    if fresh.observation != reviewed:
        return ModeDecision("blocked", "review_stale")

    current = live.round
    if current is None and local_choice != LocalChoice.SWITCH_IDLE:
        return ModeDecision("blocked", "round_choice_not_applicable")
    if current is not None and local_choice == LocalChoice.SWITCH_IDLE:
        return ModeDecision("needs_choice", "legacy_round_engaged")

    # Prepare and back up first. After any optional, separately guarded
    # restoration, the legacy worker must be known quiescent before one
    # authoritative config can be published; never start the new engine.
    steps = ["recheck_under_shared_guard", "back_up_exact_legacy_config",
             "prepare_separate_disabled_config"]
    restore = None
    if current is not None:
        if local_choice == LocalChoice.STOP_AND_RESTORE:
            if current.overridden or current.last_owned_plan != reviewed.active_plan:
                return ModeDecision("blocked", "legacy_round_no_longer_owns_active_plan")
            if current.restore_target not in dict(reviewed.inventory):
                return ModeDecision("blocked", "legacy_restore_target_missing")
            if current.restore_target != reviewed.active_plan:
                restore = RequiredRestore(reviewed.active_plan, current.restore_target, current.round_id)
                steps.append("restore_legacy_round_and_verify_readback")
        steps.append("finish_legacy_round_without_further_writes")

    steps.extend(("stop_and_verify_legacy_worker", "publish_one_disabled_multi_config",
                  "leave_multi_rules_disabled_pending_separate_enable"))
    return ModeDecision("proposed", "separate_enable_required", tuple(steps), restore)
