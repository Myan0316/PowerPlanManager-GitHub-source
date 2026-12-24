"""Visible desktop-only preset management; does not implement a process writer."""

from contextlib import contextmanager
from hashlib import sha256
import json
from uuid import uuid4

from core.common import app_settings
from core.power.personal_preset_store import preset_name
from core.scheduling.scheduling_presets import PresetUnavailable, SchedulingPresetStore, public, setting


def _ordinary_desktop():
    from core.platform import elevation
    return elevation.is_process_elevated() is False


class SchedulingPresets:
    def __init__(self, api, store=SchedulingPresetStore, ordinary=_ordinary_desktop):
        self.api, self.store, self.ordinary = api, store, ordinary

    def _gate(self):
        epoch, visible = self.api._priority_view_gate()
        return epoch, lambda: visible() and self.ordinary()

    def _observe(self, view, index, epoch, allowed):
        if not allowed():
            raise PresetUnavailable("unavailable")
        evidence = self.api._priority_inspector.observe_scheduling_preset_target(
            view, index, scope=epoch, allowed=allowed)
        if evidence.get("status") != "available" or not allowed():
            raise PresetUnavailable("unavailable")
        if app_settings.validate_process_name(evidence["app"]) != evidence["app"]:
            raise PresetUnavailable("unavailable")
        return evidence

    @contextmanager
    def _publication(self, allowed):
        # _priority_view_gate survives closing/hiding/reopening or mode change.
        # This is a local file write only; no native process writer is involved.
        with self.api._desktop_visibility_lock:
            if not allowed():
                raise PresetUnavailable("unavailable")
            yield

    @staticmethod
    def _compatible(evidence, kind, processors):
        numbers = setting(kind, processors)
        if kind == "affinity" and not set(numbers) < set(evidence["allowed"]):
            raise PresetUnavailable("incompatible")
        if kind == "priority" and evidence["priority"] != "normal":
            raise PresetUnavailable("incompatible")

    @staticmethod
    def _selected(items, key):
        row = next((item for item in items if item["id"] == key), None) if type(key) is str else None
        if row is None:
            raise PresetUnavailable("changed")
        return row

    @staticmethod
    def _snapshot(evidence):
        # Equality fence only; the renderer's token never authorizes anything.
        return sha256(json.dumps(evidence, sort_keys=True).encode("utf-8")).hexdigest()

    def target(self, view, index):
        epoch, allowed = self._gate()
        evidence = self._observe(view, index, epoch, allowed)
        return {**{k: v for k, v in evidence.items() if k != "topology"}, "snapshot": self._snapshot(evidence)}

    def list(self):
        _, allowed = self._gate()
        if not allowed():
            raise PresetUnavailable("unavailable")
        result = self.store().list()
        if not allowed():
            raise PresetUnavailable("unavailable")
        return result

    def _reviewed(self, view, index, key, revision):
        epoch, allowed = self._gate()
        if not allowed():
            raise PresetUnavailable("unavailable")
        store = self.store()
        before, items = store.reviewed(revision)
        record = self._selected(items, key)
        evidence = self._observe(view, index, epoch, allowed)
        if record["app"] != evidence["app"] or record["topology"] != evidence["topology"]:
            raise PresetUnavailable("target_changed")
        self._compatible(evidence, record["kind"], record["processors"])
        if store.read()[0] != before or not allowed():
            raise PresetUnavailable("changed")
        return record, evidence

    def review(self, view, index, key, revision):
        """Review never dispatches writes; manual selection remains separate."""
        record, evidence = self._reviewed(view, index, key, revision)
        return {"status": "reviewed", "preset": public(record), "allowed": evidence["allowed"],
                "selection": "manual_only"}

    def affinity_source(self, view, index, original, selected, proof):
        """Recheck the saved source, held target and topology before native admission."""
        if type(proof) is not dict or set(proof) != {"id", "revision"}:
            raise PresetUnavailable("unavailable")
        record, evidence = self._reviewed(view, index, proof["id"], proof["revision"])
        if (record["kind"] != "affinity" or setting("affinity", original) != evidence["allowed"]):
            raise PresetUnavailable("target_changed")
        # A human may edit the loaded CPU choices before the normal native
        # confirmation; selected numbers need not equal the saved subset.
        self._compatible(evidence, "affinity", selected)
        return evidence["topology"]

    def save(self, view, index, revision, request):
        if type(request) is not dict or set(request) != {"id", "name", "kind", "processors", "snapshot"}:
            raise PresetUnavailable("unavailable")
        epoch, allowed = self._gate()
        if not allowed():
            raise PresetUnavailable("unavailable")
        with self.api._exclusive():
            store = self.store()
            before, items = store.reviewed(revision)
            evidence = self._observe(view, index, epoch, allowed)
            if type(request["snapshot"]) is not str or request["snapshot"] != self._snapshot(evidence):
                raise PresetUnavailable("target_changed")
            kind, processors = request["kind"], request["processors"]
            self._compatible(evidence, kind, processors)
            identifier = request["id"]
            if identifier is not None:
                old = self._selected(items, identifier)
                if old["app"] != evidence["app"] or old["topology"] != evidence["topology"]:
                    raise PresetUnavailable("target_changed")
            else:
                identifier = uuid4().hex
            name = preset_name(request["name"])
            row = {"id": identifier, "name": name, "kind": kind, "processors": processors,
                   "app": evidence["app"], "topology": evidence["topology"]}
            if request["id"] is None:
                items.append(row)
            else:
                items[items.index(old)] = row
            return store.save(before, items, publish_guard=lambda: self._publication(allowed))

    def remove(self, key, revision):
        _, allowed = self._gate()
        if not allowed():
            raise PresetUnavailable("unavailable")
        with self.api._exclusive():
            store = self.store()
            before, items = store.reviewed(revision)
            record = self._selected(items, key)
            if not allowed():
                raise PresetUnavailable("unavailable")
            if not self.api._native_rule_session_confirmation("删除 CPU 调度预设",
                    f'删除“{record["name"]}”（{record["app"]}）？不会调整任何正在运行的进程。'):
                return {"status": "cancelled"}
            return store.save(before, [r for r in items if r["id"] != key],
                              publish_guard=lambda: self._publication(allowed))


def call(api, action, *args):
    """Do not return paths or exceptions to the renderer."""
    try:
        return getattr(SchedulingPresets(api), action)(*args)
    except PresetUnavailable as error:
        known = {"changed", "unavailable", "duplicate_name", "full", "target_changed", "incompatible",
                 "invalid_cpus", "invalid_setting", "invalid_store"}
        return {"status": str(error) if str(error) in known else "unavailable"}
    except (AttributeError, OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError):
        # A storage exception may follow publication; never retry blindly.
        return {"status": "unconfirmed" if action in {"save", "remove"} else "unavailable"}
