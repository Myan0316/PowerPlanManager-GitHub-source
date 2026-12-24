"""One desktop worker for either existing single or new group policy."""
from threading import Lock

from desktop.scheduling.bound_affinity_policy import BoundAffinityPolicy
from desktop.scheduling.bound_affinity_group_policy import BoundAffinityGroupPolicy


class SchedulingPolicyCoordinator:
    def __init__(self, api):
        self.single = BoundAffinityPolicy(api)
        self.group = BoundAffinityGroupPolicy(api)
        self._enable_lock = Lock()

    @property
    def active(self):
        return self.single.active or self.group.active

    @property
    def blocks_handoff(self):
        return self.single.active or self.group.blocks_handoff

    def tick(self):
        if self.group.active:
            self.group.tick()
        elif self.single.active:
            self.single.tick()

    def revoke(self):
        # Both generations latch immediately even if a modal is open.
        self.single.revoke()
        self.group.revoke()

    def close(self):
        single = self.single.close()
        group = self.group.close()
        return single and group

    def status(self):
        result = self.single.status()
        if self.group.blocks_handoff:
            result["available"] = False
        return result

    def group_status(self):
        result = self.group.status()
        if self.single.active:
            result["available"] = False
        return result

    def enable(self, *args):
        if not self._enable_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if self.group.blocks_handoff:
                return {"status": "unavailable"}
            return self.single.enable(*args)
        finally:
            self._enable_lock.release()

    def enable_group(self, *args):
        if not self._enable_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if self.single.active:
                return {"status": "unavailable"}
            return self.group.enable(*args)
        finally:
            self._enable_lock.release()

    def stop(self, restore):
        return self.single.stop(restore)

    def stop_group_keep(self):
        return self.group.stop_keep()

    def restore_group_member(self, key):
        return self.group.restore_member(key)
