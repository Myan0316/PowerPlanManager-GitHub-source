"""The source-only self-check uses a bounded, redacted local stdio exchange."""

import asyncio
from importlib.metadata import PackageNotFoundError, version
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

SOURCE = Path(__file__).resolve().parents[3] / "src"
sys.path.insert(0, str(SOURCE))

import agent_stdio_selfcheck as check
from desktop.rules import rule_profile_win_localappdata as known


WIRE = '''
import json,sys,time
mode=sys.argv[1]
def get(method, params=None):
    request=json.loads(sys.stdin.readline())
    assert request["jsonrpc"]=="2.0" and request["method"]==method
    if params is not None: assert request["params"]==params
    return request

def reply(request, result, bad_id=False):
    print(json.dumps({"jsonrpc":"2.0","id":(True if bad_id else request["id"]),"result":result}), flush=True)

opening=get("initialize")
if mode=="timeout":
    time.sleep(10)
    sys.exit(0)
if mode=="oversize":
    print("x"*40000, flush=True)
    sys.exit(0)
reply(opening, {"protocolVersion":"2025-11-25","capabilities":{"tools":{}},
                "serverInfo":{"name":"PowerPlanManager Read-Only","version":"1"}}, mode=="bad_id")
if mode=="bad_id": sys.exit(0)
assert "id" not in get("notifications/initialized")
listing=get("tools/list",{})
tool={"name":"get_capabilities","annotations":{"readOnlyHint":mode!="non_readonly"}}
reply(listing,{"tools":[tool]})
if mode=="non_readonly":
    assert not sys.stdin.readline()
    sys.exit(0)
call=get("tools/call",{"name":"get_capabilities","arguments":{}})
result={"status":"denied","reason":"external_read_not_enabled"} if mode=="denied" else {
    "query":"get_capabilities","result":{"schema_version":1,"permission":"read_only",
      "external_access":"read_only","queries":{"get_capabilities":{"available":True}},
      "private":"never display this"}}
reply(call,{"structuredContent":result})
assert not sys.stdin.readline()
if mode=="linger": time.sleep(10)
if mode=="extra": print("private stderr-like output on stdout", flush=True)
if mode=="failed_exit": sys.exit(1)
'''


