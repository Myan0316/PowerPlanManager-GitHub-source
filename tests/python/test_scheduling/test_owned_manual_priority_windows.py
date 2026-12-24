"""Opt-in owned-child manual-priority transaction acceptance; never enables product writes.

The hosted Windows token is usually administrative. In that case use the
product's real _ManualRound with an independently owned, job-contained native
port; explicitly do not claim the product's standard interactive admission.
If the unmodified authority actually observes a standard interactive account,
also use its real admission and held writer. Confirmation inputs are scripted
in both cases, not clicks on a system or product dialog.
"""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

# Direct acceptance invocations use the same shared Python test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import support  # import repository src without loading the desktop application
from core.scheduling.process_job import (JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                              _ExtendedLimitInformation)
from core.scheduling.process_priority import Priority, ProcessIdentity
from desktop.scheduling import local_manual_priority as manual
from desktop.rules import rule_profile_win_token as token
from test_scheduling import test_process_priority_windows as owned


_FLAG = "PPM_CI_OWNED_MANUAL_PRIORITY_TEST"
_CONTROLLED = "PPM_APPROVED_ISOLATED_STANDARD_WINDOWS_VM"
_COMMAND = "--owned-manual-round"
_AUTHORITY = "standard_interactive_verified"
_BLOCKED = "blocked_no_standard_interactive_authority"
_SUMMARY = "PPM_OWNED_MANUAL_PRIORITY_EVIDENCE authority={} transaction=verified prompts=scripted child=closed"
_CONTROLLED_BLOCK = "PPM_OWNED_MANUAL_PRIORITY_BLOCKED reason=no_standard_interactive_authority"
_UNAVAILABLE = "PPM_OWNED_MANUAL_PRIORITY_NOT_VERIFIED"
_NATIVE_CLASSES = {Priority.NORMAL: owned._NORMAL, Priority.BELOW_NORMAL: owned._BELOW_NORMAL}
_FROM_NATIVE = {value: key for key, value in _NATIVE_CLASSES.items()}
_READ_AND_WAIT = 0x101000

_CHILD = owned._CHILD + """
from ctypes import WinDLL, c_wchar_p, c_void_p, c_uint32, c_int32
import time
if sys.argv[3] == "window":
    user = WinDLL("user32.dll", winmode=0x800)
    kernel = WinDLL("kernel32.dll", winmode=0x800)
    create = user.CreateWindowExW
    create.argtypes = [c_uint32, c_wchar_p, c_wchar_p, c_uint32] + [c_int32] * 4 + [c_void_p] * 4
    create.restype = c_void_p
    kernel.GetCurrentThreadId.restype = c_uint32
    hwnd = create(0x08000000, "STATIC", "PowerPlanManager owned " + nonce,
                  0x90000000, 0, 0, 1, 1, None, None, None, None)
    if not hwnd:
        sys.exit(2)
    pending = ready.with_name("window.pending")
    pending.write_bytes(f"{nonce} {os.getpid()} {kernel.GetCurrentThreadId()} {hwnd}\\n".encode("ascii"))
    pending.replace(ready.with_name("window"))
stop = ready.with_name("stop")
end = time.monotonic() + 40
while time.monotonic() < end:
    if stop.exists():
        sys.exit(0)
    time.sleep(0.05)
sys.exit(3)
"""


def _mode(environ, platform, width):
    if platform != "win32" or width != 8 or environ.get(_FLAG) != "1":
        return None
    if (environ.get("GITHUB_ACTIONS") == environ.get("CI") == "true" and
            environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
            environ.get("RUNNER_OS") == "Windows" and environ.get("RUNNER_ARCH") == "X64"):
        return "hosted"
    if environ.get("GITHUB_ACTIONS") != "true" and environ.get(_CONTROLLED) == "1":
        return "isolated"
    return None


class _Blocked(Exception):
    pass


class _TrialFailure(Exception):
    pass


def _require(value):
    if not value:
        raise AssertionError("owned manual-priority evidence did not match")


def _unfiltered_primary(apis, process, sid):
    # TokenHasRestrictions is stricter than IsTokenRestricted (which only
    # tells whether restricting SIDs exist). The query gets a zeroed,
    # DWORD-aligned capacity and trusts only recognized returned lengths.
    handle = ctypes.c_void_p()
    if apis.advapi.OpenProcessToken(process, token._TOKEN_QUERY, ctypes.byref(handle)) != 1:
        return False
    token._owned(handle, (process,))
    try:
        flags, used = ctypes.c_uint32(), ctypes.c_uint32()
        if apis.advapi.GetTokenInformation(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags),
                                          ctypes.byref(used)) != 1:  # TokenHasRestrictions
            return False
        return (used.value in (1, 4) and flags.value == 0 and
                token._read_sid(apis, handle, token._TOKEN_USER) == sid)
    finally:
        token._close(apis, handle)


