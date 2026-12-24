"""Windows hidden-setting attributes: read, reveal and conflict-checked restore."""

import ctypes
import json
import os
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import winreg

from core.platform import elevation, privileged
from core.power import settings
from core.common.paths import visibility_backups_directory
from core.common.validation import UINT32_MAX, parse_powercfg_number, resolve_guid

SETTINGS_KEY = r"SYSTEM\CurrentControlSet\Control\Power\PowerSettings"
UNGROUPED_GROUP = "fea3413e-7e05-4911-9a71-700331f1c294"
VIEW_64 = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
MUTEX_NAME = r"Local\PowerPlanManager.Visibility"
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080
WAIT_TIMEOUT = 0x00000102
MAX_RECORD_SIZE = 16384

KIND_NAMES = {
    winreg.REG_NONE: "None",
    winreg.REG_SZ: "String",
    winreg.REG_EXPAND_SZ: "ExpandString",
    winreg.REG_BINARY: "Binary",
    winreg.REG_DWORD: "DWord",
    winreg.REG_DWORD_BIG_ENDIAN: "DWordBigEndian",
    winreg.REG_LINK: "Link",
    winreg.REG_MULTI_SZ: "MultiString",
    winreg.REG_RESOURCE_LIST: "ResourceList",
    winreg.REG_FULL_RESOURCE_DESCRIPTOR: "FullResourceDescriptor",
    winreg.REG_RESOURCE_REQUIREMENTS_LIST: "ResourceRequirementsList",
    winreg.REG_QWORD: "QWord",
}


class NativeWriteError(RuntimeError):
    """Structured PowerWriteSettingAttributes failure (Win32 error code)."""

    def __init__(self, winerror, message):
        super().__init__(message)
        self.winerror = int(winerror)


class _Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]


def _system32_dll(name):
    root = os.environ.get("SystemRoot")
    if root:
        candidate = Path(root) / "System32" / name
        if candidate.is_file():
            return ctypes.WinDLL(str(candidate))
    raise RuntimeError(f"无法定位系统组件：{name}")


def _powrprof():
    return _system32_dll("powrprof.dll")


def _kernel32():
    return _system32_dll("kernel32.dll")


def _guid(value):
    return _Guid.from_buffer_copy(UUID(value).bytes_le)


def get_attribute_state(group_id, setting_id):
    """Read one registry node; never merge the group and setting masks."""
    group = resolve_guid(group_id)
    setting = resolve_guid(setting_id) if setting_id else ""
    if group == UNGROUPED_GROUP and not setting:
        return {
            "GroupId": group, "SettingId": "", "Exists": False,
            "Kind": "Missing", "Value": None, "Hidden": False,
        }
    # The ungrouped pseudo-group has no registry node of its own: its settings
    # live directly under PowerSettings. Reading group\setting there fails.
    path = SETTINGS_KEY if group == UNGROUPED_GROUP else SETTINGS_KEY + "\\" + group
    if setting:
        path += "\\" + setting
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, VIEW_64)
    except FileNotFoundError as error:
        raise RuntimeError("该设置节点不存在，请刷新。") from error
    except OSError as error:
        raise RuntimeError(f"无法读取显示属性：{error}") from error
    try:
        try:
            raw, kind_id = winreg.QueryValueEx(key, "Attributes")
            exists = True
        except FileNotFoundError:
            raw, kind_id, exists = None, winreg.REG_NONE, False
        kind = KIND_NAMES.get(kind_id, str(kind_id)) if exists else "Missing"
        value = int(raw) & UINT32_MAX if exists and kind == "DWord" else None
        return {
            "GroupId": group,
            "SettingId": setting,
            "Exists": exists,
            "Kind": kind,
            "Value": value,
            "Hidden": kind == "DWord" and bool(value & 1),
        }
    finally:
        key.Close()


def get_machine_id():
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, VIEW_64
        )
    except OSError as error:
        raise RuntimeError("无法确认本机标识，已停止属性修改。") from error
    try:
        value, _ = winreg.QueryValueEx(key, "MachineGuid")
    except OSError as error:
        raise RuntimeError("无法确认本机标识，已停止属性修改。") from error
    finally:
        key.Close()
    if not value:
        raise RuntimeError("无法确认本机标识，已停止属性修改。")
    return str(value)