class SourceStdioSelfCheckTests(unittest.TestCase):
    def test_fixed_cli_rejects_other_arguments_and_never_shows_private_diagnostics(self):
        with patch.object(check, "_run", side_effect=AssertionError("must not start")):
            output = io.StringIO()
            code = check.main(["C:\\not-a-command.exe", "PRIVATE"], output)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output.getvalue()), {
                "status": "unexpected_arguments", "external_client": "not_checked"})
            output = io.StringIO()
            self.assertEqual(check.main(["--help"], output), 0)
            self.assertEqual(json.loads(output.getvalue())["external_client"], "not_checked")

    def test_actual_source_cli_is_gated_without_ordinary_windows(self):
        if os.name == "nt":
            self.skipTest("no Windows process started by this case")
        result = subprocess.run([sys.executable, "-I", "-B", str(SOURCE / "agent_stdio_selfcheck.py")],
                                check=False, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {"status": "source_environment_unavailable",
                                                    "external_client": "not_checked"})

    def test_real_pipes_and_actual_child_process_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp) / "trusted_fixture.py"
            fixture.write_text(WIRE, encoding="utf-8")
            for case, expected in (
                ("ok", "local_stdio_verified"), ("denied", "permission_disabled"),
                ("bad_id", "transport_failed"), ("non_readonly", "transport_failed"),
                ("oversize", "transport_failed"), ("timeout", "timeout"),
                ("linger", "exit_failed"), ("extra", "exit_failed"), ("failed_exit", "exit_failed"),
            ):
                with self.subTest(case=case):
                    result = asyncio.run(check._probe(
                        [sys.executable, "-I", "-B", str(fixture), case], dict(os.environ), temp,
                        {"get_capabilities"}, exchange_seconds=0.7 if case == "timeout" else 8,
                        exit_seconds=1.0,
                    ))
                    self.assertEqual(result, expected)

    def test_missing_or_unapproved_sdk_never_starts_the_child(self):
        with patch.object(check, "_windows_context", return_value=object()), \
                patch.object(check, "_probe", side_effect=AssertionError("no process")), \
                patch.object(check, "version", return_value="1.29.0"):
            self.assertEqual(check._run(), "sdk_unavailable")

    def test_native_root_spellings_not_inherited_guesses_are_forwarded(self):
        native_profile = r"C:\Users\Tester\AppData\Local"
        native_system = r"C:\Windows"
        candidates = {"LOCALAPPDATA": native_profile.lower(), "SystemRoot": native_system.lower(),
                      "irrelevant_secret": "do not copy"}
        chosen = known.LocalAppDataRead(known.LocalAppDataStatus.CANDIDATE, native_profile)
        kernel = SimpleNamespace(GetDriveTypeW=Mock(return_value=3))
        with patch.object(known, "locate_local_app_data", return_value=chosen), \
                patch.object(check, "_native_system_windows", return_value=native_system), \
                patch.object(check, "_local_path", return_value=True) as local:
            env = check._verified_environment(kernel, inherited=candidates)
            self.assertEqual(env, {"LOCALAPPDATA": native_profile, "SystemRoot": native_system})
            self.assertEqual(str(local.call_args_list[0].args[0]), native_profile)
            self.assertEqual(str(local.call_args_list[1].args[0]), native_system)
            local.reset_mock()
            for wrong in (dict(candidates, LOCALAPPDATA=r"C:\Users\Another\AppData\Local"),
                          dict(candidates, SystemRoot=r"D:\OtherWindows"),
                          dict(candidates, LOCALAPPDATA=""),
                          dict(candidates, SystemRoot=None)):
                self.assertIsNone(check._verified_environment(kernel, inherited=wrong))
            local.assert_not_called()

    def test_absent_invalid_and_denied_native_roots_never_select_environment(self):
        profile = r"C:\Users\Tester\AppData\Local"
        candidates = {"LOCALAPPDATA": profile, "SystemRoot": r"C:\Windows"}
        kernel = SimpleNamespace(GetDriveTypeW=Mock(return_value=3))
        native = known.LocalAppDataRead(known.LocalAppDataStatus.CANDIDATE, profile)
        for false in [known.LocalAppDataRead(known.LocalAppDataStatus.UNAVAILABLE),
                      known.LocalAppDataRead(known.LocalAppDataStatus.CANDIDATE, "not absolute")]:
            with patch.object(known, "locate_local_app_data", return_value=false), \
                    patch.object(check, "_native_system_windows", return_value=r"C:\Windows"), \
                    patch.object(check, "_local_path", side_effect=AssertionError("must not select paths")):
                self.assertIsNone(check._verified_environment(kernel, inherited=candidates))
        for wrong in (None, r"C:\OtherWindows", r"\\remote\Windows"):
            with patch.object(known, "locate_local_app_data", return_value=native), \
                    patch.object(check, "_native_system_windows", return_value=wrong), \
                    patch.object(check, "_local_path", side_effect=AssertionError("must not select paths")):
                self.assertIsNone(check._verified_environment(kernel, inherited=candidates))

    def test_system_directory_query_requires_a_native_terminator_and_consistent_length(self):
        actual = r"C:\Windows"
        def system_directory(terminated, returned):
            def read(buf, size):
                self.assertEqual(len(buf), size)
                for index, char in enumerate(actual):
                    buf[index] = char
                if terminated:
                    buf[len(actual)] = "\0"
                return returned
            return SimpleNamespace(GetSystemWindowsDirectoryW=Mock(side_effect=read))

        self.assertEqual(check._native_system_windows(system_directory(True, len(actual))), actual)
        for terminator, evidence in ((False, len(actual)), (True, len(actual) + 1),
                                     (True, 0), (True, 32767), (True, True)):
            self.assertIsNone(check._native_system_windows(system_directory(terminator, evidence)))

    def test_context_mismatch_and_unknown_token_prevent_spawn(self):
        with patch.object(check, "_windows_context", return_value=(SOURCE, Path(sys.executable), object())), \
                patch.object(check, "version", return_value=check.SDK), \
                patch.object(check, "_ordinary_source_token", return_value=True) as token, \
                patch.object(check, "_verified_environment", return_value=None) as env, \
                patch.object(check, "_probe", side_effect=AssertionError("must not start")):
            self.assertEqual(check._run(), "source_environment_unavailable")
            token.return_value = False
            env.reset_mock()
            self.assertEqual(check._run(), "ordinary_user_required")
            env.assert_not_called()

    def test_environment_metadata_and_startup_errors_are_fixed_and_redacted(self):
        test_context = (SOURCE, Path(sys.executable), object())
        with patch.object(check, "_windows_context", return_value=test_context), \
                patch.object(check, "version", side_effect=OSError(r"C:\PRIVATE\bad metadata")), \
                patch.object(check, "_probe", side_effect=AssertionError("must not start")):
            self.assertEqual(check._run(), "sdk_unavailable")
        with patch.object(check, "_run", side_effect=ImportError(r"C:\PRIVATE\bad import")):
            output = io.StringIO()
            self.assertEqual(check.main([], output), 2)
            self.assertEqual(json.loads(output.getvalue()), {
                "status": "local_check_unavailable", "external_client": "not_checked"})
        create = AsyncMock(side_effect=OSError(r"C:\PRIVATE\pipe broke"))
        with patch.object(check.asyncio, "create_subprocess_exec", create):
            result = asyncio.run(check._probe([], {}, SOURCE, {"get_capabilities"}))
            self.assertEqual(result, "launch_unconfirmed")
            create.assert_awaited_once()

    def test_cleanup_error_and_unconfirmed_exit_never_report_success_or_retry(self):
        for wait_result, kill_error, expected in (
            (OSError(r"C:\PRIVATE\pipe"), OSError(r"C:\PRIVATE\kill"), "exit_unconfirmed"),
            (None, None, "exit_unconfirmed"),
        ):
            child = SimpleNamespace(returncode=None,
                stdin=SimpleNamespace(close=Mock(side_effect=OSError(r"C:\PRIVATE\pipe close"))),
                stdout=SimpleNamespace(read=AsyncMock(side_effect=OSError(r"C:\PRIVATE\read"))),
                wait=AsyncMock(), kill=Mock(side_effect=kill_error))
            if isinstance(wait_result, Exception):
                child.wait.side_effect = wait_result
            else:
                child.wait.return_value = wait_result
            create = AsyncMock(return_value=child)
            with patch.object(check._Wire, "exchange", AsyncMock(return_value="local_stdio_verified")), \
                    patch.object(check.asyncio, "create_subprocess_exec", create):
                self.assertEqual(asyncio.run(check._probe([], {}, SOURCE, {"get_capabilities"})), expected)
            create.assert_awaited_once()
            child.kill.assert_called_once()
            child.stdin.close.assert_called_once()
            self.assertLessEqual(child.wait.await_count, 2)

    def test_actual_project_stdio_when_pinned_sdk_is_installed(self):
        try:
            if version("mcp") != check.SDK:
                self.skipTest("repository-pinned MCP 2.4.0 is required")
        except PackageNotFoundError:
            self.skipTest("optional pinned MCP SDK unavailable")
        from core.assistant.read_queries import QUERY_NAMES

        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp)
            settings = profile / "PowerPlanManager" / "settings.json"
            for enabled, expected in ((False, "permission_disabled"), (True, "local_stdio_verified")):
                if enabled:
                    settings.parent.mkdir()
                    settings.write_text('{"ExternalReadOnly":true}', encoding="utf-8")
                result = asyncio.run(check._probe(
                    [sys.executable, "-I", "-B", "-X", "utf8", "-c", check._BOOTSTRAP, str(SOURCE)],
                    dict(os.environ, LOCALAPPDATA=str(profile)), SOURCE, set(QUERY_NAMES),
                ))
                self.assertEqual(result, expected)
            self.assertEqual(list(settings.parent.iterdir()), [settings])
