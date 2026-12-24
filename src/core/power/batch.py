"""Single-plan transaction coordinator. No retry of a completed or uncertain step."""
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter

from core.power import batch_protocol as protocol
from core.platform import elevation
from core.power import plans, power_plans, settings
from core.platform import system


class BatchRun:
    def __init__(self, request, notify=None, authorization=None):
        self.request = protocol.normalize(request)
        self.plan = self.request["id"]
        self.request_id = self.request["requestId"]
        self.notify = notify
        self.authorization = authorization
        self.steps = protocol.ordered_steps(self.request)
        self.remote = None
        self.remote_start = None
        self.bound = False
        self.attempted_auth = False
        self.local = None
        self._timers = []
        self.initial_active = False
        self.written = []
        self.unknown = False
        self.result = {
            "requestId": self.request_id, "planId": self.plan, "status": "rejected",
            "backupPath": None, "activeRefresh": "notNeeded", "notice": None, "items": [],
        }
        self.metrics = {"stagesMs": {}, "backups": 0, "uac": 0, "refreshes": 0,
                        "writes": 0, "undos": 0, "commands": 0, "fullSnapshots": 0, "groupReads": 0}
        for item in self.request["items"]:
            row = {"groupId": item["groupId"], "settingId": item["settingId"]}
            for side in protocol.SIDES:
                before = item["expected"][side]
                target = item["target"].get(side, before)
                row[side] = {"before": before, "target": target, "observed": None, "errorCode": None,
                             "state": "unchanged" if target == before else "notAttempted"}
            self.result["items"].append(row)

    @contextmanager
    def stage(self, name, **details):
        if self.notify:
            try:
                self.notify({"type": "batch-progress", "requestId": self.request_id,
                             "stage": name, **details})
            except Exception:
                pass  # A missing view cannot change a commit or rollback decision.
        start = perf_counter()
        self._timers.append(0)
        try:
            yield
        finally:
            elapsed = (perf_counter() - start) * 1000
            nested = self._timers.pop()
            if self._timers:
                self._timers[-1] += elapsed
            times = self.metrics["stagesMs"]
            times[name] = times.get(name, 0) + elapsed - nested

    def note(self, message):
        self.result["notice"] = " ".join(filter(None, [self.result["notice"], str(message)]))

    def _command(self, command, **arguments):
        payload = arguments if command == "beginBatch" else {"requestId": self.request_id, **arguments}
        result = self.remote.request(command, payload)
        for name in ("commands", "fullSnapshots", "groupReads"):
            self.metrics[name] += result.get("counts", {}).get(name, 0)
        return result

    def _authorize(self):
        if self.attempted_auth:
            raise elevation.ElevationDenied("本批授权已使用，未再次申请。")
        self.attempted_auth = True
        self.remote_start = self.local.next
        initial = protocol.manifest(self.request, self.remote_start, self.local.active)
        if self.authorization is not None:
            self.remote = self.authorization
        else:
            if elevation.is_process_elevated():
                raise elevation.ElevationDenied("当前权限无法执行该操作。")
            config = elevation.SessionConfig(operation="saveBatch", plan_id=self.plan,
                                             batch_digest=protocol.digest(initial))
            self.metrics["uac"] += 1
            with self.stage("authorization"):
                self.remote = elevation.ElevationClient(config).start()
        with self.stage("recheck"):
            if self._command("beginBatch", **initial).get("bound") != self.request_id:
                raise elevation.ElevationProtocolError("未能绑定本批变更，停止写入。")
            self.bound = True

    def _backup_denied(self, plan):
        if self.plan != plan:
            raise ValueError("备份目标不匹配。")
        if self.authorization is not None:
            raise ValueError("普通权限无法备份。请结束连续授权并改用保存时按需授权。")
        if not self.bound:
            self._authorize()
        return self._command("backupBatch")

    def _side(self, step):
        i, side = self.steps[step]
        return self.result["items"][i][side]

    def _step(self, number, undo=False):
        if not self.bound:
            try:
                return self.local.step(number, undo)
            except elevation.PrimitiveDenied as error:
                # Binding.step has proved that BOTH values remain unchanged.
                if undo or error.code != "access_denied" or error.unconfirmed:
                    raise
                self._authorize()
        if undo and number < self.remote_start:
            # The helper never owns the prefix written with the desktop token.
            return self.local.step(number, True)
        result = self._command("undoStep" if undo else "writeStep", number=number)
        i, side = self.steps[number]
        expected = self._side(number)["before" if undo else "target"]
        observed = result.get("values")
        if (result.get("number") != number or not isinstance(observed, dict)
                or set(observed) != set(protocol.SIDES)
                or any(type(v) is not int for v in observed.values())
                or observed[side] != expected or type(result.get("active")) is not bool):
            raise elevation.ElevationUnconfirmed("助手返回的核对结果不完整。")
        if not result["active"]:
            self.local.active = False
        return result

    def _rollback(self):
        with self.stage("rollback"):
            for number in reversed(self.written):
                side = self._side(number)
                try:
                    self._step(number, undo=True)
                    self.metrics["undos"] += 1
                    side.update(state="restored", observed=side["before"])
                except Exception as error:
                    side["errorCode"] = getattr(error, "code", "rollback_failed")
                    if getattr(error, "unconfirmed", False):
                        self.unknown = True
                        side.update(state="unknown", observed=None)
                        self.note("回退结果未确认。")
                        break
                    self.note("部分值已改变或无法还原，已保留备份。")

    def _refresh(self):
        if not self.initial_active:
            self.result["activeRefresh"] = "skippedInactive"
            return
        with self.stage("reapply"):
            try:
                if not self.local.observe_active():
                    self.result["activeRefresh"] = "skippedExternalChange"
                    return
                if self.bound:
                    reply = self._command("refreshBatch")
                else:
                    try:
                        reply = self.local.refresh()
                    except elevation.PrimitiveDenied as error:
                        # A rejected reapplication does not mean the stored values failed.
                        if (error.unconfirmed or error.code != "access_denied" or self.attempted_auth
                                or self.result["status"] != "verified" or not self.local.observe_active()):
                            raise
                        self._authorize()
                        reply = self._command("refreshBatch")
                if type(reply.get("active")) is not bool:
                    raise elevation.ElevationUnconfirmed("无法确认重应用结果。")
                self.metrics["refreshes"] = int(reply["active"])
                self.result["activeRefresh"] = "refreshed" if reply["active"] else "skippedExternalChange"
            except Exception as error:
                self.unknown = bool(getattr(error, "unconfirmed", False))
                self.result["activeRefresh"] = "unknown" if self.unknown else "failed"
                self.note("当前计划的参数生效状态未确认，请核对。")

    def _observe(self, index, final=False):
        for row in self.result["items"]:
            actual = index.get(protocol.key(row))
            if not actual and not final:
                for side in protocol.SIDES:
                    row[side].update(state="conflict", errorCode="missing")
                continue
            observed = protocol.values(actual)
            for side in protocol.SIDES:
                part = row[side]
                value = observed[side]
                if final:
                    settings.assert_setting_value(actual, value)
                part["observed"] = value
                if part["state"] == "verified" and value == part["target"]:
                    continue
                if value != part["before"]:
                    part.update(state="conflict", errorCode="state_changed")
                elif part["state"] == "verified":
                    part.update(state="conflict", errorCode="state_changed")

    def _finish(self):
        with self.stage("readback"):
            try:
                index = protocol.read_index(self.plan)
                self._observe(index, final=True)
                active = power_plans.get_active_plan_id()
                if self.initial_active and active != self.plan:
                    self.result["activeRefresh"] = "skippedExternalChange"
                self.result["activeId"] = active
            except Exception as error:
                self.unknown = True
                self.note(error)
                return
        sides = [row[s] for row in self.result["items"] for s in protocol.SIDES]
        if self.result["status"] == "verified" and all(
                s["state"] in ("verified", "unchanged") for s in sides):
            return
        restored = all(s["observed"] == s["before"] for s in sides)
        self.result["status"] = "rolledBack" if restored and all(
            self._side(n)["state"] == "restored" for n in self.written) else "partial"

    def _prepare(self):
        with self.stage("preflight"):
            # Include the real frame envelope in the pre-write size check.
            initial = protocol.manifest(self.request, len(self.steps), False)
            elevation.encode_frame(elevation.request_message(
                self.request_id, 2**31, 2**32, "beginBatch", initial))
            plan = plans.get_managed_plan(self.plan)
            self.initial_active = plan["active"]
            index = protocol.read_index(self.plan)
            self._observe(index)
            self.local = protocol.Binding(self.request, 0, self.initial_active, index)
            if not self.steps:
                self.result["status"] = "unchanged"
                return
        if self.authorization is not None:
            self._authorize()
        with self.stage("backup"):
            backup = plans.backup_plan(plan, denied_export=self._backup_denied)
            self.result["backupPath"] = str(backup)
            with Path(backup).open("rb") as stream:
                if not stream.read(1):
                    raise ValueError("无法读取本批备份，已停止。")
            self.metrics["backups"] = 1
        with self.stage("recheck"):
            self.local.observe_active()
            current = protocol.read_index(self.plan)
            self._observe(current)
            protocol.validate(self.request, current)

    def _commit(self):
        try:
            self._prepare()
        except Exception as error:
            self._reject(error)
            if self.result["status"] == "conflict":
                try:
                    self._observe(protocol.read_index(self.plan))
                except Exception:
                    self.note("不能读回最新值，请刷新。")
            return  # No parameter write has been attempted.
        if not self.steps:
            return
        for number, (i, side) in enumerate(self.steps):
            part = self._side(number)
            try:
                with self.stage("writing", current=number + 1, total=len(self.steps)):
                    self._step(number)
                self.written.append(number)
                self.metrics["writes"] += 1
                part.update(state="verified", observed=part["target"])
            except Exception as error:
                code = getattr(error, "code", "command_failed")
                part.update(errorCode=code, state="failed")
                self.unknown = bool(getattr(error, "unconfirmed", False))
                self._reject(error)
                if self.unknown:
                    part.update(state="unknown", observed=None)
                    return
                if self.written:
                    self._rollback()
                elif code == "state_changed":
                    try:
                        self._observe(protocol.read_index(self.plan))
                    except Exception:
                        self.note("未写入，暂时不能读回最新值，请刷新。")
                break
        else:
            self.result["status"] = "verified"
        if self.written and not self.unknown:
            self._refresh()
            if not self.unknown:
                self._finish()

    def _reject(self, error):
        code = getattr(error, "code", "validation")
        self.result["status"] = {"cancelled": "cancelled", "state_changed": "conflict"}.get(code, "rejected")
        self.note("已取消本批授权。" if code == "cancelled" else str(error))

    def run(self):
        start = perf_counter()
        with system.count_commands() as counts:
            try:
                self._commit()
            except Exception as error:
                self.unknown = True
                self.note(error)
            finally:
                if self.remote is not None:
                    try:
                        if self.bound and not self.unknown:
                            self._command("endBatch")
                    except Exception:
                        self.note("授权连接已断开。")
                        self.remote.close()
                    finally:
                        if self.authorization is None or self.unknown or not self.bound:
                            self.remote.close()
        if self.unknown:
            self.result["status"] = "unknown"
            self.note("无法确认写入结果，请刷新并核对。")
            for number in self.written:
                self._side(number).update(state="unknown", observed=None)
        for name, value in counts.items():
            self.metrics[name] += value
        self.metrics["totalMs"] = round((perf_counter() - start) * 1000, 1)
        self.metrics["stagesMs"] = {k: round(v, 1) for k, v in self.metrics["stagesMs"].items()}
        self.metrics["authorizationMs"] = self.metrics["stagesMs"].get("authorization", 0)
        self.metrics["programMs"] = round(self.metrics["totalMs"] - self.metrics["authorizationMs"], 1)
        self.result["metrics"] = self.metrics
        return self.result
