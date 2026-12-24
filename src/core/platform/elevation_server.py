"""Helper-side whitelist, independent validation and primitive execution.

This module deliberately imports no GUI code.  It is the only place where the
elevated helper (or an already elevated desktop process) executes a write.
Every request is re-validated against the operation binding and the current
system state; frontend input is never trusted.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from core.platform import elevation
from core.common import paths
from core.power import power_plans
from core.scheduling import process_job
from core.power import settings
from core.platform import system
from core.power import visibility
from core.common.validation import resolve_guid, validate_plan_name

ALLOWED_COMMANDS = {
    "activate": frozenset({"setactive"}),
    "copy": frozenset({"duplicate", "changename"}),
    "rename": frozenset({"changename"}),
    "delete": frozenset({"delete"}),
    "import": frozenset({"import"}),
    "export": frozenset({"export"}),
    "save": frozenset({"setvalue", "setactive"}),
    "visibility": frozenset({"visibility"}),
    "preset": frozenset({"duplicate", "changename", "setvalue", "setactive"}),
    "draftCopy": frozenset({"export", "duplicate", "changename", "setvalue"}),
    "diagnostics": frozenset({"requests", "waketimers"}),
}
STAGING_PATTERN = re.compile(r"^[0-9a-f]{32}$")
UINT32_MAX = 0xFFFFFFFF
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400


@dataclass(frozen=True)
class HelperConfig:
    session: elevation.SessionConfig
    pipe: str
    session_id: str
    expires: int
    parent_pid: int
    parent_created: int


class ProtocolViolation(Exception):
    """A framing/header failure that must close the channel."""


def _error(message: str) -> None:
    """Write a diagnostic when a frozen windowed build has no stderr."""
    stream = sys.stderr
    if stream is None:
        return
    try:
        print(message, file=stream)
    except Exception:
        pass


class PipeChannel:
    """Length-bounded JSON frames over one Win32 pipe handle."""

    def __init__(self, handle):
        self.handle = handle

    def read_frame(self) -> dict[str, Any]:
        return elevation.read_frame(self.handle)

    def write_frame(self, message: dict[str, Any]) -> None:
        elevation.write_frame(self.handle, message)


def _positive_int(text: str) -> int:
    try:
        value = int(text, 10)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("必须是十进制整数") from error
    if value <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return value


class HelperArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # A frozen --windowed process has no stdout/stderr. Do not invoke
        # argparse's console output or the bootloader's exception dialog.
        raise argparse.ArgumentTypeError(message)


def parse_helper_args(argv: list[str]) -> HelperConfig:
    parser = HelperArgumentParser(add_help=False)
    parser.add_argument("--elevation-helper", action="store_true", required=True)
    parser.add_argument("--pipe", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--expires", required=True, type=_positive_int)
    parser.add_argument("--parent-pid", required=True, type=_positive_int)
    parser.add_argument("--parent-created", required=True, type=_positive_int)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--plan-id")
    parser.add_argument("--new-id")
    parser.add_argument("--name")
    parser.add_argument("--group-id")
    parser.add_argument("--setting-id")
    parser.add_argument("--staging-id")
    parser.add_argument("--batch-digest")
    namespace = parser.parse_args(argv)
    now = time.time()
    if not now <= namespace.expires <= now + elevation.SESSION_TTL_SECONDS:
        raise argparse.ArgumentTypeError("授权会话已过期或超过允许的最长有效期。")
    session = elevation.SessionConfig(
        operation=namespace.operation,
        plan_id=namespace.plan_id,
        new_id=namespace.new_id,
        name=namespace.name,
        group_id=namespace.group_id,
        setting_id=namespace.setting_id,
        staging_id=namespace.staging_id,
        batch_digest=namespace.batch_digest,
    ).validate()
    if not re.fullmatch(r"PowerPlanManager-Elevation-[0-9a-f]{32}", namespace.pipe):
        raise argparse.ArgumentTypeError("授权通道名称无效")
    try:
        uuid.UUID(namespace.session)
    except (ValueError, AttributeError) as error:
        raise argparse.ArgumentTypeError("授权会话标识无效") from error
    return HelperConfig(
        session=session,
        pipe=namespace.pipe,
        session_id=namespace.session,
        expires=namespace.expires,
        parent_pid=namespace.parent_pid,
        parent_created=namespace.parent_created,
    )


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        config = parse_helper_args(arguments)
    except SystemExit:
        return 2
    except (argparse.ArgumentTypeError, ValueError, elevation.ElevationError) as error:
        _error(f"授权 helper 参数无效：{error}")
        return 2
    if not elevation.is_process_elevated():
        _error("拒绝执行：授权 helper 未以管理员权限运行。")
        return 4
    try:
        # Terminating a helper alone does not stop powercfg.exe. Establish the
        # process-tree lifetime before the pipe can accept any write request.
        process_job.contain_current_process()
    except Exception as error:
        _error(f"授权 helper 无法保护系统子命令，未执行写入：{error}")
        return 3
    return serve(config, self_terminate_on_expiry=True)


def _staging_root() -> Path:
    return paths.data_directory() / "ElevationStaging"


def staging_path(staging_id: str) -> Path:
    if not STAGING_PATTERN.fullmatch(staging_id or ""):
        raise elevation.PrimitiveDenied(
            "授权暂存标识无效。", code="validation"
        )
    root = _staging_root()
    candidate = root / staging_id / "plan.pow"
    try:
        root_real = os.path.normcase(os.path.realpath(root))
        candidate_real = os.path.normcase(os.path.realpath(candidate))
    except OSError as error:
        raise elevation.PrimitiveDenied(
            f"无法解析授权暂存路径：{error}", code="validation"
        ) from error
    if not candidate_real.startswith(root_real + os.sep):
        raise elevation.PrimitiveDenied(
            "授权暂存路径越界，已拒绝。", code="validation"
        )
    return candidate


def _regular_plan_file(path: Path) -> int:
    try:
        stat = path.stat()
    except OSError as error:
        raise elevation.PrimitiveDenied(
            "授权暂存文件不存在，已拒绝导入。", code="validation"
        ) from error
    if not path.is_file() or path.is_symlink():
        raise elevation.PrimitiveDenied(
            "授权暂存文件不是普通文件，已拒绝导入。", code="validation"
        )
    if getattr(stat, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        raise elevation.PrimitiveDenied(
            "授权暂存文件是重解析点，已拒绝导入。", code="validation"
        )
    try:
        return paths.assert_plan_file(path)
    except ValueError as error:
        raise elevation.PrimitiveDenied(str(error), code="validation") from error


def _validate_payload(payload: dict[str, Any], keys: set[str]) -> None:
    if not isinstance(payload, dict) or set(payload) != keys:
        raise elevation.PrimitiveDenied(
            "授权请求字段不完整或包含未知字段。", code="validation"
        )


def _guid(payload: dict[str, Any], key: str) -> str:
    try:
        return resolve_guid(payload.get(key))
    except ValueError as error:
        raise elevation.PrimitiveDenied(str(error), code="validation") from error


def _name(payload: dict[str, Any], key: str) -> str:
    try:
        return validate_plan_name(payload.get(key))
    except ValueError as error:
        raise elevation.PrimitiveDenied(str(error), code="validation") from error


def _expected_name(payload: dict[str, Any], key: str) -> str:
    """An existing system name is compared exactly, not re-created by the user."""
    value = payload.get(key)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise elevation.PrimitiveDenied(
            "授权请求中的现有名称无效。", code="validation"
        )
    return value


def _uint(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise elevation.PrimitiveDenied(
            "授权请求中的数值无效。", code="validation"
        )
    if value < 0 or value > UINT32_MAX:
        raise elevation.PrimitiveDenied(
            "授权请求中的数值超出 uint32 范围。", code="validation"
        )
    return value


def _current_plan(plan_id: str) -> dict[str, Any]:
    matches = [plan for plan in _plans() if plan["id"] == plan_id]
    if len(matches) != 1:
        raise elevation.PrimitiveDenied(
            "目标电源计划已不存在或无法唯一识别。", code="state_changed"
        )
    return matches[0]


def _active_plan() -> str:
    try:
        return power_plans.get_active_plan_id()
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"无法确认当前启用的电源计划：{error}", code="command_failed"
        ) from error


def _plans() -> list[dict[str, Any]]:
    try:
        return power_plans.list_plans()
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"无法读取电源计划列表：{error}", code="command_failed"
        ) from error


def _plan_ids() -> set[str]:
    return {plan["id"] for plan in _plans()}


def _post_read(function: Callable, message: str):
    """A failed read after a write must never be reported as a clean failure."""
    try:
        return function()
    except elevation.PrimitiveDenied as error:
        raise elevation.PrimitiveDenied(
            message, code="unconfirmed", unconfirmed=True
        ) from error


def _normalize(session: elevation.SessionConfig, command: str,
               payload: dict[str, Any]) -> dict[str, Any]:
    if command not in ALLOWED_COMMANDS.get(session.operation, frozenset()):
        raise elevation.PrimitiveDenied(
            "该授权会话不允许此命令。", code="validation"
        )
    if command == "export":
        _validate_payload(payload, {"PlanId"})
        plan_id = _guid(payload, "PlanId")
        if plan_id != session.plan_id:
            raise elevation.PrimitiveDenied("授权导出计划不一致。", code="validation")
        return {"PlanId": plan_id}
    if command in ("requests", "waketimers"):
        _validate_payload(payload, set())
        return {}
    if command == "setactive":
        _validate_payload(payload, {"PlanId", "ExpectedActive"})
        plan_id = _guid(payload, "PlanId")
        expected = _guid(payload, "ExpectedActive")
        bound = session.new_id if session.operation == "preset" else session.plan_id
        if plan_id != bound:
            raise elevation.PrimitiveDenied(
                "授权会话与活动计划绑定不一致。", code="validation"
            )
        if session.operation == "save" and expected != plan_id:
            raise elevation.PrimitiveDenied(
                "保存会话只能重新应用仍在启用的目标计划。", code="validation"
            )
        return {"PlanId": plan_id, "ExpectedActive": expected}
    if command == "duplicate":
        fields = {"SourceId", "NewId"}
        if session.operation == "draftCopy":
            fields |= {"ExpectedActive", "ExpectedSourceName", "SourceSettingsDigest", "Writes", "ExpiresMonotonicMs"}
        _validate_payload(payload, fields)
        source = _guid(payload, "SourceId")
        new_id = _guid(payload, "NewId")
        if source != session.plan_id or new_id != session.new_id:
            raise elevation.PrimitiveDenied(
                "授权会话与复制计划绑定不一致。", code="validation"
            )
        result = {"SourceId": source, "NewId": new_id}
        if session.operation == "draftCopy":
            digest = payload.get("SourceSettingsDigest")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise elevation.PrimitiveDenied("缺少已核对的基底参数摘要。", code="validation")
            writes = payload.get("Writes")
            if not isinstance(writes, list) or not 1 <= len(writes) <= 5:
                raise elevation.PrimitiveDenied("草案写入清单数量无效。", code="validation")
            normalized = [_normalize(session, "setvalue", write) for write in writes]
            if (len({(row["GroupId"], row["SettingId"]) for row in normalized}) != len(normalized)
                    or len({row["Side"] for row in normalized}) != 1
                    or any(row["Value"] == row["Expected" + row["Side"]] for row in normalized)):
                raise elevation.PrimitiveDenied("草案写入清单必须是单侧有效变化。", code="validation")
            expires = payload.get("ExpiresMonotonicMs")
            if type(expires) is not int or not 0 < expires < 2 ** 63:
                raise elevation.PrimitiveDenied("缺少有效的草案确认截止时间。", code="validation")
            result.update(ExpectedActive=_guid(payload, "ExpectedActive"),
                          ExpectedSourceName=_expected_name(payload, "ExpectedSourceName"),
                          SourceSettingsDigest=digest, Writes=normalized, ExpiresMonotonicMs=expires)
            from core.power.draft_copy_review import bound_copy_digest
            if bound_copy_digest(result) != session.batch_digest:
                raise elevation.PrimitiveDenied("草案写入清单与本机审查不一致。", code="validation")
        return result
    if command == "changename":
        _validate_payload(payload, {"PlanId", "Name", "ExpectedName"})
        plan_id = _guid(payload, "PlanId")
        name = _name(payload, "Name")
        expected = _expected_name(payload, "ExpectedName")
        if name != session.name:
            raise elevation.PrimitiveDenied(
                "授权会话与目标名称绑定不一致。", code="validation"
            )
        if session.operation in ("copy", "preset", "draftCopy"):
            if plan_id != session.new_id:
                raise elevation.PrimitiveDenied(
                    "授权会话不允许改名其他计划。", code="validation"
                )
        elif session.operation == "rename":
            if plan_id != session.plan_id:
                raise elevation.PrimitiveDenied(
                    "授权会话不允许改名其他计划。", code="validation"
                )
        else:
            raise elevation.PrimitiveDenied(
                "该授权会话不允许改名。", code="validation"
            )
        return {"PlanId": plan_id, "Name": name, "ExpectedName": expected}
    if command == "delete":
        _validate_payload(payload, {"PlanId", "ExpectedName"})
        plan_id = _guid(payload, "PlanId")
        expected = _expected_name(payload, "ExpectedName")
        if plan_id != session.plan_id:
            raise elevation.PrimitiveDenied(
                "授权会话与删除计划绑定不一致。", code="validation"
            )
        return {"PlanId": plan_id, "ExpectedName": expected}
    if command == "import":
        _validate_payload(payload, {"NewId", "StagingId"})
        new_id = _guid(payload, "NewId")
        staging_id = payload.get("StagingId")
        if new_id != session.new_id or staging_id != session.staging_id:
            raise elevation.PrimitiveDenied(
                "授权会话与导入绑定不一致。", code="validation"
            )
        if not isinstance(staging_id, str) or not STAGING_PATTERN.fullmatch(
                staging_id):
            raise elevation.PrimitiveDenied(
                "授权暂存标识无效。", code="validation"
            )
        return {"NewId": new_id, "StagingId": staging_id}
    if command == "setvalue":
        _validate_payload(payload, {
            "PlanId", "GroupId", "SettingId", "Side", "Value",
            "ExpectedAc", "ExpectedDc",
        })
        plan_id = _guid(payload, "PlanId")
        group_id = _guid(payload, "GroupId")
        setting_id = _guid(payload, "SettingId")
        side = payload.get("Side")
        if side not in ("Ac", "Dc"):
            raise elevation.PrimitiveDenied(
                "授权设置侧必须是 Ac 或 Dc。", code="validation"
            )
        if session.operation in ("preset", "draftCopy"):
            if session.operation == "draftCopy":
                from core.power.read_power_settings import CATALOG
                if (group_id, setting_id) not in CATALOG:
                    raise elevation.PrimitiveDenied("不允许写入草案白名单之外的设置。", code="validation")
            # A preset session may write any setting, but only of the new
            # plan it created; values are re-validated against fresh metadata.
            if plan_id != session.new_id:
                raise elevation.PrimitiveDenied(
                    "授权会话只允许写入新建的预设计划。", code="validation"
                )
        elif (plan_id != session.plan_id or group_id != session.group_id
                or setting_id != session.setting_id):
            raise elevation.PrimitiveDenied(
                "授权会话与设置绑定不一致。", code="validation"
            )
        return {
            "PlanId": plan_id, "GroupId": group_id, "SettingId": setting_id,
            "Side": side, "Value": _uint(payload, "Value"),
            "ExpectedAc": _uint(payload, "ExpectedAc"),
            "ExpectedDc": _uint(payload, "ExpectedDc"),
        }
    if command == "visibility":
        _validate_payload(payload, {
            "GroupId", "SettingId", "Mode", "ExpectedValue", "TargetValue",
        })
        group_id = _guid(payload, "GroupId")
        setting_id = payload.get("SettingId")
        if setting_id:
            setting_id = _guid(payload, "SettingId")
        elif setting_id != "":
            raise elevation.PrimitiveDenied(
                "授权显示属性设置标识无效。", code="validation"
            )
        mode = payload.get("Mode")
        if mode not in ("clear", "restore"):
            raise elevation.PrimitiveDenied(
                "授权显示属性模式无效。", code="validation"
            )
        if group_id != session.group_id or setting_id != session.setting_id:
            raise elevation.PrimitiveDenied(
                "授权会话与显示属性绑定不一致。", code="validation"
            )
        return {
            "GroupId": group_id, "SettingId": setting_id, "Mode": mode,
            "ExpectedValue": _uint(payload, "ExpectedValue"),
            "TargetValue": _uint(payload, "TargetValue"),
        }
    raise elevation.PrimitiveDenied(
        "授权命令不在白名单中。", code="validation"
    )


def _run_powercfg(*arguments: str) -> None:
    try:
        system.powercfg(*arguments)
    except system.PowerCfgError as error:
        if error.unconfirmed:
            raise elevation.PrimitiveDenied(str(error), code="unconfirmed", unconfirmed=True) from error
        if error.policy_denied:
            raise elevation.PrimitiveDenied(
                "组策略禁止此操作，程序不会提权绕过。",
                code="policy_denied",
            ) from error
        if error.access_denied:
            raise elevation.PrimitiveDenied(
                "系统拒绝写入（权限不足），没有重试更高权限。",
                code="access_denied",
            ) from error
        raise elevation.PrimitiveDenied(
            f"系统命令失败：{error}", code="command_failed"
        ) from error
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"系统命令失败：{error}", code="command_failed"
        ) from error


def _run_visibility_write(group_id: str, setting_id: str, value: int) -> None:
    try:
        visibility.write_attribute_value(group_id, setting_id, value)
    except visibility.NativeWriteError as error:
        if error.winerror == elevation.ERROR_ACCESS_DISABLED_BY_POLICY:
            raise elevation.PrimitiveDenied(
                "组策略禁止修改显示属性，程序不会提权绕过。",
                code="policy_denied",
            ) from error
        if error.winerror in (
                elevation.ERROR_ACCESS_DENIED,
                elevation.ERROR_PRIVILEGE_NOT_HELD):
            raise elevation.PrimitiveDenied(
                "系统拒绝写入显示属性（权限不足），没有重试更高权限。",
                code="access_denied",
            ) from error
        raise elevation.PrimitiveDenied(
            f"显示属性未写入（系统错误 {error.winerror}）。",
            code="command_failed",
        ) from error
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"显示属性未写入：{error}", code="command_failed"
        ) from error


def _read_attribute(group_id: str, setting_id: str) -> dict[str, Any]:
    try:
        return visibility.get_attribute_state(group_id, setting_id)
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"无法读取显示属性：{error}", code="command_failed"
        ) from error


def _read_setting(plan_id: str, group_id: str, setting_id: str
                  ) -> dict[str, Any]:
    try:
        return settings.get_managed_setting(plan_id, group_id, setting_id)
    except Exception as error:
        raise elevation.PrimitiveDenied(
            f"无法读取目标设置：{error}", code="command_failed"
        ) from error


def _verify_name(plan_id: str, target: str) -> None:
    plan = _post_read(
        lambda: _current_plan(plan_id), "重命名后无法读回计划，结果未确认。"
    )
    if plan["name"] == target:
        return
    # The command has already returned success. A different name can be a
    # failed write, a lossy/unreliable read, or an external write that raced
    # ours; none proves that this operation made no change. Keep the API's
    # unknown-state guard engaged until a real refresh reconciles the target.
    raise elevation.PrimitiveDenied(
        "重命名后读回的名称不一致，结果未确认。", code="unconfirmed",
        unconfirmed=True,
    )


def _verify_reviewed_source(session, values):
    from core.power.draft_copy_review import MAX_REVIEW_AGE_MS, CopyReviewError, observed_source_digest

    source = values["SourceId"]
    active = values["ExpectedActive"]
    try:
        if not 0 <= values["ExpiresMonotonicMs"] - time.monotonic_ns() // 1_000_000 <= MAX_REVIEW_AGE_MS:
            raise CopyReviewError("本机确认已过期。")
        inventory = _plans()
        base = next((row for row in inventory if row["id"] == source), None)
        if (not base or base["name"] != values["ExpectedSourceName"]
                or _active_plan() != active
                or not any(row["id"] == active and row["active"] for row in inventory)
                or any(row["name"].strip().casefold() == session.name.strip().casefold() for row in inventory)):
            raise CopyReviewError("计划名称或当前启用项已变化。")
        current = settings.snapshot(source, True)
        if (observed_source_digest(source, current) != values["SourceSettingsDigest"]
                or _current_plan(source)["name"] != values["ExpectedSourceName"]
                or _active_plan() != active or time.monotonic_ns() // 1_000_000 > values["ExpiresMonotonicMs"]):
            raise CopyReviewError("基底参数或当前启用项已变化。")
    except (OSError, RuntimeError, ValueError) as exc:
        raise elevation.PrimitiveDenied(
            "创建前无法复核已确认的基底，未执行复制。请重新预览。",
            code="state_changed",
        ) from exc


def _execute(session: elevation.SessionConfig, command: str,
             payload: dict[str, Any], *, before_submit=None) -> dict[str, Any]:
    values = _normalize(session, command, payload)

    if command == "export":
        from core.power.backup_export import export_data
        _current_plan(values["PlanId"])
        if before_submit is not None:
            before_submit()
        return export_data(values["PlanId"])

    if command in ("requests", "waketimers"):
        try:
            output = system.powercfg("/" + command)
        except system.PowerCfgError as error:
            code = "access_denied" if error.access_denied else "command_failed"
            raise elevation.PrimitiveDenied(str(error), code=code) from error
        result = {"Output": output}
        while len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > elevation.MAX_MESSAGE - 2048:
            result["Output"] = result["Output"][:len(result["Output"]) // 2] + "\n（输出过长，已截断）"
        return result

    if command == "setactive":
        plan_id = values["PlanId"]
        _current_plan(plan_id)
        active = _active_plan()
        if active != values["ExpectedActive"]:
            raise elevation.PrimitiveDenied(
                "当前启用的计划在授权前已改变，已停止写入。",
                code="state_changed",
            )
        # Refuse stale ownership even when another program selected our
        # target. Only a true no-op with matching expected state is allowed.
        if active == plan_id and session.operation != "save":
            return {"Changed": False, "PlanId": plan_id}
        if before_submit is not None:
            before_submit()
        _run_powercfg("/setactive", plan_id)
        if _post_read(
                _active_plan, "切换后无法读回活动计划，结果未确认。"
        ) != plan_id:
            raise elevation.PrimitiveDenied(
                "切换后读回的活动计划不一致，结果未确认。",
                code="unconfirmed", unconfirmed=True,
            )
        return {"Changed": True, "PlanId": plan_id}

    if command == "duplicate":
        source = values["SourceId"]
        new_id = values["NewId"]
        names = _plan_ids()
        if source not in names:
            raise elevation.PrimitiveDenied(
                "源电源计划已不存在。", code="state_changed"
            )
        if new_id in names:
            raise elevation.PrimitiveDenied(
                "新计划 GUID 已存在，拒绝覆盖。", code="state_changed"
            )
        if session.operation == "draftCopy":
            _verify_reviewed_source(session, values)
        if before_submit is not None:
            before_submit()
        _run_powercfg("/duplicatescheme", source, new_id)
        if new_id not in _post_read(
                _plan_ids, "复制后无法读回计划列表，结果未确认。"):
            raise elevation.PrimitiveDenied(
                "复制后未找到新计划，结果未确认。", code="unconfirmed",
                unconfirmed=True,
            )
        return {"Changed": True, "NewId": new_id}

    if command == "changename":
        plan_id = values["PlanId"]
        name = values["Name"]
        expected = values["ExpectedName"]
        plan = _current_plan(plan_id)
        if plan["name"] == name:
            return {"Changed": False, "PlanId": plan_id}
        if plan["name"] != expected:
            raise elevation.PrimitiveDenied(
                "计划名称在授权前已改变，已停止写入。", code="state_changed"
            )
        _run_powercfg("/changename", plan_id, name)
        _verify_name(plan_id, name)
        return {"Changed": True, "PlanId": plan_id, "Name": name}

    if command == "delete":
        plan_id = values["PlanId"]
        plan = _current_plan(plan_id)
        if plan["name"] != values["ExpectedName"]:
            raise elevation.PrimitiveDenied(
                "计划名称在授权前已改变，已停止删除。", code="state_changed"
            )
        plans = _plan_ids()
        if len(plans) <= 1:
            raise elevation.PrimitiveDenied(
                "不能删除最后一个电源计划。", code="validation"
            )
        if _active_plan() == plan_id:
            raise elevation.PrimitiveDenied(
                "不能删除当前活动计划。", code="validation"
            )
        _run_powercfg("/delete", plan_id)
        if plan_id in _post_read(
                _plan_ids, "删除后无法读回计划列表，结果未确认。"):
            raise elevation.PrimitiveDenied(
                "删除后目标计划仍然存在，结果未确认。", code="unconfirmed",
                unconfirmed=True,
            )
        return {"Changed": True, "PlanId": plan_id}

    if command == "import":
        new_id = values["NewId"]
        staging_id = values["StagingId"]
        names = _plan_ids()
        if new_id in names:
            raise elevation.PrimitiveDenied(
                "导入目标 GUID 已存在，拒绝覆盖。", code="state_changed"
            )
        path = staging_path(staging_id)
        _regular_plan_file(path)
        _run_powercfg("/import", str(path), new_id)
        if new_id not in _post_read(
                _plan_ids, "导入后无法读回计划列表，结果未确认。"):
            raise elevation.PrimitiveDenied(
                "导入后未找到新计划，结果未确认。", code="unconfirmed",
                unconfirmed=True,
            )
        return {"Changed": True, "NewId": new_id}

    if command == "setvalue":
        plan_id = values["PlanId"]
        group_id = values["GroupId"]
        setting_id = values["SettingId"]
        side = values["Side"]
        target = values["Value"]
        expected_ac = values["ExpectedAc"]
        expected_dc = values["ExpectedDc"]
        _current_plan(plan_id)
        current = _read_setting(plan_id, group_id, setting_id)
        if (current.get("AcValue") != expected_ac
                or current.get("DcValue") != expected_dc):
            raise elevation.PrimitiveDenied(
                "设置值在授权前已改变，已停止写入。", code="state_changed"
            )
        reason = settings.read_only_reason(current, target)
        if reason:
            raise elevation.PrimitiveDenied(reason, code="validation")
        if session.operation == "draftCopy" and _active_plan() == plan_id:
            raise elevation.PrimitiveDenied(
                "副本已被其他程序启用，停止写入并等待核对。", code="unconfirmed", unconfirmed=True)
        _run_powercfg(
            "/set" + side.lower() + "valueindex",
            plan_id, group_id, setting_id, str(target),
        )
        after = _post_read(
            lambda: _read_setting(plan_id, group_id, setting_id),
            "设置写入后无法读回，结果未确认。",
        )
        expected = {"Ac": expected_ac, "Dc": expected_dc}
        expected[side] = target
        if (after.get("AcValue") != expected["Ac"]
                or after.get("DcValue") != expected["Dc"]):
            raise elevation.PrimitiveDenied(
                "设置写入后读回不一致，结果未确认。", code="unconfirmed",
                unconfirmed=True,
            )
        return {
            "Changed": True, "PlanId": plan_id, "Side": side, "Value": target,
        }

    if command == "visibility":
        group_id = values["GroupId"]
        setting_id = values["SettingId"]
        mode = values["Mode"]
        expected = values["ExpectedValue"]
        target = values["TargetValue"]
        state = _read_attribute(group_id, setting_id)
        if (not state.get("Exists") or state.get("Kind") != "DWord"
                or state.get("Value") != expected):
            raise elevation.PrimitiveDenied(
                "显示属性在授权前已改变，已停止写入。", code="state_changed"
            )
        if mode == "clear":
            if not expected & 1 or target != (expected & 0xFFFFFFFE):
                raise elevation.PrimitiveDenied(
                    "显示属性解除隐藏的目标值不符合规则。", code="validation"
                )
        else:
            if expected & 1 or not target & 1 or (
                    target & 0xFFFFFFFE) != (expected & 0xFFFFFFFE):
                raise elevation.PrimitiveDenied(
                    "显示属性恢复的目标值不符合规则。", code="validation"
                )
        _run_visibility_write(group_id, setting_id, target)
        after = _post_read(
            lambda: _read_attribute(group_id, setting_id),
            "显示属性写入后无法读回，结果未确认。",
        )
        if not after.get("Exists") or after.get("Value") != target:
            raise elevation.PrimitiveDenied(
                "显示属性写入后读回不一致，结果未确认。",
                code="unconfirmed", unconfirmed=True,
            )
        return {"Changed": True, "Value": target}

    raise elevation.PrimitiveDenied(
        "授权命令不在白名单中。", code="validation"
    )


class DraftCopyCommands:
    """A draft session may only name and edit the copy it actually created."""
    def __init__(self, session):
        self.session = session.validate()
        self.duplicated = False
        self.renamed = False
        self.uncertain = False
        self.writes = ()
        self.next_write = 0

    def execute(self, session, command, payload, *, before_submit=None):
        if session != self.session or session.operation != "draftCopy" or self.uncertain:
            raise elevation.PrimitiveDenied("草案副本的授权会话不可用。", code="validation")
        if ((command in ("export", "duplicate") and self.duplicated)
                or (command == "changename" and (not self.duplicated or self.renamed))
                or (command == "setvalue" and not self.renamed)):
            raise elevation.PrimitiveDenied("操作次序不符合已确认的副本流程。", code="validation")
        normalized = _normalize(session, command, payload)
        if command == "setvalue" and (self.next_write >= len(self.writes)
                                      or normalized != self.writes[self.next_write]):
            raise elevation.PrimitiveDenied("写入与已确认的草案步骤不一致。", code="validation")
        try:
            options = {} if before_submit is None else {"before_submit": before_submit}
            result = _execute(session, command, normalized, **options)
        except Exception as error:
            if getattr(error, "unconfirmed", False) or not isinstance(error, elevation.PrimitiveDenied):
                self.uncertain = True
            raise
        if command == "duplicate":
            self.duplicated = True
            self.writes = tuple(normalized["Writes"])
        elif command == "changename":
            self.renamed = True
        elif command == "setvalue":
            self.next_write += 1
        return result


def execute_local(session: elevation.SessionConfig, command: str,
                  payload: dict[str, Any], *, before_submit=None) -> dict[str, Any]:
    """Execute one validated primitive in this process (helper or elevated GUI)."""
    if session.operation == "draftCopy":
        raise elevation.PrimitiveDenied("草案副本命令需要同一有状态的会话。", code="validation")
    options = {} if before_submit is None else {"before_submit": before_submit}
    return _execute(session, command, payload, **options)


def assert_unchanged(session: elevation.SessionConfig, command: str,
                     payload: dict[str, Any]) -> None:
    """Prove a refused primitive left neither the old nor the target state.

    Raises ``ElevationUnconfirmed`` if the target state was reached (so it is
    unsafe to retry) and ``OperationStateChanged`` for any third state.
    """
    values = _normalize(session, command, payload)
    target = False
    unchanged = False
    try:
        if command == "setactive":
            active = _active_plan()
            target = active == values["PlanId"]
            unchanged = active == values["ExpectedActive"]
        elif command == "duplicate":
            names = _plan_ids()
            target = values["NewId"] in names
            unchanged = values["SourceId"] in names and not target
        elif command == "changename":
            plan = _current_plan(values["PlanId"])
            target = plan["name"] == values["Name"]
            unchanged = plan["name"] == values["ExpectedName"]
        elif command == "delete":
            plan = next(
                (item for item in _plans()
                 if item["id"] == values["PlanId"]),
                None,
            )
            target = plan is None
            unchanged = plan is not None and plan["name"] == values["ExpectedName"]
        elif command == "import":
            names = _plan_ids()
            target = values["NewId"] in names
            unchanged = not target
        elif command == "setvalue":
            current = _read_setting(
                values["PlanId"], values["GroupId"], values["SettingId"]
            )
            side = values["Side"]
            other = "Dc" if side == "Ac" else "Ac"
            expected_other = values["Expected" + other]
            target = (current.get(side + "Value") == values["Value"]
                      and current.get(other + "Value") == expected_other)
            unchanged = (current.get(side + "Value") == values["Expected" + side]
                         and current.get(other + "Value") == expected_other)
        elif command == "visibility":
            state = _read_attribute(values["GroupId"], values["SettingId"])
            target = state.get("Value") == values["TargetValue"]
            unchanged = state.get("Value") == values["ExpectedValue"]
        elif command in ("requests", "waketimers", "export"):
            # Read-only query: nothing can have changed.
            unchanged = True
        else:
            raise elevation.PrimitiveDenied(
                "授权命令不在白名单中。", code="validation"
            )
    except elevation.PrimitiveDenied as error:
        raise elevation.ElevationUnconfirmed(
            "普通权限写入返回权限拒绝后，无法读回目标状态；结果未确认。"
            "请刷新核对。"
        ) from error

    if target:
        raise elevation.ElevationUnconfirmed(
            "普通权限写入返回权限拒绝，但目标状态已改变；不会重复执行。"
            "请刷新核对。"
        )
    if not unchanged:
        raise elevation.OperationStateChanged(
            "目标状态在请求授权前已由其他来源改变，已停止写入。请刷新后重试。"
        )


def _validate_header(message: dict[str, Any], config: HelperConfig,
                     state: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    expected = {
        "Version", "SessionId", "Seq", "RequestId", "Expires", "Command",
        "Payload",
    }
    if not isinstance(message, dict) or set(message) != expected:
        raise ProtocolViolation("授权请求字段不完整或包含未知字段。")
    if message.get("Version") != elevation.PROTOCOL_VERSION:
        raise ProtocolViolation("授权协议版本不匹配。")
    if message.get("SessionId") != config.session_id:
        raise ProtocolViolation("授权会话标识不匹配。")
    if message.get("Expires") != config.expires:
        raise ProtocolViolation("授权会话过期时间不匹配。")
    if time.time() > config.expires:
        raise ProtocolViolation("授权会话已过期。")
    seq = message.get("Seq")
    if isinstance(seq, bool) or not isinstance(seq, int):
        raise ProtocolViolation("授权请求序号无效。")
    if seq != state["last_seq"] + 1:
        raise ProtocolViolation("授权请求序号不连续或已重放。")
    request_id = message.get("RequestId")
    try:
        uuid.UUID(request_id)
    except (ValueError, TypeError, AttributeError) as error:
        raise ProtocolViolation("授权请求标识无效。") from error
    if request_id in state["used"]:
        raise ProtocolViolation("授权请求标识已使用。")
    command = message.get("Command")
    if not isinstance(command, str) or not command:
        raise ProtocolViolation("授权命令无效。")
    payload = message.get("Payload")
    if not isinstance(payload, dict):
        raise ProtocolViolation("授权请求内容无效。")
    state["last_seq"] = seq
    state["used"].add(request_id)
    return request_id, command, payload


def _serve_channel(config: HelperConfig, channel, executor: Callable) -> int:
    """Validate and execute framed requests until the channel closes."""
    state = {"last_seq": 0, "used": set()}
    # Batch commands are stateful. Only this authenticated connection owns
    # their manifest, next step and undo history. No generic primitive access.
    if config.session.operation in ("saveBatch", "professional"):
        from core.power.batch_protocol import BoundCommands
        executor = BoundCommands(config.session, config.expires).execute
    elif config.session.operation == "draftCopy":
        executor = DraftCopyCommands(config.session).execute
    while time.time() <= config.expires:
        try:
            message = channel.read_frame()
        except (elevation.PipeClosed, EOFError, OSError):
            break
        except Exception:
            break
        try:
            request_id, command, payload = _validate_header(
                message, config, state
            )
        except ProtocolViolation as error:
            request_id = message.get("RequestId") if isinstance(
                message, dict) else ""
            if isinstance(request_id, str) and request_id:
                try:
                    channel.write_frame(elevation.response_message(
                        request_id, ok=False, code="protocol_error",
                        message=str(error),
                    ))
                except Exception:
                    pass
            break
        try:
            result = executor(config.session, command, payload)
            response = elevation.response_message(
                request_id, ok=True, result=result
            )
        except elevation.PrimitiveDenied as error:
            response = elevation.response_message(
                request_id, ok=False, code=error.code,
                message=str(error), unconfirmed=error.unconfirmed,
            )
        except Exception:
            response = elevation.response_message(
                request_id, ok=False, code="command_failed",
                message="授权进程执行命令失败，结果未确认。",
                unconfirmed=True,
            )
        try:
            channel.write_frame(response)
        except Exception:
            break
    return 0


def serve(config: HelperConfig, executor: Callable | None = None, *,
          self_terminate_on_expiry: bool = False,
          ready: threading.Event | None = None) -> int:
    """Run the one-instance pipe server until the parent closes the session."""
    executor = executor or execute_local
    try:
        pipe = elevation.create_server_pipe(config.pipe)
    except Exception as error:
        _error(f"无法创建授权通道：{error}")
        return 3
    watchdog = None
    if self_terminate_on_expiry:
        delay = max(1.0, config.expires - time.time())
        watchdog = threading.Timer(delay, _terminate_self)
        watchdog.daemon = True
        watchdog.start()
    try:
        if ready is not None:
            ready.set()
        if time.time() > config.expires:
            return 5
        try:
            elevation.connect_server_pipe(pipe)
        except Exception as error:
            _error(f"授权通道连接失败：{error}")
            return 3
        try:
            elevation.verify_client(
                pipe, config.session, config.session_id, config.parent_pid,
                config.parent_created,
            )
        except Exception as error:
            _error(f"授权通道对端校验失败：{error}")
            return 3
        return _serve_channel(config, PipeChannel(pipe), executor)
    finally:
        if watchdog is not None:
            watchdog.cancel()
        try:
            _kernel32_disconnect(pipe)
        except Exception:
            pass


def _kernel32_disconnect(pipe) -> None:
    try:
        elevation.disconnect_pipe(pipe)
    finally:
        elevation.close_handle(pipe)


def _terminate_self() -> None:
    elevation.terminate_current_process(5)


__all__ = [
    "HelperConfig", "parse_helper_args", "main", "serve", "execute_local",
    "assert_unchanged", "staging_path", "ALLOWED_COMMANDS",
]
