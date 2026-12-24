"""Visible desktop-only preset management; does not implement a process writer."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from core.common import app_settings
from core.power.personal_preset_store import preset_name
from core.scheduling.scheduling_presets import PresetUnavailable, SchedulingPresetStore, public, setting


def _ordinary_desktop():
    from core.platform import elevation
    return elevation.is_process_elevated() is False


@dataclass(frozen=True)
class BoundPresetSource:
    """Retained local source revision for one bound apply; never a renderer token."""
    directory: Path
    key: str
    revision: str

    @contextmanager
    def __call__(self):
        store = SchedulingPresetStore(self.directory)
        # No lock while the user considers the native prompt. After consent,
        # serialize with all cooperating preset mutators through dispatch.
        # A non-cooperating local writer is outside this lock's guarantee.
        with store._lock():
            def current():
                try:
                    _, items = store.reviewed(self.revision)
                except PresetUnavailable:
                    return False
                return any(row["id"] == self.key and "executable" in row for row in items)
            yield current


class SchedulingPresets:
    def __init__(self, api, store=SchedulingPresetStore, ordinary=_ordinary_desktop):
        self.api, self.store, self.ordinary = api, store, ordinary

    def _gate(self):
        epoch, visible = self.api._priority_view_gate()
        return epoch, lambda: visible() and self.ordinary()

    def _observe(self, view, index, epoch, allowed, *, with_application=False):
        if not allowed():
            raise PresetUnavailable("unavailable")
        evidence = self.api._priority_inspector.observe_scheduling_preset_target(
            view, index, scope=epoch, allowed=allowed, with_application=with_application)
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
        return {**{k: evidence[k] for k in ("status", "app", "allowed", "priority")},
                "snapshot": self._snapshot(evidence)}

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
        evidence = self._observe(view, index, epoch, allowed, with_application="executable" in record)
        if (record["app"] != evidence["app"] or record["topology"] != evidence["topology"]
                or record.get("executable") != evidence.get("executable")):
            raise PresetUnavailable("target_changed")
        self._compatible(evidence, record["kind"], record["processors"])
        if store.read()[0] != before or not allowed():
            raise PresetUnavailable("changed")
        return record, evidence, store.directory

    def review(self, view, index, key, revision):
        """Review never dispatches writes; manual selection remains separate."""
        record, evidence, _ = self._reviewed(view, index, key, revision)
        return {"status": "reviewed", "preset": public(record), "allowed": evidence["allowed"],
                "selection": "manual_only"}

    def affinity_source(self, view, index, original, selected, proof):
        """Recheck the saved source, held target and topology before native admission."""
        if type(proof) is not dict or set(proof) != {"id", "revision"}:
            raise PresetUnavailable("unavailable")
        record, evidence, directory = self._reviewed(view, index, proof["id"], proof["revision"])
        if (record["kind"] != "affinity" or setting("affinity", original) != evidence["allowed"]):
            raise PresetUnavailable("target_changed")
        # Generic presets remain editable drafts. Exact application rules
        # replay only the specifically approved mask, not a modified policy.
        self._compatible(evidence, "affinity", selected)
        if "executable" in record and selected != record["processors"]:
            raise PresetUnavailable("target_changed")
        source = BoundPresetSource(directory, record["id"], proof["revision"]) if "executable" in record else None
        return evidence["topology"], record.get("executable"), source

    def bind(self, view, index, key, revision, enabled):
        """Pair one exact saved affinity preset with one manually chosen executable."""
        epoch, allowed = self._gate()
        if type(enabled) is not bool or not allowed():
            raise PresetUnavailable("unavailable")
        with self.api._exclusive():
            store = self.store()
            before, items = store.reviewed(revision)
            record = self._selected(items, key)
            if record["kind"] != "affinity" or ("executable" in record) is enabled:
                raise PresetUnavailable("changed")
            if enabled:
                evidence = self._observe(view, index, epoch, allowed, with_application=True)
                if (record["app"] != evidence["app"] or record["topology"] != evidence["topology"]
                        or "executable" not in evidence or "native_path" not in evidence):
                    raise PresetUnavailable("target_changed")
                self._compatible(evidence, record["kind"], record["processors"])
                cpus = "、".join(map(str, record["processors"]))
                title = "绑定此程序的 CPU 调度规则"
                text = (f'将预设“{record["name"]}”（组 0：{cpus}）绑定到这个本机程序？\n\n'
                        f'{evidence["native_path"]}\n\n'
                        "只保存绑定，不修改进程。之后需要选中这个程序，手动载入并再次在本机确认。"
                        "程序更新后，旧绑定可能不再可用。")
            else:
                title = "解除本机程序绑定"
                text = f'解除“{record["name"]}”的精确程序绑定？预设仍保留，不修改运行中的进程。'
            if not allowed():
                raise PresetUnavailable("unavailable")
            if not self.api._native_rule_session_confirmation(title, text):
                return {"status": "cancelled"}
            if enabled and self._observe(view, index, epoch, allowed, with_application=True) != evidence:
                raise PresetUnavailable("target_changed")
            updated = {**record, "executable": evidence["executable"]} if enabled else {
                k: v for k, v in record.items() if k != "executable"}
            items[items.index(record)] = updated
            return store.save(before, items, publish_guard=lambda: self._publication(allowed))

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
        return {"status": "unconfirmed" if action in {"save", "remove", "bind"} else "unavailable"}