def write_attribute_value(group_id, setting_id, value):
    group = _guid(resolve_guid(group_id))
    setting = _guid(resolve_guid(setting_id)) if setting_id else None
    function = _powrprof().PowerWriteSettingAttributes
    function.argtypes = [
        ctypes.POINTER(_Guid), ctypes.POINTER(_Guid), wintypes.DWORD
    ]
    function.restype = wintypes.DWORD
    setting_pointer = ctypes.byref(setting) if setting is not None else None
    result = function(ctypes.byref(group), setting_pointer, int(value) & UINT32_MAX)
    if result:
        raise NativeWriteError(
            result, f"显示属性未写入（系统错误 {result}）。"
        )


@contextmanager
def visibility_lock():
    kernel32 = _kernel32()
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        raise RuntimeError("无法创建显示属性互斥锁。")
    acquired = False
    try:
        result = kernel32.WaitForSingleObject(handle, 0)
        if result == WAIT_TIMEOUT:
            raise RuntimeError("另一个窗口正在修改显示属性，请稍后再试。")
        if result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            raise RuntimeError("无法获取显示属性互斥锁。")
        acquired = True
        yield
    finally:
        if acquired:
            kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)


def assert_attribute_snapshot(actual, expected):
    if (
        actual.get("Exists") != expected.get("Exists")
        or actual.get("Kind") != expected.get("Kind")
        or actual.get("Value") != expected.get("Value")
    ):
        raise RuntimeError("显示属性已被其他程序改变，已停止覆盖。请刷新后重试。")


