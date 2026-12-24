"""Read-only native Windows checks for a final portable ZIP.

The hosted runner's own token is reduced with documented Win32 APIs. This is
evidence about a same-account restricted Medium token, not a standard-account
logon, a real UAC prompt, or the complete RC2 P0 matrix. No command-line option
accepts an arbitrary program or command. A failed or unavailable check is a
nonzero exit, with FAILED and BLOCKED distinguished in the JSON report.

All child processes are started suspended, assigned to a private job, and
checked before their first instruction. The job stays open while natural exit
is observed; killing the job is failure cleanup and can never count as a pass.

Microsoft API references:
https://learn.microsoft.com/windows/win32/api/securitybaseapi/nf-securitybaseapi-createrestrictedtoken
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw
https://learn.microsoft.com/windows/win32/procthread/job-objects
"""

import argparse
import ctypes as C
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[2]
DWORD = C.c_uint32
BOOL = C.c_int32
HANDLE = C.c_void_p
PTR = C.c_void_p
LPDWORD = C.POINTER(DWORD)
ADMIN_SID = "S-1-5-32-544"
MEDIUM_SID = "S-1-16-8192"
TOKEN_ACCESS = 0x0001 | 0x0002 | 0x0008 | 0x0080
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
PLAN_REFRESH_FIELDS = ("refresh_started", "plan_count", "refreshed_plan_count",
                       "verified_plan_list_sha256", "refreshed_plan_list_sha256")


def valid_plan_refresh_evidence(native_report):
    return (native_report.get("refresh_started") is True
            and all(type(native_report.get(key)) is int and native_report[key] > 0
                    for key in ("plan_count", "refreshed_plan_count"))
            and all(isinstance(native_report.get(key), str)
                    and re.fullmatch(r"[0-9a-f]{64}", native_report[key]) is not None
                    for key in ("verified_plan_list_sha256", "refreshed_plan_list_sha256")))


class Blocked(RuntimeError):
    """The environment could not establish the required test preconditions."""


class SID_AND_ATTRIBUTES(C.Structure):
    _fields_ = [("Sid", PTR), ("Attributes", DWORD)]


class LUID(C.Structure):
    _fields_ = [("LowPart", DWORD), ("HighPart", C.c_int32)]


class LUID_AND_ATTRIBUTES(C.Structure):
    _fields_ = [("Luid", LUID), ("Attributes", DWORD)]


class ACL(C.Structure):
    _fields_ = [("Revision", C.c_ubyte), ("Reserved", C.c_ubyte),
                ("Size", C.c_uint16), ("Count", C.c_uint16), ("Reserved2", C.c_uint16)]


class TRUSTEE(C.Structure):
    _fields_ = [("MultipleTrustee", PTR), ("MultipleTrusteeOperation", C.c_int),
                ("TrusteeForm", C.c_int), ("TrusteeType", C.c_int), ("Name", PTR)]


class EXPLICIT_ACCESS(C.Structure):
    _fields_ = [("Permissions", DWORD), ("Mode", C.c_int),
                ("Inheritance", DWORD), ("Trustee", TRUSTEE)]


class STARTUPINFO(C.Structure):
    _fields_ = [
        ("cb", DWORD), ("lpReserved", C.c_wchar_p),
        ("lpDesktop", C.c_wchar_p), ("lpTitle", C.c_wchar_p),
        ("dwX", DWORD), ("dwY", DWORD), ("dwXSize", DWORD),
        ("dwYSize", DWORD), ("dwXCountChars", DWORD),
        ("dwYCountChars", DWORD), ("dwFillAttribute", DWORD),
        ("dwFlags", DWORD), ("wShowWindow", C.c_uint16),
        ("cbReserved2", C.c_uint16), ("lpReserved2", PTR),
        ("hStdInput", HANDLE), ("hStdOutput", HANDLE),
        ("hStdError", HANDLE),
    ]


class PROCESS_INFORMATION(C.Structure):
    _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE),
                ("dwProcessId", DWORD), ("dwThreadId", DWORD)]


class JOB_BASIC_LIMIT(C.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", C.c_int64),
        ("PerJobUserTimeLimit", C.c_int64), ("LimitFlags", DWORD),
        ("MinimumWorkingSetSize", C.c_size_t),
        ("MaximumWorkingSetSize", C.c_size_t),
        ("ActiveProcessLimit", DWORD), ("Affinity", C.c_size_t),
        ("PriorityClass", DWORD), ("SchedulingClass", DWORD),
    ]


