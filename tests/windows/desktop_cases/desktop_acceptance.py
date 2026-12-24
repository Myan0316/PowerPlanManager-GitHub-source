"""Exercise the final Windows EXE through its real accessible desktop UI.

This test uses UI Automation and ordinary mouse/keyboard/window-close actions.
It does not inject JavaScript, attach a debugger, invoke product internals, or
add a product test mode. The two disposable power plans are the only writable
plan targets. Run sequentially with other power tests on a disposable runner.

A complete run is 20 real launches, five of each close-action/auto-switch mode.
The trigger name is deliberately absent; matching-process switching belongs to
the separate power acceptance test. Missing UI Automation or notification-area
support is BLOCKED, never a synthetic pass. Only disposable CI collects editor
region screenshots; local runs rely on UI read-back and process evidence.
"""

import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
import uuid

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native


GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
REQUIRED_ROUNDS = 20
ROOT = Path(__file__).resolve().parents[3]
OVERFLOW_CLASSES = {"NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland"}
TRAY_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd"} | OVERFLOW_CLASSES
OVERFLOW_LABELS = {"Show hidden icons", "Show Hidden Icons", "显示隐藏的图标", "Hidden icon menu"}
SAFE_CONTROL_NAMES = {
    "普通模式", "专业模式", "高级设置", "设置", "常规", "关闭窗口时",
    "退出程序", "收入托盘", "自动切换", "启用自动切换", "添加应用", "输入进程名",
    "输入进程名，用逗号分隔", "添加", "应用运行时启用", "全部退出后",
    "保存规则", "已保存。", "完成", "‹ 返回", "关闭", "Close", "彻底退出",
    "计划与工具", "返回详情", "工具", "从预设创建", "从预设创建电源计划", "创建独立计划",
    "睡眠问题诊断", "重新诊断", "关闭屏幕", "使用精确秒数", "恢复原值", "仅保存此项",
    "1 项参数 · 1 个值", "启用此计划", "当前已启用", "未保存的修改",
    "Yes", "No", "OK", "Cancel", "确定", "确认", "是", "取消", "否",
}


class ICONINFO(C.Structure):
    _fields_ = [("fIcon", native.BOOL), ("xHotspot", native.DWORD),
                ("yHotspot", native.DWORD), ("hbmMask", native.HANDLE),
                ("hbmColor", native.HANDLE)]


class BITMAP(C.Structure):
    _fields_ = [("bmType", C.c_int32), ("bmWidth", C.c_int32),
                ("bmHeight", C.c_int32), ("bmWidthBytes", C.c_int32),
                ("bmPlanes", C.c_uint16), ("bmBitsPixel", C.c_uint16),
                ("bmBits", C.c_void_p)]


def prepare_token(win):
    """Use a verified Medium controller directly, or filter an elevated one."""
    caller = win.process_token()
    user = caller["_user_sid"]
    if native.medium_gate(caller, user):
        return None, user, caller, True
    token = None
    try:
        token = win.restricted_token()
        win.configure_default_dacl(token, user)
        actual = win.describe_token(token)
        if not native.medium_gate(actual, user):
            raise native.Blocked("Restricted token does not meet the same-account Medium gate.")
        return token, user, actual, False
    except Exception as error:
        win.close(token)
        raise native.Blocked(
            "The acceptance controller could not establish the required non-elevated child token. "
            "Run the controller from an elevated terminal of the same account; the tested application "
            "will still be required to run at Medium integrity. " + str(error)) from error


def wait_for(predicate, message, timeout=15, child=None):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if child:
            child.sample()
            if child.exited():
                child.wait(1)
                raise AssertionError("Application exited during " + message)
        try:
            value = predicate()
            if value:
                return value
        except (AssertionError, native.Blocked):
            raise
        except Exception as error:
            last = type(error).__name__
        time.sleep(0.1)
    detail = " (last provider error: " + last + ")" if last else ""
    raise native.Blocked("Timed out waiting for " + message + detail)


class TestPlans:
    """Own exactly two explicit GUIDs and restore before deleting them."""

    def __init__(self, directory, record):
        self.directory, self.record = directory, record
        self.exe = Path(os.environ["SystemRoot"]) / "System32" / "powercfg.exe"
        self.owned = []
        self.original_active = None
        self.original = {}
        self.copies = []
        self.suffix = uuid.uuid4().hex[:10]

    def command(self, *arguments):
        result = subprocess.run([str(self.exe), *map(str, arguments)],
                                capture_output=True, timeout=30,
                                creationflags=0x08000000)
        if result.returncode:
            # No raw output (plan names or private paths) enters shared logs.
            raise RuntimeError("powercfg " + str(arguments[0]) +
                               " failed with exit " + str(result.returncode))
        return result.stdout

    @staticmethod
    def text(raw):
        return raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
                          else "utf-8", errors="replace")

    def listing(self):
        return set(value.lower() for value in GUID.findall(self.text(self.command("/list"))))

    def active(self):
        found = GUID.findall(self.text(self.command("/getactivescheme")))
        if len(found) != 1:
            raise RuntimeError("Could not identify one active plan GUID.")
        return found[0].lower()

    def query_hash(self, identifier):
        return hashlib.sha256(self.command("/qh", identifier)).hexdigest()

    def setup(self):
        self.original_active = self.active()
        identifiers = self.listing()
        if self.original_active not in identifiers:
            raise native.Blocked("Active power plan is not present in the baseline list.")
        self.original = {identifier: self.query_hash(identifier) for identifier in identifiers}
        backup = self.directory / "original-active.pow"
        self.command("/export", backup, self.original_active)
        if not backup.is_file() or not backup.stat().st_size:
            raise AssertionError("Baseline backup was not created.")
        self.record.update(original_active=self.original_active,
                           original_plan_hashes=self.original,
                           original_backup_sha256=hashlib.sha256(backup.read_bytes()).hexdigest(),
                           owned_guids=self.owned)
        for letter in ("A", "B"):
            identifier = str(uuid.uuid4())
            if identifier in self.listing():
                raise AssertionError("Generated test GUID unexpectedly exists.")
            # Register ownership before the command; even an uncertain result
            # is cleaned only if this exact newly generated GUID exists.
            self.owned.append(identifier)
            name = "PPM acceptance " + self.suffix + " " + letter
            self.command("/duplicatescheme", self.original_active, identifier)
            self.command("/changename", identifier, name)
            if identifier not in self.listing():
                raise AssertionError("Disposable test copy was not created.")
            self.copies.append({"id": identifier, "name": name})
        self.command("/setactive", self.copies[0]["id"])
        if self.active() != self.copies[0]["id"]:
            raise AssertionError("Disposable baseline did not become active.")

    def restore(self):
        if self.original_active is None:
            return
        # Never delete a plan while an unconfirmed test plan remains active.
        self.command("/setactive", self.original_active)
        if self.active() != self.original_active:
            raise AssertionError("Original active plan could not be restored; no copies deleted.")
        for identifier in self.owned:
            if identifier in self.listing():
                self.command("/delete", identifier)
        remaining = self.listing()
        unchanged = remaining == set(self.original) and all(
            self.query_hash(identifier) == digest for identifier, digest in self.original.items())
        self.record.update(restored_active=self.active(), original_plans_unchanged=unchanged,
                           owned_copies_remaining=sorted(set(self.owned) & remaining))
        if not unchanged or self.record["owned_copies_remaining"]:
            raise AssertionError("Power-plan cleanup or baseline verification failed.")


