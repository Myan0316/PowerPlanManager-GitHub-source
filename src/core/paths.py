"""Program data locations, read from the environment on every call for tests."""

import os
from pathlib import Path

MAX_PLAN_FILE = 64 * 1024 * 1024
MIN_PLAN_FILE = 16


def local_app_data():
    value = os.environ.get("LOCALAPPDATA")
    if not value:
        raise RuntimeError("无法确定本机应用数据目录，未执行文件操作。")
    return Path(value)


def data_directory():
    return local_app_data() / "PowerPlanManager"


def backups_directory():
    return data_directory() / "Backups"


def visibility_backups_directory():
    return data_directory() / "VisibilityBackups"


def appearance_file():
    return data_directory() / "appearance.json"


def resolve_plan_file(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("文件路径无效。")
    full = os.path.abspath(value)
    # A colon after the drive prefix would be an alternate data stream.
    if Path(full).suffix.lower() != ".pow" or ":" in full[2:]:
        raise ValueError("请选择普通的 .pow 电源计划文件。")
    return Path(full)


def assert_plan_file(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"没有找到电源计划文件：{path}")
    size = path.stat().st_size
    if size < MIN_PLAN_FILE or size > MAX_PLAN_FILE:
        raise ValueError(f"电源计划文件大小异常：{size} 字节。")
    return size