class IO_COUNTERS(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOB_EXTENDED_LIMIT(C.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOB_BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", C.c_size_t), ("JobMemoryLimit", C.c_size_t),
        ("PeakProcessMemoryUsed", C.c_size_t),
        ("PeakJobMemoryUsed", C.c_size_t),
    ]


class Win32:
    def __init__(self):
        if os.name != "nt" or C.sizeof(PTR) != 8:
            raise Blocked("This check requires native Windows x64 Python.")
        self.kernel = C.WinDLL("kernel32", use_last_error=True)
        self.advapi = C.WinDLL("advapi32", use_last_error=True)
        self.user = C.WinDLL("user32", use_last_error=True)
        self.enum_callback = C.WINFUNCTYPE(BOOL, HANDLE, C.c_ssize_t)
        bindings = [
            (self.kernel, "GetCurrentProcess", [], HANDLE),
            (self.kernel, "GetCurrentThreadId", [], DWORD),
            (self.kernel, "CloseHandle", [HANDLE], BOOL),
            (self.kernel, "LocalFree", [PTR], PTR),
            (self.kernel, "CreateJobObjectW", [PTR, C.c_wchar_p], HANDLE),
            (self.kernel, "SetInformationJobObject", [HANDLE, C.c_int, PTR, DWORD], BOOL),
            (self.kernel, "AssignProcessToJobObject", [HANDLE, HANDLE], BOOL),
            (self.kernel, "QueryInformationJobObject", [HANDLE, C.c_int, PTR, DWORD, LPDWORD], BOOL),
            (self.kernel, "TerminateJobObject", [HANDLE, DWORD], BOOL),
            (self.kernel, "TerminateProcess", [HANDLE, DWORD], BOOL),
            (self.kernel, "ResumeThread", [HANDLE], DWORD),
            (self.kernel, "WaitForSingleObject", [HANDLE, DWORD], DWORD),
            (self.kernel, "GetExitCodeProcess", [HANDLE, LPDWORD], BOOL),
            (self.kernel, "OpenProcess", [DWORD, BOOL, DWORD], HANDLE),
            (self.kernel, "QueryFullProcessImageNameW", [HANDLE, DWORD, C.c_wchar_p, LPDWORD], BOOL),
            (self.kernel, "GetProcessTimes", [HANDLE, PTR, PTR, PTR, PTR], BOOL),
            (self.kernel, "CreateProcessW", [C.c_wchar_p, C.c_wchar_p, PTR, PTR, BOOL, DWORD, PTR, C.c_wchar_p, C.POINTER(STARTUPINFO), C.POINTER(PROCESS_INFORMATION)], BOOL),
            (self.advapi, "OpenProcessToken", [HANDLE, DWORD, C.POINTER(HANDLE)], BOOL),
            (self.advapi, "GetTokenInformation", [HANDLE, C.c_int, PTR, DWORD, LPDWORD], BOOL),
            (self.advapi, "SetTokenInformation", [HANDLE, C.c_int, PTR, DWORD], BOOL),
            (self.advapi, "GetAce", [PTR, DWORD, C.POINTER(PTR)], BOOL),
            (self.advapi, "SetEntriesInAclW", [DWORD, C.POINTER(EXPLICIT_ACCESS), PTR, C.POINTER(PTR)], DWORD),
            (self.advapi, "GetSecurityInfo", [HANDLE, C.c_int, DWORD, C.POINTER(PTR), C.POINTER(PTR), C.POINTER(PTR), C.POINTER(PTR), C.POINTER(PTR)], DWORD),
            (self.advapi, "ConvertStringSidToSidW", [C.c_wchar_p, C.POINTER(PTR)], BOOL),
            (self.advapi, "ConvertSidToStringSidW", [PTR, C.POINTER(PTR)], BOOL),
            (self.advapi, "GetLengthSid", [PTR], DWORD),
            (self.advapi, "LookupPrivilegeNameW", [C.c_wchar_p, C.POINTER(LUID), C.c_wchar_p, LPDWORD], BOOL),
            (self.advapi, "CreateRestrictedToken", [HANDLE, DWORD, DWORD, PTR, DWORD, PTR, DWORD, PTR, C.POINTER(HANDLE)], BOOL),
            (self.advapi, "CreateProcessAsUserW", [HANDLE, C.c_wchar_p, C.c_wchar_p, PTR, PTR, BOOL, DWORD, PTR, C.c_wchar_p, C.POINTER(STARTUPINFO), C.POINTER(PROCESS_INFORMATION)], BOOL),
            (self.user, "EnumWindows", [self.enum_callback, C.c_ssize_t], BOOL),
            (self.user, "GetWindowThreadProcessId", [HANDLE, LPDWORD], DWORD),
            (self.user, "GetWindowTextW", [HANDLE, C.c_wchar_p, C.c_int], C.c_int),
            (self.user, "IsWindowVisible", [HANDLE], BOOL),
            (self.user, "PostMessageW", [HANDLE, DWORD, C.c_size_t, C.c_ssize_t], BOOL),
            (self.user, "GetProcessWindowStation", [], HANDLE),
            (self.user, "GetThreadDesktop", [DWORD], HANDLE),
            (self.user, "GetUserObjectInformationW", [HANDLE, C.c_int, PTR, DWORD, LPDWORD], BOOL),
        ]
        for dll, name, arguments, result in bindings:
            function = getattr(dll, name)
            function.argtypes, function.restype = arguments, result
        if (C.sizeof(JOB_EXTENDED_LIMIT) != 144 or C.sizeof(STARTUPINFO) != 104
                or C.sizeof(EXPLICIT_ACCESS) != 48):
            raise Blocked("Win32 structure sizes do not match the x64 ABI.")

    @staticmethod
    def check(value, operation):
        if not value:
            code = C.get_last_error()
            raise OSError(code, operation + ": " + C.FormatError(code))
        return value

    def close(self, handle):
        if handle:
            self.kernel.CloseHandle(handle)

    def token(self, process=None, access=0x0008):
        result = HANDLE()
        self.check(self.advapi.OpenProcessToken(
            process or self.kernel.GetCurrentProcess(), access, C.byref(result)),
            "OpenProcessToken")
        return result

    def information(self, token, kind):
        size = DWORD()
        self.advapi.GetTokenInformation(token, kind, None, 0, C.byref(size))
        if not size.value:
            self.check(False, "GetTokenInformation(size)")
        buffer = C.create_string_buffer(size.value)
        self.check(self.advapi.GetTokenInformation(
            token, kind, buffer, size, C.byref(size)), "GetTokenInformation")
        return buffer

    def sid_text(self, sid):
        result = PTR()
        self.check(self.advapi.ConvertSidToStringSidW(sid, C.byref(result)),
                   "ConvertSidToStringSidW")
        try:
            return C.wstring_at(result)
        finally:
            self.kernel.LocalFree(result)

    def sid(self, text):
        result = PTR()
        self.check(self.advapi.ConvertStringSidToSidW(text, C.byref(result)),
                   "ConvertStringSidToSidW")
        return result

    def acl_summary(self, pointer, user):
        """Describe relevant ACEs without exposing account or logon SIDs."""
        if not pointer:
            return {"null_dacl": True, "aces": []}
        acl = C.cast(pointer, C.POINTER(ACL)).contents
        entries = []
        for index in range(acl.Count):
            ace = PTR()
            self.check(self.advapi.GetAce(pointer, index, C.byref(ace)), "GetAce")
            kind = C.c_ubyte.from_address(ace.value).value
            flags = C.c_ubyte.from_address(ace.value + 1).value
            entry = {"type": kind, "flags": flags}
            # Default DACLs use ordinary ACCESS_ALLOWED/DENIED ACEs. Keep
            # unfamiliar ACEs intact and do not pretend to interpret them.
            if kind in (0, 1):
                sid = self.sid_text(ace.value + 8)
                entry.update(trustee={user: "same_user", ADMIN_SID: "administrators",
                                      "S-1-5-18": "system"}.get(sid, "other"),
                             mask=f"0x{DWORD.from_address(ace.value + 4).value:08x}")
            entries.append(entry)
        return {"null_dacl": False, "aces": entries}

    def default_dacl(self, token, user):
        buffer = self.information(token, 6)
        return self.acl_summary(PTR.from_buffer(buffer).value, user)

    def configure_default_dacl(self, token, user):
        """Grant this user access to objects its new token will create.

        TokenOwner and TokenDefaultDacl are separate token fields. A filtered
        administrator token may retain a default DACL granting only BA/SYSTEM;
        BA is now deny-only, so even anonymous pipes or the process's own
        objects can be inaccessible. Merge an explicit same-user allowance in
        this new token only, preserving existing ACEs (including denies).
        This does not change access to any existing system object or file.
        """
        old = self.information(token, 6)
        old_acl = PTR.from_buffer(old).value
        user_sid, system_sid, new_acl = PTR(), PTR(), PTR()
        try:
            user_sid = self.sid(user)
            system_sid = self.sid("S-1-5-18")
            # A NULL original DACL has no ACEs to preserve. Use the same user
            # and SYSTEM instead of propagating an unrestricted NULL DACL.
            sids = [user_sid] if old_acl else [user_sid, system_sid]
            entries = (EXPLICIT_ACCESS * len(sids))()
            for entry, sid in zip(entries, sids):
                entry.Permissions = 0x10000000  # GENERIC_ALL on newly created objects
                entry.Mode = 1  # GRANT_ACCESS merges; never SET_ACCESS/REVOKE_ACCESS
                entry.Trustee.TrusteeForm = 0  # TRUSTEE_IS_SID
                entry.Trustee.TrusteeType = 1  # TRUSTEE_IS_USER
                entry.Trustee.Name = sid
            code = self.advapi.SetEntriesInAclW(len(sids), entries, old_acl, C.byref(new_acl))
            if code:
                raise OSError(code, "SetEntriesInAclW: " + C.FormatError(code))
            self.check(self.advapi.SetTokenInformation(
                token, 6, C.byref(new_acl), C.sizeof(new_acl)),
                "SetTokenInformation(TokenDefaultDacl)")
        finally:
            self.kernel.LocalFree(new_acl)
            self.kernel.LocalFree(user_sid)
            self.kernel.LocalFree(system_sid)

    def object_dacl(self, handle, user):
        owner, dacl, descriptor = PTR(), PTR(), PTR()
        code = self.advapi.GetSecurityInfo(
            handle, 6, 0x1 | 0x4, C.byref(owner), None,
            C.byref(dacl), None, C.byref(descriptor))
        if code:
            raise OSError(code, "GetSecurityInfo: " + C.FormatError(code))
        try:
            return {"owner_is_same_user": bool(owner and self.sid_text(owner) == user),
                    "dacl": self.acl_summary(dacl, user)}
        finally:
            self.kernel.LocalFree(descriptor)

    def describe_token(self, token):
        user = self.information(token, 1)
        user_sid = self.sid_text(SID_AND_ATTRIBUTES.from_buffer(user).Sid)
        label = self.information(token, 25)
        integrity = self.sid_text(SID_AND_ATTRIBUTES.from_buffer(label).Sid)
        groups = self.information(token, 2)
        count = DWORD.from_buffer(groups).value

        class Groups(C.Structure):
            _fields_ = [("Count", DWORD), ("Groups", SID_AND_ATTRIBUTES * count)]

        admin = None
        for entry in Groups.from_buffer(groups).Groups:
            if self.sid_text(entry.Sid) == ADMIN_SID:
                admin = int(entry.Attributes)
        privileges = self.information(token, 3)
        count = DWORD.from_buffer(privileges).value

        class Privileges(C.Structure):
            _fields_ = [("Count", DWORD), ("Privileges", LUID_AND_ATTRIBUTES * count)]

        enabled = []
        for entry in Privileges.from_buffer(privileges).Privileges:
            if not entry.Attributes & 0x2:
                continue
            length = DWORD(256)
            name = C.create_unicode_buffer(length.value)
            self.check(self.advapi.LookupPrivilegeNameW(
                None, C.byref(entry.Luid), name, C.byref(length)), "LookupPrivilegeNameW")
            enabled.append(name.value)
        return {
            "integrity": {"S-1-16-4096": "Low", MEDIUM_SID: "Medium",
                          "S-1-16-12288": "High"}.get(integrity, integrity),
            "elevated": bool(DWORD.from_buffer(self.information(token, 20)).value),
            "elevation_type": int(DWORD.from_buffer(self.information(token, 18)).value),
            "session_id": int(DWORD.from_buffer(self.information(token, 12)).value),
            "admin_present": admin is not None,
            "admin_enabled": bool(admin is not None and admin & 0x4),
            "admin_deny_only": bool(admin is not None and admin & 0x10),
            "enabled_privileges": enabled,
            "_user_sid": user_sid,
        }

    def process_token(self, process=None):
        token = self.token(process)
        try:
            return self.describe_token(token)
        finally:
            self.close(token)

    def restricted_token(self):
        original = self.token(access=TOKEN_ACCESS)
        result = HANDLE()
        admin, medium = self.sid(ADMIN_SID), self.sid(MEDIUM_SID)
        try:
            disabled = SID_AND_ATTRIBUTES(admin, 0)
            # Do not use SANDBOX_INERT or change any machine/user policy.
            self.check(self.advapi.CreateRestrictedToken(
                original, 0x1 | 0x4, 1, C.byref(disabled), 0, None, 0, None,
                C.byref(result)), "CreateRestrictedToken")
            label = SID_AND_ATTRIBUTES(medium, 0x20)
            self.check(self.advapi.SetTokenInformation(
                result, 25, C.byref(label),
                C.sizeof(label) + self.advapi.GetLengthSid(medium)),
                "SetTokenInformation(TokenIntegrityLevel)")
            # LUA filtering may leave an administrator owner. New objects must
            # be owned by the same user, not by the now deny-only group.
            user = self.information(result, 1)
            owner = PTR(SID_AND_ATTRIBUTES.from_buffer(user).Sid)
            self.check(self.advapi.SetTokenInformation(
                result, 4, C.byref(owner), C.sizeof(owner)),
                "SetTokenInformation(TokenOwner)")
            return result
        except Exception:
            self.close(result)
            raise
        finally:
            self.close(original)
            self.kernel.LocalFree(admin)
            self.kernel.LocalFree(medium)

    def creation_time(self, process=None):
        values = [C.c_uint64() for _ in range(4)]
        self.check(self.kernel.GetProcessTimes(
            process or self.kernel.GetCurrentProcess(),
            *(C.byref(value) for value in values)), "GetProcessTimes")
        return values[0].value

    def desktop_state(self):
        class Flags(C.Structure):
            _fields_ = [("Inherit", BOOL), ("Reserved", BOOL), ("Flags", DWORD)]

        station = self.check(self.user.GetProcessWindowStation(), "GetProcessWindowStation")
        flags, size = Flags(), DWORD()
        self.check(self.user.GetUserObjectInformationW(
            station, 1, C.byref(flags), C.sizeof(flags), C.byref(size)),
            "GetUserObjectInformationW(window station)")
        desktop = self.check(self.user.GetThreadDesktop(self.kernel.GetCurrentThreadId()),
                             "GetThreadDesktop")
        name = C.create_unicode_buffer(256)
        self.check(self.user.GetUserObjectInformationW(
            desktop, 2, name, C.sizeof(name), C.byref(size)),
            "GetUserObjectInformationW(desktop)")
        return {"interactive_window_station": bool(flags.Flags & 0x1),
                "desktop_name": name.value}

    def windows(self, pids, title):
        matches = []

        @self.enum_callback
        def visit(window, _):
            pid = DWORD()
            self.user.GetWindowThreadProcessId(window, C.byref(pid))
            if pid.value in pids and self.user.IsWindowVisible(window):
                text = C.create_unicode_buffer(1024)
                self.user.GetWindowTextW(window, text, len(text))
                # Do not capture other applications' titles or plan names.
                if text.value == title:
                    matches.append((window, pid.value))
            return True

        self.check(self.user.EnumWindows(visit, 0), "EnumWindows")
        return matches


def medium_gate(description, expected_user):
    return (
        description["integrity"] == "Medium"
        and description["elevated"] is False
        and not description["admin_enabled"]
        and (not description["admin_present"] or description["admin_deny_only"])
        and set(description["enabled_privileges"]) <= {"SeChangeNotifyPrivilege"}
        and description["_user_sid"] == expected_user
    )


def public_token(description, expected_user):
    return {**{key: value for key, value in description.items() if not key.startswith("_")},
            "same_account": description["_user_sid"] == expected_user}


class Child:
    def __init__(self, win, token, expected_user, command, environment, directory,
                 *, inherit_token=False):
        self.win, self.job, self.process, self.thread = win, None, None, None
        self.observed = {}
        self.timeline = []
        self.started = time.monotonic()
        self.record = {"status": "BLOCKED", "natural_cleanup": False,
                       "forced_cleanup": False, "cleanup_seconds": None,
                       "resumed": False}
        try:
            if inherit_token and not medium_gate(win.process_token(), expected_user):
                raise Blocked("CreateProcessW inheritance requires an already verified same-account Medium controller.")
            self.record["launch_mode"] = ("inherit_verified_medium" if inherit_token
                                          else "restricted_token")
            self.job = win.check(win.kernel.CreateJobObjectW(None, None), "CreateJobObjectW")
            limits = JOB_EXTENDED_LIMIT()
            limits.BasicLimitInformation.LimitFlags = 0x2000
            win.check(win.kernel.SetInformationJobObject(
                self.job, 9, C.byref(limits), C.sizeof(limits)), "SetInformationJobObject")
            startup = STARTUPINFO()
            startup.cb = C.sizeof(startup)
            # Same logon session, inheriting only its existing desktop. Do not
            # grant desktop access or configure an interactive session.
            command_line = C.create_unicode_buffer(subprocess.list2cmdline(command))
            block = C.create_unicode_buffer("\0".join(
                key + "=" + value for key, value in sorted(environment.items(),
                                                            key=lambda item: item[0].upper())) + "\0\0")
            info = PROCESS_INFORMATION()
            arguments = (command[0], command_line, None, None, False,
                         0x4 | 0x400 | 0x08000000, block, str(directory),
                         C.byref(startup), C.byref(info))
            if inherit_token:
                win.check(win.kernel.CreateProcessW(*arguments), "CreateProcessW")
            else:
                win.check(win.advapi.CreateProcessAsUserW(token, *arguments), "CreateProcessAsUserW")
            self.process, self.thread = info.hProcess, info.hThread
            self.pid = int(info.dwProcessId)
            win.check(win.kernel.AssignProcessToJobObject(
                self.job, self.process), "AssignProcessToJobObject")
            actual = win.process_token(self.process)
            self.record["token"] = public_token(actual, expected_user)
            if not medium_gate(actual, expected_user):
                raise Blocked("Actual child token is not restricted, same-account, unelevated Medium.")
            try:
                self.record["process_security"] = win.object_dacl(self.process, expected_user)
                self.record["thread_security"] = win.object_dacl(self.thread, expected_user)
            except OSError as error:
                self.record["security_query_error"] = str(error)
            self.record["pid"] = self.pid
            self.record["created"] = win.creation_time(self.process)
            result = win.kernel.ResumeThread(self.thread)
            if result == 0xFFFFFFFF:
                win.check(False, "ResumeThread")
            self.record["resumed"] = True
            win.close(self.thread)
            self.thread = None
            self.sample()
        except Exception as error:
            if self.process:
                # This child has not executed if a pre-resume check failed.
                win.kernel.TerminateProcess(self.process, 125)
            try:
                self.close()
            except Exception as cleanup_error:
                self.record["cleanup_error"] = str(cleanup_error)
            error.native_record = self.record
            raise

    def pids(self):
        capacity = 64
        while capacity <= 4096:
            class ProcessList(C.Structure):
                _fields_ = [("Assigned", DWORD), ("Count", DWORD),
                            ("Pids", C.c_size_t * capacity)]

            value = ProcessList()
            ok = self.win.kernel.QueryInformationJobObject(
                self.job, 3, C.byref(value), C.sizeof(value), None)
            if ok and value.Count <= capacity and value.Assigned == value.Count:
                return [int(pid) for pid in value.Pids[:value.Count]]
            if not ok and C.get_last_error() != 234:
                self.win.check(False, "QueryInformationJobObject")
            capacity *= 2
        raise Blocked("The instance job process list exceeded the bounded buffer.")

    def sample(self):
        pids = self.pids()
        previous = self.timeline[-1]["pids"] if self.timeline else None
        if pids != previous:
            self.timeline.append({"seconds": round(time.monotonic() - self.started, 3),
                                  "pids": pids})
        for pid in pids:
            if pid in self.observed:
                continue
            process = self.win.kernel.OpenProcess(0x1000, False, pid)
            if not process:
                continue  # A short-lived read-only powercfg child may have exited.
            try:
                length = DWORD(32768)
                image = C.create_unicode_buffer(length.value)
                if self.win.kernel.QueryFullProcessImageNameW(process, 0, image, C.byref(length)):
                    self.observed[pid] = {"pid": pid, "image": Path(image.value).name,
                                          "created": self.win.creation_time(process)}
            except OSError:
                pass  # Membership is still accounted for by the job query.
            finally:
                self.win.close(process)
        return pids

    def exited(self):
        result = self.win.kernel.WaitForSingleObject(self.process, 0)
        if result not in (WAIT_OBJECT_0, WAIT_TIMEOUT):
            self.win.check(False, "WaitForSingleObject")
        return result == WAIT_OBJECT_0

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.sample()
            if self.exited():
                code = DWORD()
                self.win.check(self.win.kernel.GetExitCodeProcess(
                    self.process, C.byref(code)), "GetExitCodeProcess")
                self.record["exit_code"] = int(code.value)
                self.record["exit_code_hex"] = f"0x{code.value:08x}"
                return int(code.value)
            time.sleep(0.05)
        raise TimeoutError("Instance did not exit before the test deadline.")

    def clean_naturally(self, start=None):
        start = time.monotonic() if start is None else start
        while time.monotonic() - start < 10:
            if not self.sample():
                self.record["natural_cleanup"] = True
                self.record["cleanup_seconds"] = round(time.monotonic() - start, 3)
                return True
            time.sleep(0.05)
        self.record["survivors_after_10_seconds"] = self.sample()
        return False

    def close(self):
        try:
            if self.job:
                try:
                    remaining = self.sample()
                    if remaining:
                        self.record["forced_cleanup"] = True
                        self.record["forced_cleanup_pids"] = remaining
                        self.win.check(self.win.kernel.TerminateJobObject(
                            self.job, 125), "TerminateJobObject")
                except Exception:
                    self.record["forced_cleanup"] = True
                    self.record["forced_cleanup_membership_unknown"] = True
                    raise
                finally:
                    # Keep the handle alive through all natural-exit observations.
                    self.win.close(self.job)
                    self.job = None
        finally:
            self.win.close(self.thread)
            self.win.close(self.process)
            self.thread = self.process = None
            self.record["processes"] = list(self.observed.values())
            self.record["process_timeline"] = self.timeline


def safe_text(value, substitutions):
    if isinstance(value, str):
        for original, replacement in substitutions:
            if original:
                # OSError embeds repr(filename); tracebacks and nested JSON can
                # contain escaped backslashes instead of the native path.
                forms = {original, original.replace("\\", "/"),
                         original.replace("\\", "\\\\"),
                         original.replace("\\", "\\\\\\\\")}
                for form in sorted(forms, key=len, reverse=True):
                    value = value.replace(form, replacement)
        return value
    if isinstance(value, list):
        return [safe_text(item, substitutions) for item in value]
    if isinstance(value, dict):
        return {key: safe_text(item, substitutions) for key, item in value.items()}
    return value


def save(path, report, run_root=None):
    substitutions = sorted([
        (str(ROOT), "<source>"),
        (str(run_root) if run_root else "", "<run>"),
        (os.environ.get("USERPROFILE", ""), "%USERPROFILE%"),
        (os.environ.get("RUNNER_TEMP", ""), "%RUNNER_TEMP%"),
    ], key=lambda item: len(item[0]), reverse=True)
    path.write_text(json.dumps(safe_text(report, substitutions),
                               ensure_ascii=False, indent=2), encoding="utf-8")


def helper_test_child(output):
    report = {"status": "BLOCKED"}
    try:
        win = Win32()
        actual = win.process_token()
        report["token"] = public_token(actual, actual["_user_sid"])
        if not medium_gate(actual, actual["_user_sid"]):
            raise Blocked("Helper rejection test was not launched with the required token.")
        sys.path.insert(0, str(ROOT / "tests" / "python"))
        suite = unittest.defaultTestLoader.loadTestsFromName(
            "test_security.test_elevation_routes.EntryPointTests.test_helper_rejects_non_elevated_entry")
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        passed = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
        report.update(status="PASS" if passed else "FAILED", tests_run=result.testsRun,
                      skipped=len(result.skipped), output=stream.getvalue())
    except Exception as error:
        report.update(status="BLOCKED", error=str(error))
    save(output, report)
    return 0 if report["status"] == "PASS" else 2


def environment_probe_child(output):
    """Check native process/pipe prerequisites without importing the product."""
    report = {"status": "BLOCKED", "steps": {}}
    try:
        import _winapi
        win = Win32()
        actual = win.process_token()
        user = actual["_user_sid"]
        report["token"] = public_token(actual, user)
        if not medium_gate(actual, user):
            raise Blocked("Environment probe does not have the required restricted token.")
        token = win.token()
        try:
            report["default_dacl"] = win.default_dacl(token, user)
        finally:
            win.close(token)

        def check_step(name, operation):
            try:
                details = operation()
                report["steps"][name] = {"status": "PASS", **(details or {})}
            except Exception as error:
                report["steps"][name] = {"status": "BLOCKED", "error": str(error),
                                          "winerror": getattr(error, "winerror", None)}

        def own_process():
            handle = win.check(win.kernel.OpenProcess(0x1000 | 0x40, False, os.getpid()),
                               "OpenProcess(self, QUERY_LIMITED_INFORMATION | DUP_HANDLE)")
            win.close(handle)

        def pipes():
            handles = []
            try:
                handles.extend(_winapi.CreatePipe(None, 0))
                current = _winapi.GetCurrentProcess()
                handles.append(_winapi.DuplicateHandle(
                    current, handles[1], current, 0, True, _winapi.DUPLICATE_SAME_ACCESS))
            finally:
                for handle in handles:
                    _winapi.CloseHandle(handle)

        def read_plans(capture):
            command = [str(Path(os.environ["SystemRoot"]) / "System32" / "powercfg.exe"), "/list"]
            result = subprocess.run(command, capture_output=capture, timeout=15,
                                    creationflags=0x08000000)
            if result.returncode:
                raise Blocked(f"Read-only powercfg /list returned {result.returncode}.")
            return {"exit_code": 0, "stdout_sha256": hashlib.sha256(result.stdout).hexdigest()} if capture else {"exit_code": 0}

        check_step("open_own_process", own_process)
        check_step("anonymous_pipe_and_duplicate_handle", pipes)
        check_step("powercfg_without_redirection", lambda: read_plans(False))
        check_step("powercfg_with_captured_output", lambda: read_plans(True))
        if all(item["status"] == "PASS" for item in report["steps"].values()):
            report["status"] = "PASS"
    except Exception as error:
        report["error"] = str(error)
    save(output, report)
    return 0 if report["status"] == "PASS" else 2


def environment_probe(report, name, win, token, user, environment, directory, output):
    output.unlink(missing_ok=True)

    def action(child, entry):
        try:
            code = child.wait(40)
        except TimeoutError as error:
            raise Blocked("Native process/pipe preflight timed out.") from error
        child.clean_naturally()
        entry["exit_code_hex"] = f"0x{code:08x}"
        if not output.is_file():
            raise Blocked("Python could not initialize the environment probe; no report was produced.")
        data = json.loads(output.read_text(encoding="utf-8"))
        entry["probe"] = data
        if code or data.get("status") != "PASS":
            raise Blocked("Restricted-token process/pipe prerequisites are not available.")

    return record_case(report, name, win, token, user,
                       [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                        "--environment-probe-child", str(output)],
                       environment, directory, action)


def extract_archive(archive, destination):
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    if digest != checksum:
        raise AssertionError("Portable ZIP does not match its SHA-256 sidecar.")
    with zipfile.ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise AssertionError("Portable ZIP CRC check failed.")
        for member in bundle.infolist():
            path = destination / member.filename
            if (not path.resolve().is_relative_to(destination.resolve())
                    or stat.S_ISLNK(member.external_attr >> 16)):
                raise AssertionError("Portable ZIP contains an unsafe member.")
        bundle.extractall(destination)
    package = destination / "PowerPlanManager"
    manifest = json.loads((package / "SHA256.json").read_text(encoding="utf-8"))
    files = {path.relative_to(package).as_posix() for path in package.rglob("*")
             if path.is_file() and path.name != "SHA256.json"}
    if files != set(manifest):
        raise AssertionError("Extracted file set differs from the package manifest.")
    for name, expected in manifest.items():
        if hashlib.sha256((package / name).read_bytes()).hexdigest() != expected:
            raise AssertionError("Extracted file hash differs from the package manifest.")
    build = json.loads((package / "BUILD-INFO.json").read_text(encoding="utf-8"))
    return package / "PowerPlanManager.exe", build, digest


def isolated_environment(base):
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("PYTHON", "PYWEBVIEW", "WEBVIEW2_"))}
    for variable, relative in (("LOCALAPPDATA", "LocalAppData"), ("APPDATA", "AppData"),
                               ("TEMP", "Temp"), ("TMP", "Temp")):
        folder = base / relative
        folder.mkdir(parents=True, exist_ok=True)
        env[variable] = str(folder)
    env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(base / "WebView2")
    return env


