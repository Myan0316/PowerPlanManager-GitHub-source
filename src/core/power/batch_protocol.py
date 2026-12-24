"""Strict plan/setting manifests shared by the desktop and the restricted helper.

A connection receives a manifest once. Subsequent requests name a step number,
never a new GUID, a value, a path or a powercfg verb.
"""
from hashlib import sha256
import time

from core.platform import elevation
from core.power import power_plans, settings
from core.platform import system
from core.common.validation import UINT32_MAX, resolve_guid

MAX_ITEMS = 64
SIDES = ("ac", "dc")
PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
# Processor performance and core parking minimum/maximum pairs.
LIMITS = (
    ("893dee8e-2bef-41e0-89c6-b55d0929964c", "bc5038f7-23e0-4960-96da-33abaf5935ec"),
    ("0cc5b647-c1df-4637-891a-dec35c318583", "ea062031-0e34-4ff1-9b6d-eb1059334028"),
)


def _fields(obj, required):
    if not isinstance(obj, dict) or set(obj) != set(required):
        raise ValueError("变更清单字段不完整或包含未知字段。")


def _values(values, *, both=False):
    if not isinstance(values, dict) or not values or set(values) - set(SIDES) or (both and len(values) != 2):
        raise ValueError("须提供双侧原值和至少一个目标值。")
    if any(type(v) is not int or not 0 <= v <= UINT32_MAX for v in values.values()):
        raise ValueError("设置值必须为 0 至 4294967295 的整数。")
    return {s: values[s] for s in SIDES if s in values}


def key(item):
    return item["groupId"], item["settingId"]


def normalize(request):
    _fields(request, ("requestId", "id", "items"))
    if not isinstance(request["items"], list) or not 1 <= len(request["items"]) <= MAX_ITEMS:
        raise ValueError(f"一次只能保存 1 至 {MAX_ITEMS} 项修改，请分批确认。")
    items, seen = [], set()
    for raw in request["items"]:
        _fields(raw, ("groupId", "settingId", "expected", "target"))
        item = {"groupId": resolve_guid(raw["groupId"]), "settingId": resolve_guid(raw["settingId"]),
                "expected": _values(raw["expected"], both=True), "target": _values(raw["target"])}
        if key(item) in seen:
            raise ValueError("同一项设置不能重复提交。")
        seen.add(key(item))
        items.append(item)
    return {"requestId": resolve_guid(request["requestId"]), "id": resolve_guid(request["id"]),
            "items": items}


def digest(payload):
    # Only canonical, typed, ordered fields enter a binding.
    return sha256(elevation.encode_frame(payload)).hexdigest()


def ordered_steps(request):
    def rank(step):
        i, side = step
        item = request["items"][i]
        group, setting = key(item)
        if group == PROCESSOR:
            for low, high in LIMITS:
                if setting in (low, high):
                    increasing = item["target"][side] > item["expected"][side]
                    return 0 if increasing == (setting == high) else 2
        return 1

    return sorted(((i, s) for i, item in enumerate(request["items"]) for s in SIDES
                   if s in item["target"] and item["target"][s] != item["expected"][s]), key=rank)


def session_budget(request):
    # Reserve preparation and final checks plus time for each write and a
    # possible undo. This is an admission budget, never a TTL extension.
    return 25 + 2 * len(ordered_steps(request))


def read_index(plan, group=None):
    data = None
    if group:
        try:
            scoped = settings.snapshot(plan, True, group_id=group)
            if (scoped.get("PlanId") == plan and not scoped.get("SettingsError")
                    and scoped.get("Settings") and all(
                        row.get("GroupId") == group for row in scoped["Settings"])):
                data = scoped
        except system.PowerCfgError as error:
            if error.unconfirmed or error.policy_denied or error.access_denied:
                raise
    # Some versions do not support a subgroup on /qh. Fall back only on
    # reads, never by repeating a write or by guessing a missing group ID.
    if data is None:
        data = settings.snapshot(plan, True)
    if data.get("PlanId") != plan or data.get("SettingsError") or not data.get("Settings"):
        raise ValueError(data.get("SettingsError") or "无法核实目标计划的参数。")
    index = {}
    for row in data["Settings"]:
        identifier = row.get("GroupId"), row.get("SettingId")
        if identifier in index:
            raise ValueError("系统返回了重复的参数。")
        index[identifier] = row
    return index


