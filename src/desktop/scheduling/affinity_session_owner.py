"""One private shared native slot for a finite multi-application policy.

The legacy single-round factory remains unchanged. Only a locally authorized
policy owner uses this ledger. Member timers release their own handles, not
the global writer reservation; close fences borrows and proves each drain.
"""
from dataclasses import dataclass, field
from threading import Lock

from core.scheduling.process_priority import ProcessIdentity
from desktop.scheduling import local_manual_affinity as affinity, local_manual_priority as manual

MAX_MEMBERS = 4
_RESERVATION = object()


@dataclass(eq=False, repr=False)
class _Member:
    identity: ProcessIdentity
    round: object = field(default=None, repr=False)
    retiring: bool = False


class AffinitySessionOwner:
    def __init__(self, slot, witness):
        if witness is not _RESERVATION or slot is not manual._NATIVE_ROUND or not slot.locked():
            raise ValueError("native group reservation unavailable")
        self._slot = slot
        self._lock = Lock()
        self._members = {}
        self._closing = self._fault = False

    @classmethod
    def reserve(cls):
        """Authorized desktop owner only, while its machine/app guard is held."""
        if (not affinity._ENABLE_MANUAL_AFFINITY or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                or not manual._NATIVE_ROUND.acquire(blocking=False)):
            return None
        slot = manual._NATIVE_ROUND
        if manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            slot.release()
            return None
        try:
            return cls(slot, _RESERVATION)
        except BaseException:
            slot.release()
            raise

    def _finish_locked(self):
        if self._fault or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
            self._fault = True
            return False
        if not self._closing or self._members:
            return False
        if self._slot is not None:
            self._slot.release()
            self._slot = None
        return True

    def _claim(self, identity):
        with self._lock:
            if (self._slot is None or self._closing or self._fault or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set()
                    or type(identity) is not ProcessIdentity or identity in self._members
                    or len(self._members) >= MAX_MEMBERS):
                return None
            member = _Member(identity)
            self._members[identity] = member
            return member

    def _live(self, member):
        with self._lock:
            return (self._slot is not None and not self._closing and not self._fault
                    and not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set() and not member.retiring
                    and self._members.get(member.identity) is member)

    def _release(self, member, *, confirmed):
        with self._lock:
            if not confirmed:
                self._fault = True
                manual._NATIVE_CLEANUP_UNCONFIRMED.set()
                return False
            if self._members.get(member.identity) is member:
                del self._members[member.identity]
            self._finish_locked()
            return True

    def _close_member(self, member):
        # No ticket lock across a timer/round or native handle close.
        try:
            confirmed = member.round is not None and member.round.close() is True
        except Exception:
            confirmed = False
        return self._release(member, confirmed=confirmed)

    def prepare(self, held_read, row, identity, original, chosen, allowed, *, expected_topology,
                expected_image, apply_guard, restore_guard, apply_decision, lifetime):
        """One exact authorized member; same native port, same round code."""
        if not affinity._ENABLE_MANUAL_AFFINITY or expected_topology is None or expected_image is None:
            return None
        member = self._claim(identity)
        if member is None:
            return None

        def admitted():
            return self._live(member) and allowed() is True and self._live(member)

        port = round_ = None
        try:
            port = affinity._open_one(affinity._Native(), held_read, row, identity, original, chosen, admitted,
                                      expected_topology=expected_topology, expected_image=expected_image)
            if port is None:
                self._release(member, confirmed=not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set())
                return None
            # The member port has no _release_slot. Only the owner releases
            # the existing global reservation after every known member is drained.
            round_ = manual._ManualRound(port, admitted, original=port.original, applied=port.applied,
                        apply_guard=apply_guard, restore_guard=restore_guard, apply_decision=apply_decision,
                        final_identity=True, lifetime=lifetime)
            with self._lock:
                member.round = round_
                if self._closing or self._fault or manual._NATIVE_CLEANUP_UNCONFIRMED.is_set():
                    member.retiring = True
                kept = not member.retiring
            if not kept:
                self._close_member(member)
                return None
            return round_
        except BaseException:
            try:
                confirmed = ((round_.close() if round_ is not None else port.close()) is True
                             if port is not None else not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set())
            except Exception:
                confirmed = False
            self._release(member, confirmed=confirmed)
            raise

    def retire(self, round_):
        """Retire one member's held round; other members keep the global slot."""
        with self._lock:
            member = next((m for m in self._members.values() if m.round is round_), None)
            if member is None or member.retiring:
                return False
            member.retiring = True
        return self._close_member(member)

    def close(self):
        """Fence all future borrows; never report drained while any is pending."""
        with self._lock:
            self._closing = True
            ready = tuple(m for m in self._members.values() if m.round is not None and not m.retiring)
            for member in ready:
                member.retiring = True
        for member in ready:
            self._close_member(member)
        with self._lock:
            return self._finish_locked()
