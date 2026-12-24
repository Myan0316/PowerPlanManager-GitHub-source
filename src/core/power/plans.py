"""Plan CRUD, backups and .pow import/export implemented in Python."""

import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from core.platform import elevation
from core.power import power_plans
from core.platform import privileged, system
from core.common.paths import (
    assert_plan_file,
    backups_directory,
    data_directory,
    resolve_plan_file,
)
from core.common.validation import resolve_guid, validate_plan_name

STAGING_DIRECTORY = "ElevationStaging"
STAGED_PLAN_NAME = "plan.pow"


def get_managed_plan(plan_id, expected_name=None):
    identifier = resolve_guid(plan_id)
    matches = [plan for plan in power_plans.list_plans() if plan["id"] == identifier]
    if len(matches) != 1:
        raise ValueError("目标电源计划已不存在或无法唯一识别。请刷新列表。")
    if expected_name is not None and matches[0]["name"] != expected_name:
        raise ValueError("计划名称已被其他程序修改，请刷新后重试。")
    return matches[0]


def _plan_ids():
    return {plan["id"] for plan in power_plans.list_plans()}


def _confirm_plan(plan_id, expected_name=None):
    try:
        return get_managed_plan(plan_id, expected_name)
    except Exception as error:
        raise elevation.ElevationUnconfirmed(
            "写入后无法从系统读回目标计划，结果未确认。请刷新核对。"
        ) from error


def export_plan(plan_id, path, overwrite=False, *, denied_export=None):
    plan = get_managed_plan(plan_id)
    full = resolve_plan_file(path)
    directory = full.parent
    if not directory.is_dir():
        raise ValueError("目标文件夹不存在。")
    if full.is_dir():
        raise ValueError("导出目标是文件夹。")
    exists = full.exists()
    if exists and not overwrite:
        raise ValueError("目标文件已存在；未得到覆盖确认。")
    temporary = directory / (uuid.uuid4().hex + ".pow")
    try:
        try:
            system.powercfg("/export", str(temporary), plan["id"])
        except system.PowerCfgError as error:
            if (not error.access_denied or error.policy_denied or error.unconfirmed
                    or elevation.is_process_elevated()):
                raise
            # Export reads a bound plan; only the ordinary caller writes the
            # user-chosen destination. Discard any incomplete private output;
            # exporting does not change the source plan.
            temporary.unlink(missing_ok=True)
            from core.power.backup_export import decode_data
            if denied_export is not None:
                result = denied_export(plan["id"])
            else:
                config = elevation.SessionConfig(operation="export", plan_id=plan["id"])
                with elevation.ElevationClient(config) as client:
                    result = client.request("export", {"PlanId": plan["id"]})
            with temporary.open("xb") as stream:
                stream.write(decode_data(result))
        assert_plan_file(temporary)
        if full.exists() and not overwrite:
            raise ValueError("导出期间目标文件已出现，未覆盖。")
        try:
            if overwrite:
                os.replace(temporary, full)
            else:
                os.rename(temporary, full)
        except OSError as error:
            raise RuntimeError(f"导出文件未能安全发布：{error}") from error
        assert_plan_file(full)
        return str(full)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def backup_plan(plan, backup_root=None, *, denied_export=None):
    identifier = resolve_guid(plan["id"])
    root = Path(backup_root) if backup_root is not None else backups_directory()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RuntimeError(f"无法创建备份目录：{error}") from error
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    name = f"{identifier}-{stamp}-{uuid.uuid4().hex}.pow"
    if denied_export is None:
        return export_plan(identifier, str(root / name))
    return export_plan(identifier, str(root / name), denied_export=denied_export)


def copy_plan(source_id, name):
    validate_plan_name(name)
    plan = get_managed_plan(source_id)
    new_id = str(uuid.uuid4())
    if new_id in _plan_ids():
        raise RuntimeError("新 GUID 意外冲突，请重试。")
    try:
        with privileged.open_session(
                "copy", plan_id=plan["id"], new_id=new_id, name=name
        ) as session:
            session.duplicate(plan["id"], new_id)
            copied = _confirm_plan(new_id)
            session.rename(new_id, name, copied["name"])
            return _confirm_plan(new_id, name)
    except elevation.ElevationError as error:
        raise error.with_context(
            f"创建流程未完整完成。请刷新检查新 GUID {new_id}；"
            "可能已经生成副本，程序不会自动删除它。"
        ) from error
    except Exception as error:
        raise RuntimeError(
            f"创建流程未完整完成。请刷新检查新 GUID {new_id}；"
            "可能已经生成副本，程序不会自动删除它。\n"
            f"{error}"
        ) from error