def values(row):
    if not row:
        raise ValueError("设置已不存在。")
    return _values({"ac": row["AcValue"], "dc": row["DcValue"]}, both=True)


def check_limits(index, proposed):
    for low, high in LIMITS:
        pair = ((PROCESSOR, low), (PROCESSOR, high))
        if not any(k in proposed for k in pair):
            continue
        if not all(k in index for k in pair):
            raise ValueError("无法核对处理器参数的上下限，请检查本机支持的设置。")
        lower, upper = (proposed[k] if k in proposed else values(index[k]) for k in pair)
        if any(lower[s] > upper[s] for s in SIDES):
            raise ValueError("处理器参数的下限不能高于上限，请分别核对插电和电池值。")


def validate(request, index, offset=0):
    expected = [dict(item["expected"]) for item in request["items"]]
    for i, side in ordered_steps(request)[:offset]:
        expected[i][side] = request["items"][i]["target"][side]
    targets = {}
    for i, item in enumerate(request["items"]):
        row = index.get(key(item))
        if not row or values(row) != expected[i]:
            raise elevation.OperationStateChanged("设置已被其他程序修改或已不存在，请核对后重新预览。")
        for number in (*item["expected"].values(), *item["target"].values()):
            settings.assert_setting_value(row, number)
        targets[key(item)] = {**item["expected"], **item["target"]}
    check_limits(index, targets)
    return expected


def _deny(message, code="validation"):
    raise elevation.PrimitiveDenied(message, code=code)


class Binding:
    """Fresh checks and per-side ownership, identical on both sides of the pipe."""

    def __init__(self, request, offset, active, index):
        self.request = request
        self.plan = request["id"]
        self.steps = ordered_steps(request)
        if type(offset) is not int or not 0 <= offset <= len(self.steps) or type(active) is not bool:
            raise ValueError("批次进度无效。")
        self.expected = validate(request, index, offset)
        self.next = offset
        self.active = active
        self.owned = []
        self.rolling_back = False
        self.refreshed = False

    def observe_active(self):
        if self.active and power_plans.get_active_plan_id() != self.plan:
            self.active = False
        return self.active

    def step(self, number, undo=False):
        from core.platform.elevation_server import _run_powercfg

        if type(number) is not int or self.refreshed:
            _deny("批次步骤无效。")
        if undo:
            if not self.owned or self.owned[-1] != number:
                _deny("只能逆序恢复本批已核验的更改。")
            self.rolling_back = True
            self.owned.pop()  # A failed or conflicted undo must never be replayed.
        elif self.rolling_back or number != self.next or number >= len(self.steps):
            _deny("批次写入顺序无效。")
        i, side = self.steps[number]
        item = self.request["items"][i]
        group, setting = key(item)
        target = item["expected" if undo else "target"][side]
        expected = self.expected[i]
        self.observe_active()
        index = read_index(self.plan, group)
        row = index.get((group, setting))
        current = values(row)
        if current[side] != expected[side] or (not undo and current != expected):
            _deny("设置已由其他程序更改，未覆盖现值。", "state_changed")
        settings.assert_setting_value(row, target)
        for number_value in current.values():
            settings.assert_setting_value(row, number_value)
        after = {**current, side: target}
        check_limits(index, {(group, setting): after})
        try:
            _run_powercfg("/set" + side + "valueindex", self.plan, group, setting, str(target))
        except elevation.PrimitiveDenied as error:
            if error.unconfirmed:
                raise
            try:
                observed = values(read_index(self.plan, group).get((group, setting)))
            except Exception as read_error:
                raise elevation.ElevationUnconfirmed("命令失败后无法确认当前值。") from read_error
            if observed[side] == target:
                raise elevation.ElevationUnconfirmed("命令返回失败但目标值已出现，写入归属未确认。") from error
            if observed != current:
                _deny("命令执行期间检测到外部修改。", "state_changed")
            raise
        try:
            actual = values(read_index(self.plan, group).get((group, setting)))
        except Exception as error:
            raise elevation.ElevationUnconfirmed("写入后无法读回设置。") from error
        if actual != after:
            raise elevation.ElevationUnconfirmed("写入后读回与预期不一致。")
        self.expected[i] = actual
        if not undo:
            self.next += 1
            self.owned.append(number)
        return {"number": number, "values": actual, "active": self.active}

    def refresh(self):
        from core.platform.elevation_server import _run_powercfg

        if self.refreshed or not self.next:
            _deny("本批没有待生效的参数或已重应用。")
        self.refreshed = True
        if not self.observe_active():
            return {"active": False}
        _run_powercfg("/setactive", self.plan)
        try:
            active = power_plans.get_active_plan_id()
        except Exception as error:
            raise elevation.ElevationUnconfirmed("重应用后无法读取活动计划。") from error
        if active != self.plan:
            raise elevation.ElevationUnconfirmed("重应用后活动计划已改变。")
        return {"active": True}


