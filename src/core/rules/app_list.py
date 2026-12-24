"""Portable process names. This format never contains or launches programs."""
import json
import os
from pathlib import Path
import uuid

from core.common import app_settings

FORMAT = "PowerPlanManager.AppList"
VERSION = 1
MAX_BYTES = 64 * 1024


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("名单中有重复字段。")
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError("名单中含非法数字。")


def load(path):
    if Path(path).suffix.lower() != ".json":
        raise ValueError("请选择 JSON 应用名单。")
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("应用名单不能超过 64 KiB。")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields,
                           parse_constant=_invalid_number)
    except UnicodeError as error:
        raise ValueError("请使用 UTF-8 编码的 JSON 名单。") from error
    except json.JSONDecodeError as error:
        raise ValueError(f"名单第 {error.lineno} 行第 {error.colno} 列的 JSON 无效。") from error
    except RecursionError as error:
        raise ValueError("名单嵌套层级过多。") from error
    if not isinstance(value, dict) or set(value) != {"format", "version", "processes"}:
        raise ValueError("名单只能包含 format、version 和 processes 三个字段。")
    if (value["format"] != FORMAT or type(value["version"]) is not int
            or value["version"] != VERSION):
        raise ValueError("无法识别该名单的格式或版本。")
    if not isinstance(value["processes"], list) or not value["processes"]:
        raise ValueError("名单中没有应用，请检查 processes 列表。")
    return value["processes"]


def preview(existing, incoming):
    """Report both choices against the same draft, preserving source order."""
    if not isinstance(incoming, list) or not incoming:
        raise ValueError("请先选择或填写要添加的应用。")
    old = app_settings.validate_autoswitch({"Processes": existing})["Processes"]
    unique, additions, errors = {}, {}, []
    for index, raw in enumerate(incoming, 1):
        try:
            name = app_settings.validate_process_name(raw)
        except ValueError:
            errors.append(index)
            continue
        unique.setdefault(name, index)
        if name not in old:
            additions.setdefault(name, index)
    removed = [name for name in old if name not in unique]

    def choice(replace):
        names = list(unique) if replace else old + list(additions)
        maximum = app_settings.MAX_PROCESSES
        overflow = unique[names[maximum]] if len(names) > maximum else None
        return {"count": len(names), "overflow": overflow,
                "names": [] if errors or overflow else names,
                "removed": removed if replace else []}

    return {"merge": choice(False), "replace": choice(True),
            "added": list(additions), "invalid": errors,
            "duplicates": len(incoming) - len(errors) - len(additions)}


def export(names, path, overwrite=False):
    processes = app_settings.validate_autoswitch({"Processes": names})["Processes"]
    if not processes:
        raise ValueError("请至少选择一个应用。")
    data = json.dumps({"format": FORMAT, "version": VERSION, "processes": processes},
                      ensure_ascii=False, indent=2).encode("utf-8")
    target = Path(path)
    if target.suffix.lower() != ".json" or len(data) > MAX_BYTES:
        raise ValueError("只能导出不超过 64 KiB 的 JSON 应用名单。")
    temporary = target.with_name(uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
        # On Windows rename refuses to overwrite a newly appeared file.
        if overwrite:
            os.replace(temporary, target)
        else:
            os.rename(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return len(processes)