def rename_plan(plan_id, name, expected_name, backup_root=None):
    validate_plan_name(name)
    if not isinstance(expected_name, str):
        raise ValueError("计划名称已被其他程序修改，请刷新后重试。")
    plan = get_managed_plan(plan_id, expected_name)
    if plan["name"] == name:
        return plan, None
    backup = backup_plan(plan, backup_root)
    plan = get_managed_plan(plan["id"], expected_name)
    try:
        with privileged.open_session(
                "rename", plan_id=plan["id"], name=name
        ) as session:
            session.rename(plan["id"], name, expected_name)
        return _confirm_plan(plan["id"], name), backup
    except elevation.ElevationError as error:
        raise error.with_context(
            f"重命名未得到完整确认。请刷新核对；备份：{backup}"
        ) from error
    except Exception as error:
        raise RuntimeError(
            f"重命名未得到完整确认。请刷新核对；备份：{backup}\n{error}"
        ) from error


def delete_plan(plan_id, expected_name, backup_root=None):
    if not isinstance(expected_name, str):
        raise ValueError("计划名称已被其他程序修改，请刷新后重试。")
    plan = get_managed_plan(plan_id, expected_name)
    current = power_plans.list_plans()
    if len(current) <= 1:
        raise ValueError("不能删除系统的最后一个电源计划。")
    if power_plans.get_active_plan_id() == plan["id"]:
        raise ValueError("不能删除当前活动计划，请先手动切换。")
    backup = backup_plan(plan, backup_root)
    plan = get_managed_plan(plan["id"], expected_name)
    current = power_plans.list_plans()
    if len(current) <= 1 or power_plans.get_active_plan_id() == plan["id"]:
        raise RuntimeError(f"备份期间计划状态已变化，已取消删除。备份：{backup}")
    try:
        with privileged.open_session(
                "delete", plan_id=plan["id"]
        ) as session:
            session.delete(plan["id"], expected_name)
        try:
            remaining = _plan_ids()
        except Exception as error:
            raise elevation.ElevationUnconfirmed(
                "删除后无法读回计划列表，结果未确认。请刷新核对。"
            ) from error
        if plan["id"] in remaining:
            raise elevation.ElevationUnconfirmed(
                "删除命令返回后目标计划仍然存在，结果未确认。"
            )
        return backup
    except elevation.ElevationError as error:
        raise error.with_context(
            f"删除未得到完整确认，请刷新核对。备份：{backup}"
        ) from error
    except Exception as error:
        raise RuntimeError(
            f"删除未得到完整确认，请刷新核对。备份：{backup}\n{error}"
        ) from error


def _stage_import_file(source):
    staging_id = uuid.uuid4().hex
    directory = data_directory() / STAGING_DIRECTORY / staging_id
    staged = directory / STAGED_PLAN_NAME
    try:
        directory.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source, staged)
        assert_plan_file(staged)
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return staging_id, directory


def import_plan(path):
    full = resolve_plan_file(path)
    assert_plan_file(full)
    new_id = str(uuid.uuid4())
    if new_id in _plan_ids():
        raise RuntimeError("新 GUID 意外冲突，请重试。")
    staging_id, directory = _stage_import_file(full)
    try:
        with privileged.open_session(
                "import", new_id=new_id, staging_id=staging_id
        ) as session:
            session.import_plan(new_id, staging_id)
            return _confirm_plan(new_id)
    except elevation.ElevationError as error:
        raise error.with_context(
            f"导入未得到完整确认，请刷新检查新 GUID {new_id}。"
            "程序不会覆盖或自动启用已有计划。"
        ) from error
    except Exception as error:
        raise RuntimeError(
            f"导入未得到完整确认，请刷新检查新 GUID {new_id}。"
            "程序不会覆盖或自动启用已有计划。\n"
            f"{error}"
        ) from error
    finally:
        shutil.rmtree(directory, ignore_errors=True)


__all__ = [
    "get_managed_plan",
    "export_plan",
    "backup_plan",
    "copy_plan",
    "rename_plan",
    "delete_plan",
    "import_plan",
]
