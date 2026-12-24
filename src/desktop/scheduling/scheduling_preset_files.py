"""Native, deliberately single-preset scheduling file migration; no process writer."""

from contextlib import contextmanager
from math import isfinite
from time import monotonic
from uuid import uuid4

from core.power.personal_preset_store import PersonalPresetError
from core.scheduling import cpu_topology, scheduling_preset_file as portable
from core.scheduling.scheduling_presets import MAX_BYTES as STORE_MAX_BYTES, MAX_ROWS, PresetUnavailable
from desktop.scheduling.local_scheduling_presets import SchedulingPresets


def _verify_path(raw, *, suffix_optional=False):
    from desktop.power.personal_preset_file_win import _verified_preset_path

    return _verified_preset_path(raw, portable.SUFFIX, suffix_optional=suffix_optional)


class NativeFiles:
    @staticmethod
    def choose(*, exporting):
        import webview
        from desktop.power.personal_preset_file_win import _choose_local_preset_file

        if not webview.windows:
            raise PresetUnavailable("unavailable")
        return _choose_local_preset_file(
            webview.windows[0], exporting=exporting, filters=(f"CPU 调度预设 (*{portable.SUFFIX})",),
            default="PowerPlanManager" + portable.SUFFIX, verify=_verify_path)

    @staticmethod
    def read(path, *, maximum):
        from desktop.power.personal_preset_file_win import _open_checked_local_source

        return _open_checked_local_source(path, maximum=maximum)

    @staticmethod
    def write(path, data, publication):
        from desktop.power.personal_preset_file_win import _write_new_local_file

        return _write_new_local_file(path, data, publication, maximum=portable.MAX_BYTES, verify=_verify_path)


class SchedulingPresetFiles(SchedulingPresets):
    def __init__(self, api, *, ports=NativeFiles, read_topology=cpu_topology.get_cpu_topology,
                 clock=monotonic, **options):
        super().__init__(api, **options)
        self.ports = ports
        self.read_topology = read_topology
        self.clock = clock

    def _require(self, allowed, *, importing=False):
        if not allowed():
            raise PresetUnavailable("unavailable")
        if importing and self.api._scheduling_policy_blocks_handoff():
            raise PresetUnavailable("policy_active")

    def export_file(self, key, revision):
        _, allowed = self._gate()
        self._require(allowed)
        with self.api._exclusive():
            store = self.store()
            before, rows = store.reviewed(revision)
            row = self._selected(rows, key)
            raw = portable.encode_file(row, self.read_topology())
            self._require(allowed)
            path = self.ports.choose(exporting=True)
            self._require(allowed)
            if path is None:
                return {"status": "cancelled"}
            store.reviewed(revision)

            @contextmanager
            def publication():
                self._require(allowed)
                # Source revision must still agree after destination staging.
                # Hold the ordinary exact store file while the non-replacing
                # destination rename runs, not across a human picker.
                with store._lock():
                    store.reviewed(revision)
                    with self.ports.read(store.path, maximum=STORE_MAX_BYTES) as current:
                        if current.data != before:
                            raise PresetUnavailable("changed")
                        if portable.encode_file(row, self.read_topology()) != raw:
                            raise PresetUnavailable("incompatible_topology")
                        with self._publication(allowed):
                            yield

            return self.ports.write(path, raw, publication)

    def import_file(self, revision):
        _, allowed = self._gate()
        self._require(allowed, importing=True)
        with self.api._exclusive():
            self._require(allowed, importing=True)
            store = self.store()
            before, rows = store.reviewed(revision)
            if len(rows) >= MAX_ROWS:
                raise PresetUnavailable("full")
            path = self.ports.choose(exporting=False)
            self._require(allowed, importing=True)
            if path is None:
                return {"status": "cancelled"}
            with self.ports.read(path, maximum=portable.MAX_BYTES) as source:
                item = portable.parse_file(source.data)
            local_key, structure = portable.portable_topology(self.read_topology())
            if item["topology"] != structure:
                raise PresetUnavailable("incompatible_topology")
            if any(row["name"].casefold() == item["name"].casefold() for row in rows):
                raise PresetUnavailable("duplicate_name")
            store.reviewed(revision)
            self._require(allowed, importing=True)
            processors = "、".join(map(str, item["processors"]))
            summary = {"priority": "低于正常优先级", "affinity": "硬亲和性 · 组 0：" + processors,
                       "cpu_sets": "默认 CPU Set · 组 0：" + processors}[item["kind"]]
            opened = self.clock()
            if not isfinite(opened):
                raise PresetUnavailable("unavailable")
            confirmed = self.api._native_rule_session_confirmation(
                "导入未绑定的 CPU 调度预设",
                f'预设：{item["name"]}\n应用文件名：{item["app"]}\n{summary}\n\n'
                "已核对本机逻辑拓扑。只新增一条未绑定预设，不修改已存预设，"
                "不会启动或调整程序，也不会启用自动调度。日后使用仍需重新核对所选进程并本机确认。")
            self._require(allowed, importing=True)
            if confirmed is not True:
                return {"status": "cancelled"}
            row = {"id": uuid4().hex, "name": item["name"], "app": item["app"],
                   "kind": item["kind"], "processors": item["processors"], "topology": local_key}

            @contextmanager
            def publication():
                self._require(allowed, importing=True)
                # Reopen only the selected path, verify the immutable review
                # bytes and checked close before any replacement of the store.
                with self.ports.read(path, maximum=portable.MAX_BYTES) as current:
                    if current != source:
                        raise PresetUnavailable("changed")
                key, current_structure = portable.portable_topology(self.read_topology())
                if key != local_key or current_structure != structure:
                    raise PresetUnavailable("incompatible_topology")
                # Also re-read the current store after the potentially slow
                # pinned file and native topology checks. Cooperating writers
                # are serialized; this is not an OS compare-and-swap.
                store.reviewed(revision)
                with self._publication(allowed):
                    if (self.api._scheduling_policy_blocks_handoff()
                            or not opened <= self.clock() < opened + 120):
                        raise PresetUnavailable("unavailable")
                    yield

            try:
                outcome = store.save(before, [*rows, row], publish_guard=publication)
            except (PresetUnavailable, PersonalPresetError):
                raise
            except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
                return {"status": "unconfirmed"}
            return {"status": "imported", "revision": outcome["revision"]}


def run(api, exporting, *args):
    """Return limited statuses, never path, source bytes or native error text."""
    try:
        files = SchedulingPresetFiles(api)
        return files.export_file(*args) if exporting else files.import_file(*args)
    except (PresetUnavailable, PersonalPresetError) as error:
        statuses = {"unavailable", "cancelled", "changed", "invalid_store", "full", "duplicate_name",
                    "incompatible_topology", "invalid_file", "invalid_selection", "file_too_large",
                    "outcome_unknown", "cleanup_unknown", "policy_active"}
        return {"status": str(error) if str(error) in statuses else "unavailable"}
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        return {"status": "unavailable"}