def _standard_caller(native):
    caller = native.caller()
    if caller is None or caller.elevation_type != 1:
        return None
    apis = native._apis
    return caller if _unfiltered_primary(apis, apis.kernel.GetCurrentProcess(), caller.sid) else None


def _native_authority():
    """Do not replace the product token or interactive observer."""
    try:
        return _standard_caller(manual._Native()) is not None
    except (OSError, ValueError, AttributeError, ctypes.ArgumentError, token._Rejected):
        return False


def _window_row(marker, nonce, pid, live):
    end = time.monotonic() + 6
    pattern = rb"%s %d ([1-9][0-9]{0,9}) ([1-9][0-9]{0,19})\n" % (nonce.encode("ascii"), pid)
    while time.monotonic() < end and live():
        try:
            data = owned._read_proof(marker, 128)
        except FileNotFoundError:
            time.sleep(0.02)
            continue
        except OSError as error:
            if getattr(error, "winerror", None) not in owned._SHARING_ERRORS:
                raise
            time.sleep(0.02)
            continue
        match = re.fullmatch(pattern, data)
        _require(match is not None)
        thread, handle = map(int, match.groups())
        _require(0 < thread < 2**32 and manual._owned(handle))
        return handle, thread, pid, ntpath.basename(sys.executable).lower(), "PowerPlanManager owned " + nonce
    raise AssertionError("owned window evidence did not arrive")


@contextmanager
def _one_child(kernel, *, visible):
    bind = owned._bind
    word, pointer, boolean = owned._DWORD, owned._VOID, wintypes.BOOL
    create_job = bind(kernel, "CreateJobObjectW", [pointer, owned._WIDE], pointer)
    set_limits = bind(kernel, "SetInformationJobObject", [pointer, ctypes.c_int, pointer, word], boolean)
    membership = bind(kernel, "IsProcessInJob", [pointer, pointer, ctypes.POINTER(boolean)], boolean)
    terminate = bind(kernel, "TerminateProcess", [pointer, word], boolean)
    close = bind(kernel, "CloseHandle", [pointer], boolean)
    exit_code = bind(kernel, "GetExitCodeProcess", [pointer, ctypes.POINTER(word)], boolean)
    with TemporaryDirectory(prefix="ppm-manual-owned-") as temp:
        ready = Path(temp) / "ready"
        nonce = uuid4().hex
        child = owned._ProcessInformation()
        job = create_job(None, None)
        owned._checked(manual._owned(job), "CreateJobObjectW")
        try:
            bounds = _ExtendedLimitInformation()
            bounds.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | owned._JOB_LIMIT_ACTIVE_PROCESS
            bounds.BasicLimitInformation.ActiveProcessLimit = 1
            owned._checked(set_limits(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                      ctypes.byref(bounds), ctypes.sizeof(bounds)), "SetInformationJobObject")
            owned._create_in_job(kernel, job, child, [
                sys.executable, "-I", "-S", "-B", "-c", _CHILD, str(ready), nonce, "window" if visible else "idle",
            ])
            belongs = boolean()
            owned._checked(membership(child.hProcess, job, ctypes.byref(belongs)), "IsProcessInJob")
            _require(belongs.value == 1)
            live = lambda: owned._wait_on(kernel, child.hProcess, 0) == owned._WAIT_TIMEOUT
            owned._wait_for_proof(child.dwProcessId, live, ready, nonce)
            row = _window_row(ready.with_name("window"), nonce, child.dwProcessId, live) if visible else None
            yield child.hProcess, child.dwProcessId, row
            ready.with_name("stop").touch(exist_ok=False)
            _require(owned._wait_on(kernel, child.hProcess, 5000) == owned._WAIT_OBJECT_0)
            code = word()
            owned._checked(exit_code(child.hProcess, ctypes.byref(code)), "GetExitCodeProcess")
            _require(code.value == 0)
        finally:
            try:
                if child.hProcess:
                    owned._dispose_owned(wait=lambda ms: owned._wait_on(kernel, child.hProcess, ms),
                                         terminate=lambda: owned._checked(terminate(child.hProcess, 1), "TerminateProcess"),
                                         close_job=lambda: owned._checked(close(job), "CloseHandle(job)"),
                                         close_process=lambda: owned._checked(close(child.hProcess), "CloseHandle(process)"))
                else:
                    owned._checked(close(job), "CloseHandle(empty job)")
            finally:
                if child.hThread:
                    owned._checked(close(child.hThread), "CloseHandle(primary thread)")