def manifest(request, offset, active):
    return {"request": request, "offset": offset, "active": active}


class BoundCommands:
    """One independently validated helper-side binding per confirmed batch."""

    def __init__(self, session, expires):
        self.session = session
        self.expires = expires
        self.binding = None
        self.used = set()
        self.exported = False
        self.failed = False

    def execute(self, session, command, payload):
        if session != self.session or time.time() >= self.expires:
            _deny("授权批次已过期。")
        try:
            with system.count_commands() as counts:
                result = self._execute(command, payload)
                return {**result, "counts": counts}
        except elevation.PrimitiveDenied:
            raise
        except elevation.ElevationError as error:
            raise elevation.PrimitiveDenied(str(error), code=error.code,
                                             unconfirmed=error.unconfirmed) from error
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
            raise elevation.PrimitiveDenied(str(error), code="validation") from error

    def _execute(self, command, payload):
        if command == "beginBatch":
            _fields(payload, ("request", "offset", "active"))
            request = normalize(payload["request"])
            if self.binding or request["requestId"] in self.used:
                _deny("授权批次重复或上次操作仍在进行。")
            initial = manifest(request, payload["offset"], payload["active"])
            if self.session.operation == "professional":
                if not elevation.ENTRY_AUTHORIZATION_AVAILABLE or initial["offset"] != 0:
                    _deny("不允许复用该授权。")
                if self.expires - time.time() < session_budget(request):
                    _deny("剩余授权时间不足，请先重新授权。")
            elif (self.session.operation != "saveBatch" or self.used
                  or request["id"] != self.session.plan_id
                  or digest(initial) != self.session.batch_digest):
                _deny("授权清单与本批次不一致。")
            self.exported = False
            self.failed = False
            self.used.add(request["requestId"])
            self.binding = Binding(request, initial["offset"], initial["active"], read_index(request["id"]))
            self.binding.observe_active()
            return {"bound": request["requestId"]}
        if not self.binding or payload.get("requestId") != self.binding.request["requestId"]:
            _deny("没有对应的授权批次。")
        if command in ("writeStep", "undoStep"):
            if command == "writeStep" and self.failed:
                _deny("本批写入已停止，只可核对或回退已确认的更改。")
            try:
                _fields(payload, ("requestId", "number"))
                return self.binding.step(payload["number"], undo=command == "undoStep")
            except Exception as error:
                # A new pipe sequence number must not make a failed step
                # eligible for replay. An uncertain write also ends ownership.
                self.failed = True
                if getattr(error, "unconfirmed", False):
                    self.binding = None
                raise
        _fields(payload, ("requestId",))
        if (command == "backupBatch" and self.session.operation == "saveBatch"
                and not self.exported and not self.failed and self.binding.next == 0):
            from core.power.backup_export import export_data
            self.exported = True
            try:
                return export_data(self.binding.plan)
            except Exception:
                self.failed = True
                raise
        if command == "refreshBatch":
            return self.binding.refresh()
        if command == "endBatch":
            self.binding = None
            return {"closed": True}
        _deny("本次授权不允许此操作。")
