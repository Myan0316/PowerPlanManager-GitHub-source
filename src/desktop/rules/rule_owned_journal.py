"""Bounded durable runtime journal for one verified Windows rule owner.

The immutable NTFS genesis remains independently retained. Inside the exact
profile owner key, two bounded binary slots preserve the prior revision until
the selected head has been flushed. Invalid, missing and torn evidence is
never treated as permission to use an older result or replay a write.
"""
from dataclasses import dataclass, field
import json
from uuid import uuid4

from core.rules.rule_v2_evidence import JournalState, parse_journal_bytes, parse_marker_bytes
from core.rules.rule_write_journal import PlanObservation
from desktop.rules.rule_native_anchor_write import OWNED_HEAD, OWNED_SLOTS, _FixedRecord
from desktop.rules.rule_native_profile import _needed
from desktop.rules.rule_owner_anchor import (
    _ANCHOR_VALUE, _hex, _unique, AnchorStatus, ArtifactStatus, Disposition, JournalEvidence,
    MarkerEvidence, Phase, classify_ownership, read_anchor,
)


def _wire(**fields):
    return (json.dumps({"version": 2, **fields}, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


@dataclass(frozen=True, repr=False)
class JournalPosition:
    phase: Phase
    declaration: object
    slot: int | None
    anchor: bytes = field(repr=False)
    pointer: bytes | None = field(repr=False)
    owner_id: str = field(repr=False)


class OwnedV2Journal:
    """One pinned, desktop-guarded access; no Windows power commands."""

    def __init__(self, profile, genesis, get, set_exact):
        self.profile = profile
        self._genesis = parse_journal_bytes(genesis.journal)
        self._marker = parse_marker_bytes(genesis.marker)
        self._get, self._set = get, set_exact

    def observe(self):
        raw = self._get(_ANCHOR_VALUE)
        anchor = read_anchor(_FixedRecord(raw))
        _needed(anchor.status is AnchorStatus.PRESENT)
        owner, base = anchor._record, self._genesis
        marker = MarkerEvidence(ArtifactStatus.BOUND, self._marker.owner_id, self._marker.profile_binding)
        genesis = JournalEvidence(ArtifactStatus.BOUND, base.owner_id, base.revision, base.genesis)
        disposition = classify_ownership(anchor, trusted_profile_binding=self.profile.binding,
                                         marker=marker, journal=genesis)
        pointer = self._get(OWNED_HEAD)
        if owner.phase is Phase.ENROLLED_UNARMED:
            _needed(disposition is Disposition.OWNED_UNARMED_GENESIS and pointer is None
                    and all(self._get(field) is None for field in OWNED_SLOTS))
            return JournalPosition(owner.phase, base, None, raw, None, owner.owner_id)
        _needed(owner.phase is Phase.EVER_ELIGIBLE and disposition is Disposition.OWNED_HISTORY_REVIEW_REQUIRED)
        if pointer is None:
            # After eligibility, even disappearing slots/head aren't a new
            # run. A durable explicit head is required from first arming.
            _needed(False)
        head = json.loads(pointer.decode("ascii"), object_pairs_hook=_unique)
        _needed(type(head) is dict and set(head) == {"version", "slot", "revision", "owner_id"}
                and type(head["version"]) is int and head["version"] == 2
                and head["owner_id"] == owner.owner_id and _hex(head["revision"], 64))
        slot = head["slot"]
        if slot is None:
            _needed(head["revision"] == base.revision and all(self._get(field) is None for field in OWNED_SLOTS))
            # Interrupted first update may leave data in an inactive slot
            # while genesis is still the head; never re-arm that case.
            live = base
        else:
            _needed(type(slot) is int and slot in (0, 1))
            live = parse_journal_bytes(self._get(OWNED_SLOTS[slot]))
            _needed(live.revision == head["revision"] and live.owner_id == owner.owner_id and not live.genesis)
        _needed(self._get(OWNED_HEAD) == pointer and self._get(_ANCHOR_VALUE) == raw)
        return JournalPosition(owner.phase, live, slot, raw, pointer, owner.owner_id)

    @staticmethod
    def _pointer(position, slot, revision):
        return _wire(slot=slot, revision=revision, owner_id=position.owner_id)

    def arm(self, previous):
        # Creating the genesis Head before the independent eligibility flag
        # means a partial arm is blocked and cannot be mistaken for unarmed.
        _needed(self.observe() == previous and previous.phase is Phase.ENROLLED_UNARMED)
        genesis = previous.declaration.revision
        self._set(OWNED_HEAD, None, self._pointer(previous, None, genesis))
        _needed(all(self._get(field) is None for field in OWNED_SLOTS))
        self._set(_ANCHOR_VALUE, previous.anchor, _wire(phase=Phase.EVER_ELIGIBLE.value,
                                                       owner_id=previous.owner_id,
                                                       profile_binding=self.profile.binding, genesis_revision=genesis))
        observed = self.observe()
        _needed(observed.phase is Phase.EVER_ELIGIBLE and observed.declaration == previous.declaration)
        return observed

    def _advance(self, previous, state, expected, target, observed):
        _needed(previous.phase is Phase.EVER_ELIGIBLE and self.observe() == previous)
        raw = _wire(owner_id=previous.owner_id, instance=uuid4().hex, state=state.value,
                    expected=expected, target=target, observed=observed)
        declaration = parse_journal_bytes(raw)
        slot = 0 if previous.slot is None else 1 - previous.slot
        field = OWNED_SLOTS[slot]
        self._set(field, self._get(field), raw)
        # Never disturb the last active slot. Advance only from the exact
        # old owner/head even after a slow slot flush.
        _needed(self._get(field) == raw and self._get(OWNED_HEAD) == previous.pointer
                and self._get(_ANCHOR_VALUE) == previous.anchor)
        self._set(OWNED_HEAD, previous.pointer, self._pointer(previous, slot, declaration.revision))
        position = self.observe()
        _needed(position.slot == slot and position.declaration == declaration)
        return position

    def begin(self, previous, target, expected):
        _needed(previous.declaration.state in (JournalState.CONFIRMED, JournalState.RECONCILED))
        return self._advance(previous, JournalState.PENDING, expected, target, None)

    def confirm(self, pending, observed):
        record = pending.declaration
        _needed(record.state is JournalState.PENDING and record.target == observed)
        return self._advance(pending, JournalState.CONFIRMED, record.expected, record.target, observed)

    def acknowledge_current(self, previous, observation):
        _needed(type(observation) is PlanObservation and self.observe() == previous)
        if previous.declaration.genesis:
            # No historical system write or restore target existed.
            return previous
        record = previous.declaration
        return self._advance(previous, JournalState.RECONCILED, record.expected, record.target, observation.active)