class _OwnedPort:
    """Explicitly test-only, real duplicate of the one launcher-created handle."""

    def __init__(self, kernel, owned_handle, instance, ask, writes):
        bind, pointer, word, boolean = owned._bind, owned._VOID, owned._DWORD, wintypes.BOOL
        parent = bind(kernel, "GetCurrentProcess", [], pointer)()
        duplicate = bind(kernel, "DuplicateHandle", [pointer, pointer, pointer, ctypes.POINTER(pointer),
                                                     word, boolean, word], boolean)
        self._close = bind(kernel, "CloseHandle", [pointer], boolean)
        result = pointer()
        owned._checked(duplicate(parent, owned_handle, parent, ctypes.byref(result),
                                 manual._WRITE_ACCESS, False, 0), "DuplicateHandle(owned writer)")
        _require(manual._owned(result.value) and result.value != owned_handle)
        self.handle = result.value
        self._instance, self.confirm, self._writes = instance, ask, writes
        try:
            self._reference, self._write = owned._native_calls(kernel, self.handle)
        except BaseException:
            self.close()
            raise

    def observe(self):
        observed = self._reference()
        _require(self.handle is not None and observed[:2] == self._instance)
        return _FROM_NATIVE.get(observed[2])

    def set_value(self, desired):
        _require(self.observe() is not None and desired in _NATIVE_CLASSES)
        self._write(_NATIVE_CLASSES[desired])
        self._writes.append(desired)
        return True

    def close(self):
        if self.handle is None:
            return False
        handle, self.handle = self.handle, None
        return self._close(handle) == 1


def _real_port(owned_handle, row, instance, ask, writes, allowed):
    """Take the real protected admission path only when already qualified."""
    class _NativeConfirmationInput(manual._Native):
        def ask(self, target, phase):
            # Scripted user choice. Nothing here substitutes security evidence.
            return ask(phase)

    native = _NativeConfirmationInput()
    caller = _standard_caller(native)
    _require(caller is not None)
    real_set = native._set
    def track(handle, value):
        _require(handle != owned_handle and native.identity(handle, row) == instance
                 and value in _FROM_NATIVE)
        wrote = real_set(handle, value)
        if wrote == 1:
            writes.append(_FROM_NATIVE[value])
        return wrote
    native._set = track
    reader = native.open(_READ_AND_WAIT, False, instance[0])
    _require(manual._owned(reader) and reader != owned_handle)
    try:
        _require(native.identity(reader, row) == instance and _unfiltered_primary(native._apis, reader, caller.sid))
        port = manual._open_one(native, reader, row, ProcessIdentity(*instance), allowed)
        _require(port is not None)
    finally:
        if native.close(reader) != 1:
            if "port" in locals() and port is not None:
                port.close()
            raise OSError("owned read handle close was not confirmed")
    return port


def _exercise(kernel, owner, pid, row):
    reference, change_externally = owned._native_calls(kernel, owner)
    initial = reference()
    _require(initial[0] == pid and initial[1] > 0 and initial[2] == owned._NORMAL)
    same = initial[:2]

    def expect(code):
        _require(reference() == (*same, code))

    for external in (False, True):
        prompts, writes, outside = [], [], []
        plan = iter((("apply", True), ("restore", True)) if external else
                    (("apply", True), ("restore", False), ("restore", True)))
        allowed = lambda: reference()[:2] == same

        def ask(phase):
            expected, response = next(plan)
            _require(phase == expected)
            prompts.append(phase)
            expect(owned._NORMAL if phase == "apply" else owned._BELOW_NORMAL)
            if external and phase == "restore":
                # Independent writer, the original launcher-held same instance.
                change_externally(owned._NORMAL)
                outside.append("external-normal")
                expect(owned._NORMAL)
            return response

        host = (_OwnedPort(kernel, owner, same, ask, writes) if row is None else
                _real_port(owner, row, same, ask, writes, allowed))
        try:
            round_ = manual._ManualRound(host, allowed)
        except BaseException:
            host.close()
            raise
        try:
            _require(round_.restore() == "unavailable" and not prompts and not writes)
            _require(round_.apply() == "applied")
            expect(owned._BELOW_NORMAL)
            if not external:
                _require(round_.restore() == "cancelled")
                expect(owned._BELOW_NORMAL)
                _require(writes == [Priority.BELOW_NORMAL])
                _require(round_.restore() == "restored")
                _require(prompts == ["apply", "restore", "restore"] and not outside)
                _require(writes == [Priority.BELOW_NORMAL, Priority.NORMAL])
            else:
                _require(round_.restore() == "changed_or_unavailable")
                _require(prompts == ["apply", "restore"] and outside == ["external-normal"])
                _require(writes == [Priority.BELOW_NORMAL])
            expect(owned._NORMAL)
            _require(round_.restore() == "unavailable")
        finally:
            _require(round_.close() is True)