class DesktopUI:
    def __init__(self, win, child, exe, title, record, evidence):
        from pywinauto import Desktop
        self.desktop = Desktop(backend="uia")
        self.win, self.child, self.exe, self.title = win, child, exe, title
        self.record, self.evidence = record, evidence
        self.window = None
        self.hwnd = None
        self.tray_containers_seen = set()
        self.test_plan_names = set()

    @staticmethod
    def name(control):
        return str(control.element_info.name or "")

    def ready(self):
        def find():
            matches = self.win.windows(self.child.sample(), self.title)
            return matches[0] if len(matches) == 1 else None
        self.hwnd, _ = wait_for(find, "this instance's main window", 45, self.child)
        self.window = self.desktop.window(handle=self.hwnd).wrapper_object()
        self.window.set_focus()
        wait_for(lambda: self.matches("专业模式", "Button") or self.matches("高级设置", "Button"),
                 "workspace or legacy plan view", 30, self.child)
        if self.matches("专业模式", "Button"):
            self.click("专业模式")
            self.click("电源计划")
            self.record["professional_workspace"] = True
        self.control("高级设置", "Button", timeout=30)
        self.record["real_webview_controls_found"] = True
        return self.window

    def matches(self, name, kind=None, prefix=False, parent=None, visible=True):
        parent = parent or self.window
        controls = (parent.descendants(control_type=kind) if isinstance(kind, str)
                    else parent.descendants())
        return [control for control in controls
                if (not kind or isinstance(kind, str) or control.element_info.control_type in kind)
                if (not visible or control.is_visible()) and
                (self.name(control).startswith(name) if prefix else self.name(control) == name)]

    def control(self, name, kind=None, prefix=False, timeout=15):
        def find():
            from pywinauto.uia_defines import NoPatternInterfaceError
            matches = self.matches(name, kind, prefix, visible=False)
            if len(matches) != 1 or not matches[0].is_enabled():
                return None
            control = matches[0]
            if not control.is_visible():
                try:
                    control.iface_scroll_item.ScrollIntoView()
                except NoPatternInterfaceError:
                    control.set_focus()
            return control if control.is_visible() else None
        return wait_for(find, "accessible control: " + name, timeout, self.child)

    @staticmethod
    def invoke(control):
        from pywinauto.uia_defines import NoPatternInterfaceError
        try:
            control.invoke()
        except NoPatternInterfaceError:
            # Still a public accessibility/mouse action against this exact
            # previously resolved visible control, never an internal callback.
            control.click_input()

    def click(self, name, kind="Button", prefix=False):
        self.invoke(self.control(name, kind, prefix))

    def close_panel(self):
        def find():
            matches = {}
            for document in self.window.descendants(control_type="Document"):
                for button in self.matches("关闭", "Button", parent=document):
                    if button.is_enabled():
                        identity = button.element_info.runtime_id
                        if identity is None:
                            raise native.Blocked("Panel Close button has no UIA identity for disambiguation.")
                        identity = tuple(identity)
                        if not identity:
                            raise native.Blocked("Panel Close button has an empty UIA identity for disambiguation.")
                        matches[identity] = button
            # The native title-bar Close button may also be named 关闭 on a
            # Chinese desktop. Only a unique button inside WebView content is
            # a panel-close target; never fall back to the whole window.
            return next(iter(matches.values())) if len(matches) == 1 else None
        self.invoke(wait_for(find, "unique panel Close button in WebView document",
                             child=self.child))

    def text_present(self, fragment):
        return any(fragment in self.name(item) for item in self.window.descendants()
                   if item.is_visible())

    def select(self, label, value):
        control = self.control(label, "ComboBox")
        entry = {"label": label, "requested": value, "status": "WAITING_FOR_OPTION"}
        self.record.setdefault("selectors", []).append(entry)
        # pywinauto 0.6.9 select() immediately searches direct children after
        # expand(). Chromium creates its accessible popup asynchronously; wait
        # for the exact owned descendant rather than using that synchronous
        # WinForms/Qt shortcut or guessing a keyboard index.
        control.expand()
        retry_after = time.monotonic() + 1.5

        def find_option():
            nonlocal control
            if not control.is_expanded():
                if not entry.get("reopened") and time.monotonic() >= retry_after:
                    current = self.matches(label, "ComboBox")
                    if len(current) == 1 and current[0].is_enabled():
                        control = current[0]
                        if not control.is_expanded():
                            entry["reopened"] = True
                            control.expand()
                return None
            options = self.matches(value, "ListItem", parent=control, visible=False)
            entry["matching_option_count"] = len(options)
            if len(options) != 1 or not options[0].is_enabled():
                return None
            option = options[0]
            if not option.is_visible():
                from pywinauto.uia_defines import NoPatternInterfaceError
                try:
                    option.iface_scroll_item.ScrollIntoView()
                except NoPatternInterfaceError:
                    option.set_focus()
            rectangle = option.rectangle()
            return option if (option.is_visible() and rectangle.right > rectangle.left
                              and rectangle.bottom > rectangle.top) else None

        option = wait_for(find_option, "exact expanded option for " + label,
                          child=self.child)
        entry["status"] = "WAITING_FOR_READBACK"
        option.click_input()

        def selected():
            current = control.selected_text()
            entry["readback_sha256"] = hashlib.sha256(str(current).encode("utf-8")).hexdigest()
            entry["readback_matches_requested"] = current == value
            return current == value and not control.is_expanded()

        wait_for(selected, "selected option read-back for " + label, child=self.child)
        entry["status"] = "PASS"

    @staticmethod
    def input_value(control, numeric=False):
        from pywinauto.uia_defines import NoPatternInterfaceError
        try:
            value = str(control.iface_value.CurrentValue)
        except NoPatternInterfaceError:
            if not numeric:
                raise
            number = float(control.iface_range_value.CurrentValue)
            if not number.is_integer() or number < 0:
                return None
            value = str(int(number))
        if numeric and not re.fullmatch(r"\d+", value):
            return None  # Let the caller's bounded wait observe an in-flight edit.
        return value

    def numeric_value(self, label, *, prefix=False):
        # Chromium maps input[type=number] to UIA Spinner. Older providers can
        # expose an Edit instead. A parameter-pair prefix must still be unique.
        control = self.control(label, ("Spinner", "Edit"), prefix=prefix)
        return wait_for(lambda: self.input_value(control, numeric=True),
                        "numeric value through UIA: " + label, child=self.child)

    def set_text(self, label, value, numeric=False, *, prefix=False):
        kind = ("Spinner", "Edit") if numeric else "Edit"
        def unique_control():
            return self.control(label, kind, prefix=True) if prefix else self.control(label, kind)

        control = unique_control()
        control.set_focus()
        wait_for(control.has_keyboard_focus, "keyboard focus: " + label, child=self.child)

        def send(keys):
            if not control.has_keyboard_focus():
                raise native.Blocked("Lost keyboard focus: " + label)
            control.type_keys(keys, with_spaces=True, pause=0.03, set_foreground=False)

        def replace():
            send("^a")
            time.sleep(0.2)
            send(str(value))

        replace()
        # Only replace an uncommitted edit. Re-resolve the unique enabled
        # field and require continued focus; never replay Tab or Save.
        deadline = time.monotonic() + 2
        while self.input_value(control, numeric) != str(value):
            if not control.has_keyboard_focus():
                raise native.Blocked("Lost keyboard focus: " + label)
            if time.monotonic() >= deadline:
                control = unique_control()
                if self.input_value(control, numeric) != str(value):
                    if not control.has_keyboard_focus():
                        raise native.Blocked("Lost keyboard focus: " + label)
                    from pywinauto.uia_defines import NoPatternInterfaceError
                    self.record.setdefault("uia_edit_replacements", []).append(
                        "display-timeout-ac" if prefix else label)
                    try:
                        control.iface_value.SetValue(str(value))
                    except NoPatternInterfaceError:
                        if not numeric:
                            raise
                        control.iface_range_value.SetValue(float(value))
                    wait_for(lambda: self.input_value(control, numeric) == str(value),
                             "typed value: " + label, child=self.child)
                break
            time.sleep(0.1)
        send("{TAB}")
        wait_for(lambda: self.input_value(control, numeric) == str(value),
                 "keyboard edit read-back through UIA: " + label, child=self.child)
        return control

    def checkbox(self, label, wanted, *, switch=False):
        kind = ("CheckBox", "Button") if switch else "CheckBox"

        def state(control):
            return int(control.iface_toggle.CurrentToggleState) if switch else control.get_toggle_state()

        control = self.control(label, kind)
        shown = state(control)
        if shown not in (0, 1):
            raise native.Blocked("Indeterminate checkbox: " + label)
        if shown == int(wanted):
            return
        if switch:
            control.iface_toggle.Toggle()
        else:
            control.toggle()

        def confirmed():
            # Chromium can replace the provider or report its previous state
            # after Toggle returns. Observe the live control, never toggle twice.
            matches = self.matches(label, kind)
            return (len(matches) == 1 and matches[0].is_enabled()
                    and state(matches[0]) == int(wanted))

        wait_for(confirmed, "checkbox read-back: " + label, child=self.child)

    def configure(self, mode, plans, environment):
        self.test_plan_names.update(plan["name"] for plan in plans.copies)
        self.click("设置")
        self.click("常规")
        choice = "退出程序" if mode["close"] == "exit" else "收入托盘"
        if self.control("关闭窗口时", "ComboBox").selected_text() != choice:
            self.select("关闭窗口时", choice)
            wait_for(lambda: self.text_present("已保存。"), "saved close action", child=self.child)
        self.control("完成", "Button")
        if self.matches("‹ 返回", "Button"):
            self.click("‹ 返回")
        self.click("自动切换")
        self.checkbox("启用自动切换", mode["auto"], switch=True)
        trigger = "ppm_absent_" + plans.suffix + ".exe"
        self.click("添加应用")
        self.click("输入进程名")
        self.set_text("输入进程名，用逗号分隔", trigger)
        self.click("添加")
        self.control("移除 " + trigger, "Button")
        if self.control("应用运行时启用", "ComboBox").selected_text() != plans.copies[1]["name"]:
            self.select("应用运行时启用", plans.copies[1]["name"])
        self.click("保存规则")
        note = "已保存并启用，下一次检查会按新规则处理。" if mode["auto"] else "规则已保存，自动切换已关闭。"
        wait_for(lambda: self.text_present(note), "saved automatic switch rule", child=self.child)
        path = Path(environment["LOCALAPPDATA"]) / "PowerPlanManager" / "settings.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        if (saved["CloseAction"] != mode["close"] or saved["AutoSwitch"]["Enabled"] is not mode["auto"]
                or saved["AutoSwitch"]["TargetPlan"] != plans.copies[1]["id"]
                or saved["AutoSwitch"]["Processes"] != [trigger]):
            raise AssertionError("Saved settings do not match the exact close action and absent-trigger rule.")
        self.record["preferences_set_through_ui"] = True
        self.click("完成")
        self.control("高级设置", "Button")

    def tray_roots(self, include_hidden=False):
        roots = []
        for window in self.desktop.windows():
            info = window.element_info
            if info.class_name not in TRAY_CLASSES:
                continue
            if include_hidden or window.is_visible():
                roots.append(window)
                continue
            # Windows 11 can report the primary UIA Pane as offscreen even
            # with a visible HWND and visible notification buttons. A second
            # taskbar may still report visible. Never admit a hidden overflow.
            if (info.class_name not in OVERFLOW_CLASSES and info.handle
                    and self.win.user.IsWindowVisible(info.handle)
                    and any(item.is_visible() and item.is_enabled() and
                            str(item.element_info.class_name).startswith("SystemTray.")
                            for item in window.descendants(control_type="Button"))):
                roots.append(window)
                self.record["native_taskbar_visibility_confirmed"] = True
        return roots

    def main_window_icon_diagnostic(self):
        """Read icon metadata from the verified instance; never copy pixels.

        Win32 contracts:
        https://learn.microsoft.com/windows/win32/winmsg/wm-geticon
        https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-sendmessagetimeoutw
        https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-getclasslongptrw
        https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-geticoninfo
        https://learn.microsoft.com/windows/win32/api/winuser/ns-winuser-iconinfo
        https://learn.microsoft.com/windows/win32/api/wingdi/ns-wingdi-bitmap
        https://learn.microsoft.com/windows/win32/api/wingdi/nf-wingdi-getobjectw
        https://learn.microsoft.com/windows/win32/api/wingdi/nf-wingdi-deleteobject
        """
        record = {"completed": False, "queries": [],
                  "scope": "retained main-process identity and its main HWND only",
                  "proves_shell_registration": False}
        self.record["main_window_icon_diagnostic"] = record
        if not self.hwnd or not self.child.process or not self.child.job:
            record["reason"] = "No retained live-instance window is available."
            return
        if (C.sizeof(native.HANDLE), C.sizeof(ICONINFO), C.sizeof(BITMAP)) != (8, 32, 32):
            raise native.Blocked("Icon diagnostic structures do not match the Windows x64 ABI.")
        user = C.WinDLL("user32.dll", use_last_error=True, winmode=0x00000800)
        gdi = C.WinDLL("gdi32.dll", use_last_error=True, winmode=0x00000800)
        bindings = [
            (user, "SendMessageTimeoutW", [native.HANDLE, native.DWORD, C.c_size_t,
                C.c_ssize_t, native.DWORD, native.DWORD, C.POINTER(C.c_size_t)], C.c_ssize_t),
            (user, "GetClassLongPtrW", [native.HANDLE, C.c_int], C.c_size_t),
            (user, "GetIconInfo", [native.HANDLE, C.POINTER(ICONINFO)], native.BOOL),
            (gdi, "GetObjectW", [native.HANDLE, C.c_int, C.c_void_p], C.c_int),
            (gdi, "DeleteObject", [native.HANDLE], native.BOOL),
        ]
        for dll, name, arguments, result in bindings:
            function = getattr(dll, name)
            function.argtypes, function.restype = arguments, result

        def verify_identity():
            owner = native.DWORD()
            thread = self.win.user.GetWindowThreadProcessId(self.hwnd, C.byref(owner))
            checks = {
                "main_process_live": not self.child.exited(),
                "main_pid_still_in_retained_job": self.child.pid in self.child.pids(),
                "creation_time_matches_retained_process": self.win.creation_time(
                    self.child.process) == self.child.record["created"],
                "main_window_owned_by_retained_process": bool(thread) and owner.value == self.child.pid,
            }
            record["identity_checks"] = checks
            if not all(checks.values()):
                raise native.Blocked("The retained main window/process identity could not be verified.")
            return int(thread)

        original_thread = verify_identity()

        def check_window():
            if verify_identity() != original_thread:
                raise native.Blocked("The original main-window thread identity changed.")

        def describe_icon(handle, item):
            item["icon_present"] = bool(handle)
            if not handle:
                return
            information = ICONINFO()
            item["bitmaps"] = []
            try:
                C.set_last_error(0)
                ok = user.GetIconInfo(handle, C.byref(information))
                item["get_icon_info_succeeded"] = bool(ok)
                if not ok:
                    item.update(error_type="GetIconInfoFailed", winerror=C.get_last_error())
                    return
                item["is_icon"] = bool(information.fIcon)
                for kind, bitmap_handle in (("mask", information.hbmMask),
                                             ("color", information.hbmColor)):
                    bitmap = {"kind": kind, "present": bool(bitmap_handle)}
                    item["bitmaps"].append(bitmap)
                    if not bitmap_handle:
                        continue
                    metadata = BITMAP()
                    C.set_last_error(0)
                    size = gdi.GetObjectW(bitmap_handle, C.sizeof(metadata), C.byref(metadata))
                    bitmap["metadata_readable"] = size == C.sizeof(metadata)
                    if bitmap["metadata_readable"]:
                        # Mask height can be twice icon height for monochrome
                        # icons. Report bitmap dimensions without inferring pixels.
                        bitmap.update(width=int(metadata.bmWidth), height=int(metadata.bmHeight),
                                      planes=int(metadata.bmPlanes), bits_per_pixel=int(metadata.bmBitsPixel))
                    else:
                        bitmap.update(error_type="GetObjectFailed", winerror=C.get_last_error())
            finally:
                # GetIconInfo returns newly created bitmaps. Only those copies
                # are ours to release; the borrowed source HICON is never destroyed.
                copies = {value for value in (information.hbmMask, information.hbmColor) if value}
                results = [bool(gdi.DeleteObject(value)) for value in copies]
                item["returned_bitmap_count"] = len(copies)
                item["returned_bitmaps_deleted"] = all(results)
                if not all(results):
                    item["bitmap_cleanup_error_type"] = "DeleteObjectFailed"

        class_fallbacks = set()
        for kind, flag, class_index in (("small", 0, -34), ("big", 1, -14), ("small2", 2, -34)):
            check_window()
            value = C.c_size_t()
            item = {"source": "WM_GETICON", "kind": kind}
            record["queries"].append(item)
            C.set_last_error(0)
            ok = user.SendMessageTimeoutW(self.hwnd, 0x007F, flag, 0,
                                          0x0002 | 0x0020, 1000, C.byref(value))
            item["message_completed"] = bool(ok)
            if not ok:
                item.update(error_type="SendMessageTimeoutFailed", winerror=C.get_last_error())
                continue
            check_window()
            describe_icon(value.value, item)
            if not value.value:
                class_fallbacks.add(class_index)
        for index in sorted(class_fallbacks):
            check_window()
            item = {"source": "GetClassLongPtrW", "kind": "small" if index == -34 else "big"}
            record["queries"].append(item)
            C.set_last_error(0)
            value = user.GetClassLongPtrW(self.hwnd, index)
            error = C.get_last_error()
            check_window()
            if not value and error:
                item.update(error_type="GetClassLongPtrFailed", winerror=error)
            describe_icon(value, item)
        check_window()
        record["completed"] = True

    @staticmethod
    def diagnostic_patterns(control):
        from pywinauto.uia_defines import NoPatternInterfaceError
        result = {}
        for pattern in ("invoke", "legacy_iaccessible", "toggle", "selection_item"):
            try:
                if pattern == "legacy_iaccessible":
                    # pywinauto 0.6.9 exposes this public method, not an
                    # iface_legacy_iaccessible property.
                    control.legacy_properties()
                    result[pattern] = True
                else:
                    result[pattern] = bool(getattr(control, "iface_" + pattern))
            except NoPatternInterfaceError:
                result[pattern] = False
            except Exception as error:
                result[pattern] = {"provider_error": type(error).__name__}
        return result

    def notification_owner_diagnostic(self, root):
        """Read an observed shell window's owner token without changing it.

        HWND ownership: https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-getwindowthreadprocessid
        Token query: https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-openprocesstoken
        """
        record = {"status": "NOT_OBSERVED", "proves_shell_registration": False}
        process = None
        try:
            info = root.element_info
            if info.class_name not in TRAY_CLASSES or not info.handle:
                raise native.Blocked("No observed shell HWND is available.")
            record["container"] = info.class_name
            hwnd = info.handle
            owner = native.DWORD()
            thread = self.win.user.GetWindowThreadProcessId(hwnd, C.byref(owner))
            if not thread or not owner.value or not self.child.process:
                raise native.Blocked("Shell or retained application identity is unavailable.")
            # No VM read, termination, token adjustment, or ACL rights.
            process = self.win.check(self.win.kernel.OpenProcess(
                0x1000 | 0x00100000, False, owner.value), "OpenProcess(shell owner query)")
            created = self.win.creation_time(process)
            record.update(owner_pid=int(owner.value), owner_created=created, identity_checks={})

            def verify(stage):
                current_owner = native.DWORD()
                current_thread = self.win.user.GetWindowThreadProcessId(hwnd, C.byref(current_owner))
                checks = {
                    "window_owner_unchanged": current_thread == thread and current_owner.value == owner.value,
                    "owner_process_live": self.win.kernel.WaitForSingleObject(process, 0) == native.WAIT_TIMEOUT,
                    "owner_creation_unchanged": self.win.creation_time(process) == created,
                    "application_process_live": not self.child.exited(),
                    "application_creation_unchanged": self.win.creation_time(
                        self.child.process) == self.child.record["created"],
                    "application_still_in_job": self.child.pid in self.child.pids(),
                }
                record["identity_checks"][stage] = checks
                if not all(checks.values()):
                    raise native.Blocked("Observed shell/application identity changed during diagnosis.")

            verify("before")
            application = self.win.process_token(self.child.process)
            shell = self.win.process_token(process)

            def public(description):
                integrity = description["integrity"]
                if integrity not in {"Low", "Medium", "High"}:
                    integrity = {"S-1-16-0": "Untrusted", "S-1-16-8448": "MediumPlus",
                                 "S-1-16-16384": "System", "S-1-16-20480": "Protected"}.get(
                                     integrity, "UNKNOWN")
                return {"integrity": integrity, "elevated": bool(description["elevated"]),
                        "elevation_type": int(description["elevation_type"]),
                        "session_id": int(description["session_id"])}

            length = native.DWORD(32768)
            path = C.create_unicode_buffer(length.value)
            self.win.check(self.win.kernel.QueryFullProcessImageNameW(
                process, 0, path, C.byref(length)), "QueryFullProcessImageNameW(shell owner)")
            name = Path(path.value).name
            image = {"is_explorer": name.casefold() == "explorer.exe"}
            if image["is_explorer"]:
                image["name"] = "explorer.exe"
            else:
                image.update(name_sha256=hashlib.sha256(name.encode("utf-8")).hexdigest(),
                             name_length=len(name))
            verify("after")
            record.update(status="OBSERVED", image=image, shell_token=public(shell),
                          application_token=public(application),
                          same_account_as_application=shell["_user_sid"] == application["_user_sid"],
                          same_session_as_application=shell["session_id"] == application["session_id"])
        except Exception as error:
            # Private paths/SIDs and arbitrary exception messages stay local.
            record["error_type"] = type(error).__name__
            code = getattr(error, "winerror", None) or getattr(error, "errno", None)
            if isinstance(code, int):
                record["error_code"] = code
        finally:
            self.win.close(process)
        return record

    def notification_area_diagnostic(self, stage):
        """Describe only known shell containers; never collect other windows."""
        snapshots = self.record.setdefault("notification_area_diagnostics", [])
        if any(snapshot["stage"] == stage for snapshot in snapshots):
            return
        if len(snapshots) >= 6:
            snapshots.pop(0)  # Preserve a later failure instead of dropping it.
        snapshot = {"stage": stage, "controls": [], "limit": 200}
        snapshots.append(snapshot)
        safe_classes = TRAY_CLASSES | {
            "TrayNotifyWnd", "TrayClockWClass", "TrayShowDesktopButtonWClass",
            "MSTaskSwWClass", "MSTaskListWClass", "ReBarWindow32", "ToolbarWindow32",
            "SysPager", "Button", "Image", "TextBlock", "Grid", "ToggleButton",
        }
        safe_names = OVERFLOW_LABELS | {self.title, "Taskbar", "System tray"}
        try:
            roots = sorted(self.tray_roots(include_hidden=True), key=lambda root:
                           root.element_info.class_name not in OVERFLOW_CLASSES)
            snapshot["known_container_count"] = len(roots)
            for root in roots:
                owners = snapshot.setdefault("shell_owners", [])
                if len(owners) < 8:
                    owners.append(self.notification_owner_diagnostic(root))
                else:
                    snapshot["shell_owner_limit_reached"] = True
                try:
                    nodes = [root, *root.descendants()]
                except Exception as error:
                    snapshot.setdefault("container_provider_errors", []).append({
                        "container": root.element_info.class_name,
                        "provider_error": type(error).__name__,
                    })
                    continue
                for item in nodes:
                    if len(snapshot["controls"]) >= snapshot["limit"]:
                        snapshot["truncated"] = True
                        return
                    row = {"container": root.element_info.class_name}
                    snapshot["controls"].append(row)
                    try:
                        info = item.element_info
                        name, identity = self.name(item), info.runtime_id
                        class_name, automation_id = str(info.class_name or ""), str(info.automation_id or "")
                        rectangle = item.rectangle()
                        row.update(type=info.control_type,
                                   runtime_id=list(identity) if identity else None,
                                   visible=bool(item.is_visible()), enabled=bool(item.is_enabled()),
                                   rectangle=[rectangle.left, rectangle.top, rectangle.right, rectangle.bottom],
                                   name_sha256=hashlib.sha256(name.encode("utf-8")).hexdigest(),
                                   name_length=len(name),
                                   exact_application_title=name == self.title,
                                   application_title_prefix=name.startswith(self.title),
                                   class_sha256=hashlib.sha256(class_name.encode("utf-8")).hexdigest(),
                                   automation_id_sha256=hashlib.sha256(automation_id.encode("utf-8")).hexdigest(),
                                   automation_id_length=len(automation_id))
                        if name in safe_names:
                            row["name"] = name
                        if (name.startswith(self.title) or
                                (root.element_info.class_name in OVERFLOW_CLASSES and
                                 info.control_type in ("Button", "MenuItem", "ListItem", "Custom"))):
                            row["patterns"] = self.diagnostic_patterns(item)
                            if row["patterns"].get("legacy_iaccessible") is True:
                                try:
                                    legacy_name = str(item.legacy_properties()["Name"] or "")
                                    row["legacy_name"] = {
                                        "sha256": hashlib.sha256(legacy_name.encode("utf-8")).hexdigest(),
                                        "length": len(legacy_name),
                                        "exact_application_title": legacy_name == self.title,
                                        "application_title_prefix": legacy_name.startswith(self.title),
                                    }
                                except Exception as error:
                                    row["legacy_name_provider_error"] = type(error).__name__
                        if (class_name in safe_classes or
                                class_name.startswith(("SystemTray.", "Taskbar.", "Windows.UI."))):
                            row["class"] = class_name
                        parent = item.parent().element_info.runtime_id
                        row["parent_runtime_id"] = list(parent) if parent else None
                    except Exception as error:
                        row["provider_error"] = type(error).__name__
        except Exception as error:
            snapshot["provider_error"] = type(error).__name__

    def owned_popup_diagnostic(self, stage):
        """Inspect visible popups belonging to this instance's retained Job."""
        snapshots = self.record.setdefault("owned_popup_diagnostics", [])
        if any(snapshot["stage"] == stage for snapshot in snapshots):
            return
        if len(snapshots) >= 3:
            snapshots.pop(0)
        snapshot = {"stage": stage, "controls": [], "limit": 200}
        snapshots.append(snapshot)
        safe_names = SAFE_CONTROL_NAMES | self.test_plan_names | {self.title}
        try:
            windows = [window for window in self.owned_windows()
                       if window.element_info.handle != self.hwnd]
            snapshot["owned_popup_count"] = len(windows)
            for window in windows:
                try:
                    nodes = [window, *window.descendants()]
                except Exception as error:
                    snapshot.setdefault("window_provider_errors", []).append(type(error).__name__)
                    continue
                for item in nodes:
                    if len(snapshot["controls"]) >= snapshot["limit"]:
                        snapshot["truncated"] = True
                        return
                    row = {}
                    snapshot["controls"].append(row)
                    try:
                        info = item.element_info
                        name, identity = self.name(item), info.runtime_id
                        automation_id = str(info.automation_id or "")
                        class_name = str(info.class_name or "")
                        row.update(type=info.control_type,
                                   runtime_id=list(identity) if identity else None,
                                   visible=bool(item.is_visible()), enabled=bool(item.is_enabled()),
                                   name_sha256=hashlib.sha256(name.encode("utf-8")).hexdigest(),
                                   name_length=len(name),
                                   automation_id_sha256=hashlib.sha256(automation_id.encode("utf-8")).hexdigest(),
                                   class_sha256=hashlib.sha256(class_name.encode("utf-8")).hexdigest())
                        if name in safe_names:
                            row["name"] = name
                        if class_name == "#32768" or class_name.startswith("WindowsForms10."):
                            row["class"] = class_name
                        if info.control_type in ("MenuItem", "Button", "Custom"):
                            row["patterns"] = self.diagnostic_patterns(item)
                        parent = item.parent().element_info.runtime_id
                        row["parent_runtime_id"] = list(parent) if parent else None
                    except Exception as error:
                        row["provider_error"] = type(error).__name__
        except Exception as error:
            snapshot["provider_error"] = type(error).__name__

    def tray_failure_diagnostic(self, stage, error):
        self.record.setdefault("tray_lookup_failures", []).append({
            "stage": stage, "exception_type": type(error).__name__,
            "last_icon_match_count": self.record.get("last_icon_match_count"),
            "last_menu_match_count": self.record.get("last_menu_match_count"),
        })
        self.notification_area_diagnostic(stage)
        self.owned_popup_diagnostic(stage)

    def tray_entries(self):
        found = []
        for root in self.tray_roots():
            for item in root.descendants():
                if item.element_info.control_type in ("Button", "MenuItem") and item.is_visible():
                    name = self.name(item)
                    if name == self.title or name.startswith(self.title + "\n"):
                        found.append((root.element_info.class_name, item))
        return found

    def tray_matches(self):
        return [item for _, item in self.tray_entries()]

    def overflow_button(self):
        buttons = []
        for root in self.tray_roots():
            if root.element_info.class_name in OVERFLOW_CLASSES:
                continue
            buttons.extend(item for item in root.descendants(control_type="Button")
                           if self.name(item) in OVERFLOW_LABELS and item.is_visible()
                           and item.is_enabled())
        return buttons[0] if len(buttons) == 1 else None

    def show_tray_overflow(self, timeout=10, child=None):
        deadline = time.monotonic() + timeout

        def visible():
            return [root for root in self.tray_roots()
                    if root.element_info.class_name in OVERFLOW_CLASSES]

        def observed(roots):
            self.record["notification_overflow_containers_observed"] = sorted({
                root.element_info.class_name for root in roots})
            self.notification_area_diagnostic("overflow_visible")
            return roots

        roots = visible()
        if roots:
            return observed(roots)
        button = self.overflow_button()
        if button is None:
            self.notification_area_diagnostic("before_notification_area_focus")
            # Microsoft's documented Win+B shortcut only moves focus into the
            # notification area. Do not press Enter on an unverified focused
            # icon: it could belong to an unrelated user application.
            # https://support.microsoft.com/en-us/accessibility/windows/navigate-and-explore-the-windows-taskbar
            from pywinauto.keyboard import send_keys
            send_keys("{VK_LWIN down}b{VK_LWIN up}", vk_packet=False)
            self.record["notification_area_focus_shortcut_requested"] = "Win+B"
            try:
                button = wait_for(self.overflow_button,
                                  "unique named notification-overflow button after Win+B",
                                  max(0, min(3, deadline - time.monotonic())), child)
            finally:
                self.notification_area_diagnostic("after_notification_area_focus")
        self.invoke(button)
        return observed(wait_for(visible, "visible Windows notification overflow",
                                 max(0, deadline - time.monotonic()), child))

    def tray_icon(self, timeout=10):
        def unique():
            matches = self.tray_entries()
            self.record["last_icon_match_count"] = len(matches)
            return matches[0] if len(matches) == 1 else None
        try:
            if not self.tray_roots():
                raise native.Blocked("No accessible Windows notification area is available.")
            match = unique()
            if match is None:
                self.show_tray_overflow(timeout, self.child)
                retry_after = time.monotonic() + 1.5
                reopened = False

                def in_overflow():
                    nonlocal reopened
                    item = unique()
                    if (not reopened and self.record["last_icon_match_count"] == 0
                            and time.monotonic() >= retry_after
                            and not any(root.element_info.class_name in OVERFLOW_CLASSES
                                        for root in self.tray_roots())):
                        button = self.overflow_button()
                        if button is not None:
                            reopened = True
                            self.record["overflow_reopened_before_lookup"] = True
                            self.invoke(button)
                    return item

                match = wait_for(in_overflow, "this application's notification icon", timeout, self.child)
            container, item = match
            if self.record.get("native_taskbar_visibility_confirmed"):
                # Re-check the exact accessible button under the pointer
                # destination. Never click through a different foreground app.
                center = item.rectangle().mid_point()
                hit = self.desktop.from_point(center.x, center.y)
                wanted = item.element_info.runtime_id
                for _ in range(5):
                    if wanted and hit.element_info.runtime_id == wanted:
                        break
                    hit = hit.parent()
                    if hit is None:
                        raise native.Blocked("The notification icon is obscured.")
                else:
                    raise native.Blocked("The notification icon could not be hit-tested.")
                self.record["notification_icon_hit_tested"] = True
            self.tray_containers_seen.add(container)
            self.record["tray_icon_containers_observed"] = sorted(self.tray_containers_seen)
            return item
        except Exception as error:
            self.tray_failure_diagnostic("tray_icon_lookup_failed", error)
            raise

    def verify_tray_icon_removed(self, start):
        # A collapsed overflow is not evidence of deletion. Reopen the shell
        # container that actually exposed this icon before inspecting absence.
        deadline = start + 10
        overflow_was_used = bool(self.tray_containers_seen & OVERFLOW_CLASSES)
        if overflow_was_used or self.overflow_button() is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise native.Blocked("No time remained to inspect notification overflow cleanup.")
            self.show_tray_overflow(remaining)
            self.record["tray_overflow_visible_during_cleanup"] = True
        inspected = {root.element_info.class_name for root in self.tray_roots()}
        if not self.tray_containers_seen or not self.tray_containers_seen <= inspected:
            raise native.Blocked("An icon's original notification container is inaccessible after exit.")
        while time.monotonic() < deadline:
            # Fail closed if the shell collapses the inspected container while
            # a stale icon is being observed, instead of treating it as gone.
            visible = {root.element_info.class_name for root in self.tray_roots()}
            if not inspected <= visible:
                raise native.Blocked("A notification container closed before cleanup was verified.")
            if not self.tray_matches():
                self.record["tray_icon_cleanup_areas_inspected"] = sorted(inspected)
                self.record["tray_icon_disappeared"] = True
                return
            time.sleep(0.1)
        raise AssertionError("Application notification icon remained after exit.")

    def owned_windows(self):
        pids = set(self.child.sample())
        return [window for window in self.desktop.windows()
                if window.element_info.process_id in pids and window.is_visible()]

    def menu_snapshot(self, labels):
        # Resolve the marker and commands together. Never combine two popups
        # or accept the same label twice, even across different owned windows.
        found = {name: [] for name in ("设置", "彻底退出", *labels)}
        for window in self.owned_windows():
            for item in window.descendants(control_type="MenuItem"):
                name = self.name(item)
                if name in found and item.is_visible():
                    found[name].append((window, item))
        self.record["last_menu_match_count"] = len(found[labels[0] if labels else "设置"])
        if any(len(items) != 1 for items in found.values()):
            return None
        owner = found["设置"][0][0]
        if any(items[0][0] is not owner or not items[0][1].is_enabled()
               for items in found.values()):
            return None
        return {name: items[0][1] for name, items in found.items()}

    def open_tray_menu(self, *labels):
        try:
            self.tray_icon().click_input(button="right")
            retry_at = time.monotonic() + 2
            can_retry = True

            def observe():
                nonlocal can_retry
                menu = self.menu_snapshot(labels)
                if menu or not can_retry:
                    return menu
                # Never click again if a popup appeared, even if its commands
                # were ambiguous or disabled. Only the opening gesture can retry.
                if any(w.element_info.handle != self.hwnd for w in self.owned_windows()):
                    can_retry = False
                elif time.monotonic() >= retry_at:
                    can_retry = False
                    icon = self.tray_icon(timeout=3)
                    if not any(w.element_info.handle != self.hwnd for w in self.owned_windows()):
                        self.record["tray_menu_reopens"] = self.record.get("tray_menu_reopens", 0) + 1
                        icon.click_input(button="right")
                return None

            return wait_for(observe, "unique commands in one owned tray menu",
                            child=self.child)
        except Exception as error:
            self.record["requested_menu_labels_sha256"] = [
                hashlib.sha256(label.encode("utf-8")).hexdigest() for label in labels]
            self.tray_failure_diagnostic("tray_menu_open_failed", error)
            raise

    def tray_action(self, label):
        item = self.open_tray_menu(label)[label]
        if label == "彻底退出":
            # WinForms opens a synchronous native draft-confirmation dialog.
            # A UIA Invoke provider may wait for that modal handler to return;
            # a real mouse click leaves this controller able to answer it.
            item.click_input()
        else:
            self.invoke(item)

    @staticmethod
    def menu_checked(item):
        try:
            return bool(item.iface_toggle.CurrentToggleState)
        except Exception:
            try:
                return bool(int(item.legacy_properties()["State"]) & 0x10)
            except Exception as error:
                raise native.Blocked("Tray menu does not expose its checked state through accessibility.") from error

    def assert_tray_active(self, plans, active_index):
        labels = [plan["name"] for plan in plans.copies]
        menu = self.open_tray_menu(*labels)
        checked = [self.menu_checked(menu[label]) for label in labels]
        menu["设置"].type_keys("{ESC}")
        if checked != [active_index == 0, active_index == 1]:
            raise AssertionError("Tray checked plan disagrees with actual active GUID.")

    def exercise_tray(self, plans):
        self.tray_icon()
        self.record["tray_icon_observed"] = True
        self.tray_action(plans.copies[1]["name"])
        wait_for(lambda: plans.active() == plans.copies[1]["id"],
                 "real tray activation of disposable plan B", child=self.child)
        self.control(plans.copies[1]["name"] + "，当前启用", "Button", prefix=True)
        self.assert_tray_active(plans, 1)
        self.click(plans.copies[0]["name"], prefix=True)
        self.click("启用此计划")
        wait_for(lambda: plans.active() == plans.copies[0]["id"],
                 "real window activation of disposable plan A", child=self.child)
        self.assert_tray_active(plans, 0)
        self.record["tray_and_window_active_plan_synchronized"] = True
        self.exercise_workspace_tools()

    def restore_from_tray(self):
        self.tray_icon().double_click_input()
        wait_for(lambda: self.win.user.IsWindowVisible(self.hwnd) and not self.win.user.IsIconic(self.hwnd),
                 "double-click tray restore", child=self.child)
        self.record["tray_double_click_restored"] = True

    def exercise_workspace_tools(self):
        for command, title, ready in (("从预设创建", "从预设创建电源计划", "创建独立计划"),
                                      ("睡眠问题诊断", "排查无法睡眠或自动唤醒", "重新诊断")):
            # On narrow windows the plan/tool sidebar is a separate pane.
            entry = "工具" if command == "睡眠问题诊断" else command
            if not self.matches(entry, "Button"):
                self.click("计划与工具")
            self.click(entry)
            if entry != command:
                self.click(command)
            wait_for(lambda: self.text_present(title), "panel opened from workspace: " + command,
                     child=self.child)
            self.control(ready, "Button", timeout=45)
            self.close_panel()
            if self.matches("返回详情", "Button"):
                self.click("返回详情")
            self.control("高级设置", "Button")
            self.record.setdefault("workspace_tools_verified", []).append(command)

    def focused_display_labels(self):
        # The public “关闭屏幕” route opens the specific powercfg setting by
        # GUID and focuses its AC input. Use its actual, localized UIA name;
        # never choose the first numeric input in the settings list.
        def find():
            controls = [control for control in self.window.descendants()
                        if control.element_info.control_type in ("ComboBox", "Spinner", "Edit")
                        and control.is_visible() and control.is_enabled() and control.has_keyboard_focus()]
            if len(controls) != 1:
                return None
            match = re.fullmatch(r"(.+)，接通电源(?:，.*)?", self.name(controls[0]))
            if match:
                return (match[1] + "，接通电源", match[1] + "，使用电池")
            return None
        return wait_for(find, "focused AC field of the display-timeout row", child=self.child)

    def draft(self):
        self.click("关闭屏幕")
        self.display_ac, self.display_dc = self.focused_display_labels()
        self.checkbox("使用精确秒数", True)
        original = self.numeric_value(self.display_ac, prefix=True)
        wanted = str(int(original) + 60 if int(original) < 3600 else 600)
        self.set_text(self.display_ac, wanted, numeric=True, prefix=True)
        wait_for(lambda: self.text_present("1 项参数 · 1 个值"), "one real unsaved draft", child=self.child)
        self.record.update(draft_original=str(original), draft_edited=wanted)
        return wanted

    def close_request(self):
        # Use the title-bar close command. A bare WM_CLOSE can bypass the
        # WinForms UserClosing reason needed for the close-to-tray preference.
        self.win.check(self.win.user.PostMessageW(self.hwnd, 0x0112, 0xF060, 0),
                       "WM_SYSCOMMAND / SC_CLOSE")

    def answer_confirmation(self, accept, *, hide_to_tray=False):
        # Refuse the opposite operation's confirmation or an arbitrary OK
        # dialog. Both title and intent must be in the same owned native dialog.
        expected = ("收入托盘后，这些修改会保留。" if hide_to_tray else
                    "退出后这些修改将丢失。")
        def find():
            buttons = []
            for window in self.owned_windows():
                if (window.element_info.handle == self.hwnd
                        or self.name(window) != "未保存的修改"):
                    continue
                nodes = [window, *window.descendants()]
                if not any(expected in self.name(item) for item in nodes if item.is_visible()):
                    continue
                patterns = ((r"^(?:Yes|OK|确定|确认|是)(?:\s*\([&]?[A-Z]\))?$",)
                            if accept else
                            (r"^(?:No|Cancel|取消|否)(?:\s*\([&]?[A-Z]\))?$",))
                buttons.extend(item for item in nodes if item.is_visible() and item.is_enabled()
                               and item.element_info.control_type == "Button"
                               and any(re.match(pattern, self.name(item).replace("&", ""), re.I)
                                       for pattern in patterns))
            return buttons[0] if len(buttons) == 1 else None
        button = wait_for(find, "owned unsaved-change confirmation for " + (
            "hiding to tray" if hide_to_tray else "exiting"), 12, self.child)
        self.invoke(button)

    def screenshot(self, name):
        if not (os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"):
            # capture_as_image may read screen pixels, including another app
            # or a notification that covers our controls. A local desktop is
            # not a controlled screenshot surface, including self-hosted CI.
            # Preserve textual evidence without collecting any pixels. This
            # does not skip GUI checks.
            self.record.setdefault("screenshots_not_collected", []).append({
                "requested_file": name,
                "reason": "Screen-region capture is restricted to disposable GitHub-hosted CI to avoid collecting overlapping private content.",
            })
            return
        from pywinauto.win32structures import RECT
        self.window.set_focus()
        # Capture only the fixed editor controls and numeric draft values.
        # A full window could disclose the machine owner's other plan names,
        # so neither full-app nor desktop screenshots are collected here.
        labels = [(getattr(self, field, None), ("Spinner", "Edit"), True)
                  for field in ("display_ac", "display_dc")]
        labels += [("使用精确秒数", "CheckBox", False), ("恢复原值", "Button", False),
                   ("仅保存此项", "Button", False)]
        controls = []
        for label, kind, prefix in labels:
            matches = self.matches(label, kind, prefix=prefix) if label else []
            if len(matches) != 1:
                raise native.Blocked("No privacy-safe editor region is available for a screenshot.")
            controls.append(matches[0])
        boxes = [control.rectangle() for control in controls]
        box = RECT()
        box.left, box.top = min(item.left for item in boxes), min(item.top for item in boxes)
        box.right, box.bottom = max(item.right for item in boxes), max(item.bottom for item in boxes)
        image = self.window.capture_as_image(rect=box)
        if image is None:
            raise native.Blocked("The application window could not be captured.")
        target = self.evidence / name
        image.save(target)
        self.record.setdefault("screenshots", []).append(name)
        self.record["screenshot_scope"] = "editor controls and numeric values only"

    def exercise_close(self, mode, round_number):
        wanted = self.draft()
        self.screenshot(f"round-{round_number:02d}-draft.png")
        hide_to_tray = mode["close"] == "tray"
        self.close_request()
        self.answer_confirmation(False, hide_to_tray=hide_to_tray)
        wait_for(lambda: self.win.user.IsWindowVisible(self.hwnd),
                 "window remaining visible after cancellation", child=self.child)
        if self.numeric_value(self.display_ac, prefix=True) != wanted:
            raise AssertionError("Canceling close lost the unsaved draft.")
        self.record["cancel_close_preserved_draft"] = True
        start = time.monotonic()
        self.close_request()
        self.answer_confirmation(True, hide_to_tray=hide_to_tray)
        if hide_to_tray:
            wait_for(lambda: not self.win.user.IsWindowVisible(self.hwnd),
                     "close-to-tray hide", child=self.child)
            self.restore_from_tray()
            wait_for(lambda: self.win.user.IsWindowVisible(self.hwnd),
                     "tray restore", child=self.child)
            if self.numeric_value(self.display_ac, prefix=True) != wanted:
                raise AssertionError("Hiding and restoring lost the unsaved draft.")
            self.record["accepted_close_hid_to_tray"] = True
            self.record["tray_restore_preserved_draft"] = True
            # A real tray exit still has to ask about this unsaved draft.
            self.tray_action("彻底退出")
            self.answer_confirmation(False)
            if self.child.exited():
                raise AssertionError("Canceling tray exit nevertheless terminated the app.")
            self.record["cancel_tray_exit_preserved_instance"] = True
            start = time.monotonic()
            self.tray_action("彻底退出")
            self.answer_confirmation(True)
        else:
            self.record["accepted_close_exited"] = True
        code = self.child.wait(10)
        if code != 0:
            raise AssertionError("Application did not exit normally: " + str(code))
        if not self.child.clean_naturally(start):
            raise AssertionError("Instance processes survived for more than 10 seconds.")
        self.verify_tray_icon_removed(start)
        self.record["total_exit_and_icon_cleanup_seconds"] = round(time.monotonic() - start, 3)
        self.exit_started = start

    def diagnostic_tree(self):
        """Expose only fixed labels/owned plan names; hash all other text."""
        if self.window is None:
            return []
        result = []
        own_labels = {plan + suffix for plan in self.test_plan_names for suffix in
                      ("", "，当前启用", "，正在查看", "，当前启用，正在查看")}
        for item in self.window.descendants()[:250]:
            name = self.name(item)
            row = {"type": item.element_info.control_type,
                           "automation_id": item.element_info.automation_id,
                           "class": item.element_info.class_name,
                           "name_hash": hashlib.sha256(name.encode("utf-8")).hexdigest()[:12],
                           "name_length": len(name), "visible": bool(item.is_visible()),
                           "enabled": bool(item.is_enabled())}
            try:
                identity = item.element_info.runtime_id
                parent = item.parent()
                parent_identity = parent.element_info.runtime_id
                row.update(runtime_id=list(identity) if identity else None,
                           parent_runtime_id=list(parent_identity) if parent_identity else None,
                           parent_type=parent.element_info.control_type,
                           parent_name_hash=hashlib.sha256(self.name(parent).encode("utf-8")).hexdigest()[:12])
            except Exception as error:
                row["relationship_error"] = type(error).__name__
            if name in SAFE_CONTROL_NAMES or name in own_labels:
                row["name"] = name
            result.append(row)
        return result


def packaged_processes(win, executable):
    """Also notice an owned helper started outside the inherited UI job."""
    psapi = C.WinDLL("psapi", use_last_error=True)
    psapi.EnumProcesses.argtypes = [C.POINTER(native.DWORD), native.DWORD, C.POINTER(native.DWORD)]
    psapi.EnumProcesses.restype = native.BOOL
    count = 4096
    while count <= 65536:
        values = (native.DWORD * count)()
        used = native.DWORD()
        win.check(psapi.EnumProcesses(values, C.sizeof(values), C.byref(used)), "EnumProcesses")
        if used.value < C.sizeof(values):
            break
        count *= 2
    else:
        raise native.Blocked("Process inventory exceeded its bounded buffer.")
    result = []
    for pid in values[:used.value // 4]:
        process = win.kernel.OpenProcess(0x1000 | 0x00100000, False, pid)
        can_wait = bool(process)
        if not process:
            # Other applications may deny SYNCHRONIZE. A query-only fallback
            # is used solely to identify whether the inaccessible PID is ours.
            process = win.kernel.OpenProcess(0x1000, False, pid)
        if not process:
            continue
        try:
            size = native.DWORD(32768)
            path = C.create_unicode_buffer(size.value)
            if win.kernel.QueryFullProcessImageNameW(process, 0, path, C.byref(size)):
                if os.path.normcase(path.value) == os.path.normcase(str(executable)):
                    if not can_wait:
                        raise native.Blocked("Cannot establish liveness of an owned packaged process.")
                    state = win.kernel.WaitForSingleObject(process, 0)
                    if state == native.WAIT_OBJECT_0:
                        continue  # Exited objects can remain in EnumProcesses.
                    if state != native.WAIT_TIMEOUT:
                        win.check(False, "WaitForSingleObject(packaged inventory)")
                    result.append({"pid": int(pid), "created": win.creation_time(process)})
        finally:
            win.close(process)
    return result


def cleanup_packaged_processes(win, executable, record):
    """Failure cleanup for exact extracted-EXE instances outside the UI job."""
    survivors = packaged_processes(win, executable)
    if not survivors:
        return
    # This is failure teardown, after Child.close() may have requested an
    # asynchronous job termination. Its grace wait is never part of a normal
    # exit PASS and cannot extend the normal ten-second acceptance deadline.
    deadline = time.monotonic() + 10
    for survivor in survivors:
        process = win.kernel.OpenProcess(0x1000 | 0x00100000 | 0x1, False, survivor["pid"])
        can_terminate = bool(process)
        if not process:
            # Access to termination can disappear while a previous shutdown
            # finishes. Still wait on a query/synchronization handle if able.
            process = win.kernel.OpenProcess(0x1000 | 0x00100000, False, survivor["pid"])
        if not process:
            continue  # Re-enumeration below must prove it disappeared.
        try:
            state = win.kernel.WaitForSingleObject(process, 0)
            if state == native.WAIT_OBJECT_0:
                continue
            if state != native.WAIT_TIMEOUT:
                win.check(False, "WaitForSingleObject(cleanup inventory)")
            wait_start = time.monotonic()
            state = win.kernel.WaitForSingleObject(
                process, max(0, int((deadline - wait_start) * 1000)))
            record.setdefault("cleanup_process_waits", []).append({
                **survivor, "seconds": round(time.monotonic() - wait_start, 3),
                "exited_after_prior_shutdown": state == native.WAIT_OBJECT_0,
            })
            if state == native.WAIT_OBJECT_0:
                continue
            if state != native.WAIT_TIMEOUT:
                win.check(False, "WaitForSingleObject(prior shutdown)")
            # A terminating process can deny image queries before its handle
            # signals. Give the prior Job shutdown its grace period first;
            # only a survivor needs identity reads for further termination.
            try:
                length = native.DWORD(32768)
                image = C.create_unicode_buffer(length.value)
                win.check(win.kernel.QueryFullProcessImageNameW(
                    process, 0, image, C.byref(length)), "QueryFullProcessImageNameW(cleanup)")
                created = win.creation_time(process)
            except OSError as error:
                state = win.kernel.WaitForSingleObject(process, 1000)
                record.setdefault("cleanup_identity_read_races", []).append({
                    **survivor, "winerror": getattr(error, "winerror", None) or error.errno,
                    "exited_on_same_handle": state == native.WAIT_OBJECT_0,
                })
                if state == native.WAIT_OBJECT_0:
                    continue
                raise  # Access denied alone is never proof that a PID exited.
            if (os.path.normcase(image.value) != os.path.normcase(str(executable))
                    or created != survivor["created"]):
                raise AssertionError("Process identity changed before cleanup; no termination attempted.")
            state = win.kernel.WaitForSingleObject(process, 0)
            if state == native.WAIT_OBJECT_0:
                continue
            if state != native.WAIT_TIMEOUT:
                win.check(False, "WaitForSingleObject(before failure termination)")
            if not can_terminate:
                raise native.Blocked("An owned process remained alive without permission for failure cleanup.")
            record.setdefault("forced_packaged_cleanup", []).append(survivor)
            terminated = win.kernel.TerminateProcess(process, 125)
            error = C.get_last_error() if not terminated else None
            # A previously requested termination can complete between the
            # liveness check and TerminateProcess, which then reports access
            # denied. Only a signaled stable handle proves that race harmless.
            state = win.kernel.WaitForSingleObject(process, 10000)
            if not terminated and state != native.WAIT_OBJECT_0:
                raise OSError(error, "TerminateProcess(owned helper)")
            if state != native.WAIT_OBJECT_0:
                raise AssertionError("An exact owned helper could not be terminated for cleanup.")
        finally:
            win.close(process)
    if packaged_processes(win, executable):
        raise AssertionError("Owned packaged processes remained after failure cleanup.")


def run(archive, output, rounds):
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "desktop-acceptance.json"
    report = {"status": "BLOCKED", "commit": os.environ.get("GITHUB_SHA"),
              "zip_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
              "platform": platform.platform(), "required_rounds": REQUIRED_ROUNDS,
              "requested_rounds": rounds, "rounds": [], "power": {},
              "evidence_kind": "final EXE, real UI Automation, same-account restricted Medium token",
              "not_covered": ["standard-account logon", "real UAC accept/cancel",
                              "matching-process auto-switch matrix", "8-hour resource trend"]}
    win = token = plans = base = None
    try:
        win = native.Win32()
        if not win.desktop_state()["interactive_window_station"]:
            raise native.Blocked("No visible interactive Windows desktop.")
        try:
            import pywinauto
            from PIL import Image
            report["automation_version"] = pywinauto.__version__
        except ImportError as error:
            raise native.Blocked("pywinauto and Pillow are required for real desktop acceptance.") from error
        base = Path(tempfile.mkdtemp(prefix="ppm-desktop-", dir=output))
        extract = base / "中文 空格 便携包"
        extract.mkdir()
        exe, build, digest = native.extract_archive(archive, extract)
        report.update(version=build["version"], zip_sha256=digest)
        sys.path.insert(0, str(ROOT / "src"))
        from core.common.version import TITLE
        token, user, actual, inherit_token = prepare_token(win)
        report["token"] = native.public_token(actual, user)
        report["controller_launch_mode"] = ("inherit_verified_medium" if inherit_token
                                             else "restricted_token")
        plans = TestPlans(base, report["power"])
        try:
            plans.setup()
        except (OSError, RuntimeError) as error:
            raise native.Blocked(
                "The test controller could not prepare backed-up disposable power plans. "
                "An elevated controller may be required; the application will still run unelevated. "
                + str(error)) from error
        modes = [{"close": "exit", "auto": False}, {"close": "tray", "auto": False},
                 {"close": "exit", "auto": True}, {"close": "tray", "auto": True}]
        for number in range(1, rounds + 1):
            mode = modes[(number - 1) % len(modes)]
            entry = {"number": number, **mode, "status": "BLOCKED"}
            report["rounds"].append(entry)
            child = ui = None
            try:
                if packaged_processes(win, exe):
                    raise AssertionError("A previous instance of this extracted EXE is still alive.")
                plans.command("/setactive", plans.copies[0]["id"])
                environment = native.isolated_environment(base / f"profile-{number:02d}")
                child = native.Child(win, token, user, [str(exe)], environment, extract,
                                     inherit_token=inherit_token)
                entry["instance"] = child.record
                ui = DesktopUI(win, child, exe, TITLE, entry, output)
                ui.ready()
                ui.configure(mode, plans, environment)
                ui.exercise_tray(plans)
                ui.exercise_close(mode, number)
                outside = packaged_processes(win, exe)
                if outside:
                    entry["packaged_survivors"] = outside
                    raise AssertionError("This instance's packaged helper or process survived outside the UI job.")
                elapsed = time.monotonic() - ui.exit_started
                entry["total_exit_and_process_verification_seconds"] = round(elapsed, 3)
                if elapsed > 10:
                    raise AssertionError("Full process verification exceeded the ten-second normal exit deadline.")
                entry["status"] = "PASS"
            except native.Blocked as error:
                entry.update(status="BLOCKED", error=str(error))
            except Exception as error:
                entry.update(status="FAILED", error=str(error), exception_type=type(error).__name__)
            finally:
                if entry["status"] != "PASS" and ui:
                    try:
                        ui.main_window_icon_diagnostic()
                    except Exception as error:
                        entry.setdefault("main_window_icon_diagnostic", {}).update(
                            error_type=type(error).__name__,
                            winerror=(getattr(error, "winerror", None) or
                                      getattr(error, "errno", None)))
                    ui.notification_area_diagnostic("round_failed")
                    ui.owned_popup_diagnostic("round_failed")
                    try:
                        entry["accessible_controls"] = ui.diagnostic_tree()
                    except Exception as error:
                        entry["diagnostic_error"] = type(error).__name__
                    try:
                        ui.screenshot(f"round-{number:02d}-failure.png")
                    except Exception as error:
                        entry["screenshot_diagnostic_error"] = type(error).__name__
                if child:
                    try:
                        child.close()
                        cleanup_packaged_processes(win, exe, entry)
                        if (entry.get("forced_packaged_cleanup") or
                                (child.record.get("forced_cleanup") and entry["status"] == "PASS")):
                            entry["status"] = "FAILED"
                    except Exception as error:
                        entry.update(status="FAILED", cleanup_error=str(error))
                native.save(report_path, report, base)
            print(json.dumps({"round": number, "status": entry["status"], **mode}), flush=True)
            if entry["status"] != "PASS":
                break
        complete = len(report["rounds"]) == REQUIRED_ROUNDS and all(
            entry["status"] == "PASS" for entry in report["rounds"])
        report["status"] = ("PASS" if complete else "FAILED" if any(
            entry["status"] == "FAILED" for entry in report["rounds"]) else "INCOMPLETE" if
            report["rounds"] and all(entry["status"] == "PASS" for entry in report["rounds"])
            else "BLOCKED")
    except native.Blocked as error:
        report.update(status="BLOCKED", error=str(error))
    except Exception as error:
        report.update(status="FAILED", error=str(error), exception_type=type(error).__name__)
    finally:
        if plans:
            try:
                plans.restore()
            except Exception as error:
                report.update(status="FAILED", restoration_error=str(error))
        if any(entry["status"] == "FAILED" for entry in report["rounds"]):
            report["status"] = "FAILED"
        if win:
            win.close(token)
        native.save(report_path, report, base)
        print(json.dumps({"status": report["status"], "rounds_attempted": len(report["rounds"]),
                          "rounds_passed": sum(x["status"] == "PASS" for x in report["rounds"]),
                          "report": report_path.name}, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "PASS" else 2 if report["status"] in ("BLOCKED", "INCOMPLETE") else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cycles", "--rounds", dest="cycles", type=int,
                        default=REQUIRED_ROUNDS, choices=range(1, REQUIRED_ROUNDS + 1))
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output):
        parser.error("Evidence and extracted binaries must be outside the source repository.")
    return run(args.zip.resolve(strict=True), output, args.cycles)


if __name__ == "__main__":
    raise SystemExit(main())