def power_state():
    executable = Path(os.environ["SystemRoot"]) / "System32" / "powercfg.exe"
    result = {}
    for option in ("/list", "/getactivescheme", "/qh"):
        execution = subprocess.run([str(executable), option], capture_output=True,
                                   timeout=25, creationflags=0x08000000)
        if execution.returncode:
            raise Blocked("Read-only powercfg baseline failed: " + option)
        result[option] = hashlib.sha256(execution.stdout).hexdigest()
    return result


def record_case(report, name, win, token, user, command, environment, directory, action):
    child = None
    entry = {"status": "BLOCKED"}
    report["checks"][name] = entry
    try:
        child = Child(win, token, user, command, environment, directory)
        entry = child.record
        report["checks"][name] = entry
        action(child, entry)
        if not entry["natural_cleanup"]:
            raise AssertionError("Instance descendants did not exit naturally within 10 seconds.")
        entry["status"] = "PASS"
    except Blocked as error:
        entry.update(getattr(error, "native_record", {}))
        entry.update(status="BLOCKED", error=str(error))
    except OSError as error:
        entry.update(getattr(error, "native_record", {}))
        entry.update(status="FAILED" if child is not None or entry.get("resumed")
                     else "BLOCKED", error=str(error))
    except Exception as error:
        entry.update(status="FAILED", error=str(error))
    finally:
        if child:
            try:
                child.close()
            except Exception as error:
                entry.update(status="FAILED", cleanup_error=str(error))
    return entry["status"] == "PASS"