def _run(mode):
    _require(manual._ENABLE_MANUAL_PRIORITY is False)
    qualified = _native_authority()
    if not qualified and mode != "hosted":
        raise _Blocked
    stage = "owned_launch"
    try:
        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800)
        with _one_child(kernel, visible=qualified) as (owner, pid, row):
            stage = "native_admission_or_round" if qualified else "owned_round"
            _exercise(kernel, owner, pid, row)
            stage = "owned_exit_or_cleanup"
        _require(manual._ENABLE_MANUAL_PRIORITY is False and not manual._NATIVE_CLEANUP_UNCONFIRMED.is_set())
    except Exception:
        raise _TrialFailure(stage) from None
    return _AUTHORITY if qualified else _BLOCKED


def _entry():
    mode = _mode(os.environ, sys.platform, ctypes.sizeof(ctypes.c_void_p))
    if not mode or sys.argv[1:] != [_COMMAND]:
        return 2
    try:
        result = _run(mode)
    except _Blocked:
        print(_CONTROLLED_BLOCK)
        return 3
    except _TrialFailure as error:
        print(_UNAVAILABLE + " stage=" + str(error))
        return 1
    except Exception:
        print(_UNAVAILABLE)
        return 1
    print(_SUMMARY.format(result), flush=True)
    return 0


class OwnedManualRoundGateTests(unittest.TestCase):
    def test_environments_never_default_to_acceptance(self):
        hosted = {_FLAG: "1", "GITHUB_ACTIONS": "true", "CI": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                  "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64"}
        self.assertEqual(_mode(hosted, "win32", 8), "hosted")
        for key in hosted:
            self.assertIsNone(_mode({**hosted, key: ""}, "win32", 8))
        self.assertIsNone(_mode(hosted, "linux", 8))
        self.assertIsNone(_mode(hosted, "win32", 4))
        self.assertEqual(_mode({_FLAG: "1", _CONTROLLED: "1"}, "win32", 8), "isolated")
        self.assertIsNone(_mode({_FLAG: "1", _CONTROLLED: "1", "GITHUB_ACTIONS": "true"}, "win32", 8))

    def test_ordinary_account_evidence_rejects_filtered_or_uncertain_token_and_closes_handle(self):
        api = Mock()
        sid = "fixture-sid"
        def open_token(process, access, result):
            self.assertEqual((process, access), (10, token._TOKEN_QUERY))
            ctypes.cast(result, ctypes.POINTER(ctypes.c_void_p)).contents.value = 20
            return 1
        api.advapi.OpenProcessToken.side_effect = open_token
        for used, raw, accepted in ((1, b"\x00", True), (4, b"\x00" * 4, True),
                                    (1, b"\x01", False), (4, b"\x01\x00\x00\x00", False),
                                    (2, b"\x00\x00", False)):
            def info(handle, kind, output, length, written):
                self.assertEqual((handle.value, kind, length), (20, 21, 4))
                ctypes.memmove(output, raw, used)
                ctypes.cast(written, ctypes.POINTER(ctypes.c_uint32)).contents.value = used
                return 1
            api.advapi.GetTokenInformation.side_effect = info
            with self.subTest(used=used, raw=raw), patch.object(token, "_read_sid", return_value=sid):
                self.assertEqual(_unfiltered_primary(api, 10, sid), accepted)
        self.assertEqual(api.kernel.CloseHandle.call_count, 5)

    def test_worker_denies_unapproved_environment(self):
        command = [sys.executable, "-E", "-S", "-B", os.path.abspath(__file__), _COMMAND]
        result = subprocess.run(command, capture_output=True, timeout=10, check=False,
                                env=dict(os.environ, **{_FLAG: "0", _CONTROLLED: "0"}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b"", b""))


if __name__ == "__main__":
    if sys.argv[1:] == [_COMMAND]:
        raise SystemExit(_entry())
    unittest.main()