def write_visibility_record(record, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        pending.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(pending, path)
    finally:
        if pending.exists():
            try:
                pending.unlink()
            except OSError:
                pass


def read_visibility_record(path, backup_root=None):
    root = Path(backup_root) if backup_root is not None else visibility_backups_directory()
    full = Path(path).resolve()
    root = root.resolve()
    full_text = os.path.normcase(str(full))
    root_text = os.path.normcase(str(root))
    if (
        full_text == root_text
        or not full_text.startswith(root_text + os.sep)
        or full.suffix.lower() != ".json"
    ):
        raise ValueError("恢复文件不在本程序的显示属性备份目录中。")
    if full.stat().st_size > MAX_RECORD_SIZE:
        raise ValueError("显示属性备份过大。")
    try:
        record = json.loads(full.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("显示属性备份无效，不能恢复。") from error
    if not isinstance(record, dict):
        raise ValueError("显示属性备份无效，不能恢复。")
    if record.get("Schema") != 1 or record.get("Machine") != get_machine_id():
        raise ValueError("备份格式不支持或来自其他电脑，不能恢复。")
    resolve_guid(record.get("GroupId"))
    if record.get("SettingId"):
        resolve_guid(record.get("SettingId"))
    before = parse_powercfg_number(record.get("Before"))
    after = parse_powercfg_number(record.get("After"))
    if (
        before is None
        or after is None
        or (before & 1) != 1
        or after != (before & 0xFFFFFFFE)
        or record.get("Kind") != "DWord"
        or record.get("Phase") not in ("Prepared", "Applied", "Restored")
    ):
        raise ValueError("显示属性备份无效，不能恢复。")
    normalized = dict(record)
    normalized["Before"] = before
    normalized["After"] = after
    return normalized


def enable_visibility(snapshot, display_name, backup_root=None):
    if not isinstance(snapshot, dict):
        raise ValueError("显示属性状态无效，请刷新后重试。")
    group = resolve_guid(snapshot.get("GroupId"))
    setting = resolve_guid(snapshot.get("SettingId")) if snapshot.get("SettingId") else ""
    root = Path(backup_root) if backup_root is not None else visibility_backups_directory()
    with visibility_lock():
        now = get_attribute_state(group, setting)
        assert_attribute_snapshot(now, snapshot)
        if now["Kind"] != "DWord" or not now["Hidden"]:
            raise RuntimeError("该节点没有可解除的隐藏标志；属性缺失或类型异常时不会创建或改写。")
        after = now["Value"] & 0xFFFFFFFE
        record = {
            "Schema": 1,
            "Machine": get_machine_id(),
            "GroupId": now["GroupId"],
            "SettingId": now["SettingId"],
            "Name": display_name,
            "Kind": now["Kind"],
            "Before": now["Value"],
            "After": after,
            "Phase": "Prepared",
            "Created": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        path = root / (uuid.uuid4().hex + ".json")
        write_visibility_record(record, path)
        assert_attribute_snapshot(get_attribute_state(now["GroupId"], now["SettingId"]), now)
        try:
            with privileged.open_session(
                    "visibility", group_id=now["GroupId"],
                    setting_id=now["SettingId"],
            ) as session:
                session.set_visibility("clear", now["Value"], after)
            try:
                readback = get_attribute_state(now["GroupId"], now["SettingId"])
            except Exception as error:
                raise elevation.ElevationUnconfirmed(
                    f"写入后无法读回显示属性，结果未确认。请刷新核对。\n{error}"
                ) from error
            if readback["Kind"] != "DWord" or readback["Value"] != after:
                raise elevation.ElevationUnconfirmed(
                    "写入后显示属性未得到确认，结果未确认。请刷新核对。"
                )
            record["Phase"] = "Applied"
            write_visibility_record(record, path)
        except elevation.ElevationError as error:
            raise error.with_context(f"属性备份：{path}") from error
        except Exception as error:
            raise RuntimeError(f"{error}\n属性备份：{path}") from error
        return str(path)


def restore_visibility(path, backup_root=None):
    with visibility_lock():
        record = read_visibility_record(path, backup_root)
        if record["Phase"] == "Restored":
            raise RuntimeError("这份属性备份已经恢复。")
        now = get_attribute_state(record["GroupId"], record.get("SettingId", ""))
        if now["Kind"] != "DWord" or now["Value"] != record["After"]:
            raise RuntimeError(
                "当前属性与本程序修改后的状态不同，不能覆盖外部改动。"
            )
        try:
            with privileged.open_session(
                    "visibility", group_id=record["GroupId"],
                    setting_id=record.get("SettingId", ""),
            ) as session:
                session.set_visibility(
                    "restore", now["Value"], record["Before"]
                )
            try:
                readback = get_attribute_state(record["GroupId"], record.get("SettingId", ""))
            except Exception as error:
                raise elevation.ElevationUnconfirmed(
                    f"恢复后无法读回显示属性，结果未确认。请刷新核对。\n{error}"
                ) from error
            if readback["Kind"] != "DWord" or readback["Value"] != record["Before"]:
                raise elevation.ElevationUnconfirmed(
                    "恢复后的属性未得到确认，结果未确认。请刷新核对。"
                )
            record["Phase"] = "Restored"
            write_visibility_record(record, Path(path))
        except elevation.ElevationError as error:
            # Bind recovery to the record that actually authorised this write,
            # not a second read of a file another process can replace.
            error.recovery_target = {
                "kind": "visibility", "group": resolve_guid(record["GroupId"]),
                "setting": resolve_guid(record["SettingId"]) if record.get("SettingId") else "",
            }
            raise


def visibility_entries(plan_id):
    data = settings.snapshot(plan_id, True)
    if data["SettingsError"]:
        raise ValueError(data["SettingsError"])
    groups = {}
    for setting in data["Settings"]:
        groups.setdefault(setting["GroupId"], []).append(setting)
    entries = []
    for group_id, group_settings in groups.items():
        group_state = None
        group_error = ""
        try:
            group_state = get_attribute_state(group_id, "")
        except Exception as error:
            group_error = str(error)
        group_name = group_settings[0]["GroupName"]
        if group_id != UNGROUPED_GROUP:
            entries.append({
                "Name": group_name,
                "GroupName": group_name,
                "Kind": "整个分类",
                "Snapshot": group_state,
                "ParentHidden": False,
                "Count": len(group_settings),
                "Error": group_error,
                "Key": group_id + "/",
            })
        parent_hidden = bool(group_state and group_state["Hidden"])
        for setting in group_settings:
            snapshot = None
            problem = ""
            try:
                snapshot = get_attribute_state(setting["GroupId"], setting["SettingId"])
            except Exception as error:
                problem = str(error)
            entries.append({
                "Name": setting["Name"],
                "GroupName": group_name,
                "Kind": "单个设置",
                "Snapshot": snapshot,
                "ParentHidden": parent_hidden,
                "Count": 1,
                "Error": problem,
                "Key": setting["GroupId"] + "/" + setting["SettingId"],
            })
    return entries


def visibility_data(plan_id, backup_root=None):
    entries = visibility_entries(plan_id)
    root = Path(backup_root) if backup_root is not None else visibility_backups_directory()
    records = {}
    invalid = 0
    if root.is_dir():
        def modified(item):
            try:
                return item.stat().st_mtime_ns
            except OSError:
                return 0

        files = sorted(root.glob("*.json"), key=modified)
        for file in files:
            try:
                record = read_visibility_record(file, root)
                if record["Phase"] != "Restored":
                    key = record["GroupId"] + "/" + record.get("SettingId", "")
                    records[key] = str(file)
            except Exception:
                invalid += 1
    return {"entries": entries, "records": records, "invalid": invalid}