def run_checks(archive, output):
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "native-ci.json"
    report = {
        "status": "BLOCKED", "zip": archive.name,
        "zip_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "commit": os.environ.get("GITHUB_SHA"), "platform": platform.platform(),
        "checks": {}, "system_write_commands": [], "uac_prompts_requested": 0,
        "coverage": "same-account restricted Medium token; real packaged WebView2; one normal GUI close",
        "not_verified": ["standard-account logon", "real UAC accept/cancel",
                         "clean machine without Python", "real browser download/MOTW",
                         "tray hide/restore and icon disappearance", "20-cycle close matrix",
                         "full RC2 P0 acceptance"],
    }
    base = None
    token = None
    before = None
    win = None
    try:
        win = Win32()
        base = Path(tempfile.mkdtemp(prefix="ppm-native-", dir=output))
        extract = base / "中文 空格 便携包"
        extract.mkdir()
        exe, build, digest = extract_archive(archive, extract)
        report.update(zip_sha256=digest, version=build["version"],
                      extracted_path_has_chinese_and_spaces=True,
                      external_python_on_package_path=False)
        caller = win.process_token()
        user = caller["_user_sid"]
        report["runner_token"] = public_token(caller, user)
        try:
            token = win.restricted_token()
            restricted = win.describe_token(token)
        except OSError as error:
            raise Blocked("Restricted token APIs unavailable: " + str(error)) from error
        report["restricted_token"] = public_token(restricted, user)
        if not medium_gate(restricted, user):
            raise Blocked("Restricted token creation did not meet the Medium/non-elevated/admin-denied gate.")
        try:
            report["desktop"] = win.desktop_state()
        except OSError as error:
            report["desktop"] = {"interactive_window_station": False, "error": str(error)}
        before = power_state()
        report["power_state_before"] = before

        # Diagnose the exact cloned-token setup before changing its default
        # new-object ACL. Both probes use the same Python, command and profile;
        # no existing file, process, desktop or system policy ACL is modified.
        probe_environment = isolated_environment(base / "environment-profile")
        probe_output = base / "environment-probe.json"
        report["environment_probes"] = {}
        try:
            report["default_dacl_before"] = win.default_dacl(token, user)
        except OSError as error:
            raise Blocked("Could not query the new token's default DACL: " + str(error)) from error
        environment_probe({"checks": report["environment_probes"]},
                          "before_default_dacl", win, token, user,
                          probe_environment, ROOT, probe_output)
        try:
            win.configure_default_dacl(token, user)
            report["default_dacl_after"] = win.default_dacl(token, user)
            adjusted = win.describe_token(token)
        except OSError as error:
            raise Blocked("Could not configure the new token's own-object DACL: " + str(error)) from error
        if adjusted != restricted or not medium_gate(adjusted, user):
            raise Blocked("Default DACL setup changed the restricted token's security identity.")
        report["token_identity_unchanged_by_dacl_setup"] = True
        environment_ready = environment_probe(
            report, "restricted_environment", win, token, user,
            probe_environment, ROOT, probe_output)

        environment = isolated_environment(base / "helper-profile")
        helper_output = base / "helper-rejection.json"

        def helper_action(child, entry):
            code = child.wait(40)
            child.clean_naturally()
            data = json.loads(helper_output.read_text(encoding="utf-8"))
            entry["test"] = data
            if code or data.get("status") != "PASS" or data.get("skipped"):
                raise AssertionError("Existing non-elevated helper test did not execute and pass.")

        def rejected_helper(child, entry):
            code = child.wait(15)
            child.clean_naturally()
            if code != 4:
                raise AssertionError("Packaged non-elevated helper did not reject with exit code 4.")

        record_case(report, "packaged_helper_rejection", win, token, user,
                    [str(exe), "--elevation-helper", "--pipe",
                     "PowerPlanManager-Elevation-" + uuid.uuid4().hex,
                     "--session", str(uuid.uuid4()), "--expires", str(int(time.time()) + 60),
                     "--parent-pid", str(os.getpid()), "--parent-created", str(win.creation_time()),
                     "--operation", "activate", "--plan-id", "11111111-1111-4111-8111-111111111111"],
                    environment, extract, rejected_helper)

        if not environment_ready:
            for name in ("source_helper_rejection", "packaged_webview2_smoke", "normal_gui_close"):
                report["checks"][name] = {"status": "BLOCKED", "error":
                    "Native process/pipe preflight failed; product behavior was not tested."}
            raise Blocked("Restricted-token process/pipe environment is unavailable; see preflight evidence.")

        record_case(report, "source_helper_rejection", win, token, user,
                    [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                     "--helper-test-child", str(helper_output)],
                    environment, ROOT, helper_action)

        smoke_output = base / "native-smoke.json"

        def smoke_action(child, entry):
            code = child.wait(65)
            child.clean_naturally()
            data = json.loads(smoke_output.read_text(encoding="utf-8"))
            entry["smoke"] = {key: data.get(key) for key in (
                "passed", "error", "version", "frozen", "integrity", "elevated",
                "webview2", "plan_count", "active_count")}
            native = data.get("native", {})
            entry["native"] = {key: native.get(key) for key in
                               ("renderer", "dpi", "window_title", *PLAN_REFRESH_FIELDS)}
            if not (code == 0 and data.get("passed") and data.get("frozen")
                    and data.get("integrity") == "Medium" and data.get("elevated") is False
                    and data.get("version") == build["version"]
                    and native.get("renderer") == "edgechromium"
                    and valid_plan_refresh_evidence(native)):
                raise AssertionError("Packaged native WebView2 smoke did not satisfy all evidence gates.")

        record_case(report, "packaged_webview2_smoke", win, token, user,
                    [str(exe), "--smoke-test", str(smoke_output)],
                    isolated_environment(base / "smoke-profile"), extract, smoke_action)

        # This uses the real normal entry point, fresh preferences, and the
        # native close event; the hidden smoke path does not exercise the tray.
        sys.path.insert(0, str(ROOT / "src"))
        from core.common.version import TITLE
        gui_environment = isolated_environment(base / "gui-profile")
        settings = Path(gui_environment["LOCALAPPDATA"]) / "PowerPlanManager" / "settings.json"
        if settings.exists():
            raise Blocked("GUI test preferences unexpectedly existed before launch.")

        def normal_gui(child, entry):
            deadline = time.monotonic() + 45
            window = None
            while time.monotonic() < deadline:
                pids = child.sample()
                if child.exited():
                    child.wait(1)
                    raise AssertionError("Normal GUI exited before its native window became ready.")
                matches = win.windows(pids, TITLE)
                webviews = [item for item in child.observed.values()
                            if item["pid"] in pids and item["image"].lower() == "msedgewebview2.exe"]
                if matches and webviews:
                    window, window_pid = matches[0]
                    # Allow loaded-event tray installation and initial reads.
                    if "window_seen_seconds" not in entry:
                        entry["window_seen_seconds"] = round(time.monotonic() - child.started, 3)
                        ready_at = time.monotonic() + 3
                    if time.monotonic() >= ready_at:
                        break
                time.sleep(0.1)
            else:
                raise Blocked("No visible application window with owned WebView2 processes in this desktop session.")
            entry.update(window_pid=window_pid, exact_window_title=True,
                         webview2_processes_observed=len(webviews), fresh_preferences=True,
                         ui_content_verified=False, tray_icon_verified=False)
            start = time.monotonic()
            win.check(win.user.PostMessageW(window, 0x0010, 0, 0), "PostMessageW(WM_CLOSE)")
            entry["close_requested"] = "WM_CLOSE to exact instance window"
            child.wait(10)
            if child.record["exit_code"] != 0:
                raise AssertionError("Normal GUI did not return exit code zero.")
            child.clean_naturally(start)

        if report["desktop"]["interactive_window_station"]:
            record_case(report, "normal_gui_close", win, token, user, [str(exe)],
                        gui_environment, extract, normal_gui)
        else:
            report["checks"]["normal_gui_close"] = {
                "status": "BLOCKED", "error": "Runner has no visible interactive window station."
            }
        report["status"] = ("PASS" if all(entry["status"] == "PASS"
                                         for entry in report["checks"].values())
                            else "FAILED" if any(entry["status"] == "FAILED"
                                                 for entry in report["checks"].values())
                            else "BLOCKED")
    except Blocked as error:
        report.update(status="BLOCKED", error=str(error))
    except Exception as error:
        report.update(status="FAILED", error=str(error))
    finally:
        if before is not None:
            try:
                after = power_state()
                report["power_state_after"] = after
                report["power_state_unchanged"] = before == after
                if before != after:
                    report.update(status="FAILED", power_state_error="Read-only before/after hashes differ.")
            except Exception as error:
                report["power_state_error"] = str(error)
                if report["status"] != "FAILED":
                    report["status"] = "BLOCKED"
        # Evidence gaps cannot downgrade a defect already observed in a case.
        if any(entry["status"] == "FAILED" for entry in report["checks"].values()):
            report["status"] = "FAILED"
        if win:
            win.close(token)
        save(report_path, report, base)
        print(json.dumps({"status": report["status"], "zip_sha256": report["zip_sha256"],
                          "checks": {key: value["status"] for key, value in report["checks"].items()},
                          "report": report_path.name}, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "PASS" else 2 if report["status"] == "BLOCKED" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--helper-test-child", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--environment-probe-child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.helper_test_child or args.environment_probe_child:
        if args.zip or args.output_dir or (args.helper_test_child and args.environment_probe_child):
            parser.error("Internal fixed-probe modes do not accept other modes or archive arguments.")
        if args.helper_test_child:
            return helper_test_child(args.helper_test_child.resolve())
        return environment_probe_child(args.environment_probe_child.resolve())
    if not args.zip or not args.output_dir:
        parser.error("--zip and --output-dir are required.")
    archive = args.zip.resolve(strict=True)
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output):
        parser.error("Evidence and extracted binaries must be outside the source repository.")
    return run_checks(archive, output)


if __name__ == "__main__":
    raise SystemExit(main())
