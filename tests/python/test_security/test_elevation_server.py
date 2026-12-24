import ctypes
import json
import os
import re
import tempfile
import threading
import time
import unittest
import uuid
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

import support
import elevation_support as es
from core.platform import elevation, elevation_server
from core.common import paths
from core.power import power_plans
from core.platform import system
from core.power import visibility
from desktop.app import startup


class ServerExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fake = support.MockPowerCfg()
        self.stack = [
            patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}),
            patch.object(power_plans, "read_timeouts", return_value={}),
            patch.object(power_plans, "_read_plan_name", side_effect=self.fake.native_plan_name),
            patch.object(system, "powercfg", self.fake),
        ]
        for patcher in self.stack:
            patcher.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for patcher in reversed(self.stack):
            patcher.stop()

    def activate_config(self, plan_id=es.PLAN_B):
        return elevation.SessionConfig(
            operation="activate", plan_id=plan_id
        ).validate()

    def save_config(self):
        return elevation.SessionConfig(
            operation="save", plan_id=support.PLAN_B, group_id=support.GROUP,
            setting_id=support.RANGE,
        ).validate()

    def test_setactive_validates_binding_and_current_state(self):
        config = self.activate_config()
        result = elevation_server.execute_local(
            config, "setactive",
            {"PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A},
        )
        self.assertTrue(result["Changed"])
        self.assertEqual(es.PLAN_B, self.fake.active)
        with self.assertRaises(elevation.ElevationUnconfirmed):
            elevation_server.assert_unchanged(
                config, "setactive",
                {"PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A},
            )

    def test_setactive_rejects_other_plan_and_stale_expected(self):
        config = self.activate_config()
        for payload in (
            {"PlanId": support.PLAN_A, "ExpectedActive": support.PLAN_A},
            {"PlanId": es.PLAN_B, "ExpectedActive": es.PLAN_C},
        ):
            with self.assertRaises(elevation.PrimitiveDenied):
                elevation_server.execute_local(config, "setactive", payload)
        self.assertEqual(support.PLAN_A, self.fake.active)
        self.assertEqual([], self.fake.writes())

    def test_setactive_does_not_claim_an_external_switch_to_the_same_target(self):
        self.fake.active = es.PLAN_B
        with self.assertRaises(elevation.PrimitiveDenied) as stale:
            elevation_server.execute_local(self.activate_config(), "setactive", {
                "PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A,
            })
        self.assertEqual(stale.exception.code, "state_changed")
        self.assertEqual([], self.fake.writes())

    def test_setvalue_rejects_stale_baseline_and_writes_with_readback(self):
        config = self.save_config()
        with self.assertRaises(elevation.PrimitiveDenied) as stale:
            elevation_server.execute_local(config, "setvalue", {
                "PlanId": support.PLAN_B, "GroupId": support.GROUP,
                "SettingId": support.RANGE, "Side": "Ac", "Value": 120,
                "ExpectedAc": 61, "ExpectedDc": 30,
            })
        self.assertEqual("state_changed", stale.exception.code)
        self.assertEqual([], self.fake.writes())

        result = elevation_server.execute_local(config, "setvalue", {
            "PlanId": support.PLAN_B, "GroupId": support.GROUP,
            "SettingId": support.RANGE, "Side": "Ac", "Value": 120,
            "ExpectedAc": 60, "ExpectedDc": 30,
        })
        self.assertTrue(result["Changed"])
        self.assertEqual(120, self.fake.plans[support.PLAN_B]["ac"])
        self.assertIn("/setacvalueindex", self.fake.verbs())

    def test_setvalue_rejects_out_of_range_and_wrong_binding(self):
        config = self.save_config()
        for payload in (
            {"PlanId": support.PLAN_B, "GroupId": support.GROUP,
             "SettingId": support.RANGE, "Side": "Ac", "Value": 121,
             "ExpectedAc": 60, "ExpectedDc": 30},
            {"PlanId": support.PLAN_B, "GroupId": support.GROUP,
             "SettingId": support.RANGE, "Side": "Xx", "Value": 120,
             "ExpectedAc": 60, "ExpectedDc": 30},
            {"PlanId": support.PLAN_B, "GroupId": es.OTHER_SETTING,
             "SettingId": support.RANGE, "Side": "Ac", "Value": 120,
             "ExpectedAc": 60, "ExpectedDc": 30},
        ):
            with self.assertRaises(elevation.PrimitiveDenied):
                elevation_server.execute_local(config, "setvalue", payload)
        self.assertEqual([], self.fake.writes())

    def test_copy_and_rename_are_bound_to_the_new_guid(self):
        new_id = es.PLAN_C
        config = elevation.SessionConfig(
            operation="copy", plan_id=support.PLAN_A, new_id=new_id,
            name="复制 & 中文",
        ).validate()
        elevation_server.execute_local(
            config, "duplicate",
            {"SourceId": support.PLAN_A, "NewId": new_id},
        )
        elevation_server.execute_local(
            config, "changename",
            {"PlanId": new_id, "Name": "复制 & 中文",
             "ExpectedName": "平衡 (默认)"},
        )
        self.assertEqual("复制 & 中文", self.fake.plans[new_id]["name"])
        with self.assertRaises(elevation.PrimitiveDenied):
            elevation_server.execute_local(config, "changename", {
                "PlanId": support.PLAN_A, "Name": "复制 & 中文",
                "ExpectedName": "平衡 (默认)",
            })

    def test_delete_rejects_active_and_last_plan(self):
        config = elevation.SessionConfig(
            operation="delete", plan_id=support.PLAN_A
        ).validate()
        with self.assertRaises(elevation.PrimitiveDenied):
            elevation_server.execute_local(
                config, "delete",
                {"PlanId": support.PLAN_A, "ExpectedName": "平衡 (默认)"},
            )
        self.fake.plans.pop(support.PLAN_B)
        with self.assertRaises(elevation.PrimitiveDenied):
            elevation_server.execute_local(
                config, "delete",
                {"PlanId": support.PLAN_A, "ExpectedName": "平衡 (默认)"},
            )
        self.assertEqual([], self.fake.writes())

    def test_rename_rejects_stale_name_before_writing(self):
        config = elevation.SessionConfig(
            operation="rename", plan_id=support.PLAN_B, name="requested"
        ).validate()
        with self.assertRaises(elevation.PrimitiveDenied) as caught:
            elevation_server.execute_local(config, "changename", {
                "PlanId": support.PLAN_B, "Name": "requested", "ExpectedName": "stale",
            })
        self.assertEqual("state_changed", caught.exception.code)
        self.assertFalse(caught.exception.unconfirmed)
        self.assertNotIn("/changename", self.fake.verbs())

    def test_rename_external_change_after_write_is_unknown(self):
        config = elevation.SessionConfig(
            operation="rename", plan_id=support.PLAN_B, name="requested"
        ).validate()

        def raced(*arguments, **options):
            result = self.fake(*arguments, **options)
            if arguments[0] == "/changename":
                self.fake.plans[support.PLAN_B]["name"] = "external after write"
            return result

        with patch.object(system, "powercfg", side_effect=raced):
            with self.assertRaises(elevation.PrimitiveDenied) as caught:
                elevation_server.execute_local(config, "changename", {
                    "PlanId": support.PLAN_B, "Name": "requested", "ExpectedName": "测试计划",
                })
        self.assertEqual("unconfirmed", caught.exception.code)
        self.assertTrue(caught.exception.unconfirmed)
        self.assertEqual(1, self.fake.verbs().count("/changename"))
        self.assertEqual("external after write", self.fake.plans[support.PLAN_B]["name"])

    def test_rename_name_read_failure_after_write_is_unknown(self):
        config = elevation.SessionConfig(
            operation="rename", plan_id=support.PLAN_B, name="requested"
        ).validate()

        def read_name(plan_id):
            if plan_id == support.PLAN_B and "/changename" in self.fake.verbs():
                raise OSError("name read failed after write")
            return self.fake.native_plan_name(plan_id)

        with patch.object(power_plans, "_read_plan_name", side_effect=read_name):
            with self.assertRaises(elevation.PrimitiveDenied) as caught:
                elevation_server.execute_local(config, "changename", {
                    "PlanId": support.PLAN_B, "Name": "requested", "ExpectedName": "测试计划",
                })
        self.assertEqual("unconfirmed", caught.exception.code)
        self.assertTrue(caught.exception.unconfirmed)
        self.assertEqual(1, self.fake.verbs().count("/changename"))
        self.assertEqual("requested", self.fake.plans[support.PLAN_B]["name"])

    def test_delete_rejects_stale_expected_name(self):
        config = elevation.SessionConfig(
            operation="delete", plan_id=support.PLAN_B
        ).validate()
        with self.assertRaises(elevation.PrimitiveDenied) as caught:
            elevation_server.execute_local(
                config, "delete",
                {"PlanId": support.PLAN_B, "ExpectedName": "旧名称"},
            )
        self.assertEqual("state_changed", caught.exception.code)
        self.assertEqual([], self.fake.writes())

    def test_import_only_uses_staged_file_and_new_guid(self):
        staging_id = "a" * 32
        directory = paths.data_directory() / "ElevationStaging" / staging_id
        directory.mkdir(parents=True)
        (directory / "plan.pow").write_text(
            json.dumps({"name": "staged", "ac": 1, "dc": 2}), encoding="utf-8"
        )
        config = elevation.SessionConfig(
            operation="import", new_id=es.PLAN_C, staging_id=staging_id
        ).validate()
        result = elevation_server.execute_local(
            config, "import", {"NewId": es.PLAN_C, "StagingId": staging_id}
        )
        self.assertTrue(result["Changed"])
        self.assertIn(es.PLAN_C, self.fake.plans)
        calls = [call for call in self.fake.calls if call[0] == "/import"]
        self.assertEqual(1, len(calls))
        self.assertEqual(
            str(directory / "plan.pow"), calls[0][1]
        )
        with self.assertRaises(elevation.PrimitiveDenied):
            elevation_server.execute_local(config, "import", {
                "NewId": es.PLAN_C, "StagingId": "b" * 32,
            })

    def test_visibility_clear_and_restore_rules(self):
        values = {support.GROUP + "/" + support.RANGE: 7}
        writes = []

        def state(group, setting):
            key = group + "/" + setting
            return {
                "GroupId": group, "SettingId": setting, "Exists": True,
                "Kind": "DWord", "Value": values[key],
                "Hidden": bool(values[key] & 1),
            }

        def write(group, setting, value):
            writes.append((group, setting, value))
            values[group + "/" + setting] = value

        config = elevation.SessionConfig(
            operation="visibility", group_id=support.GROUP,
            setting_id=support.RANGE,
        ).validate()
        with patch.object(visibility, "get_attribute_state", side_effect=state), \
                patch.object(visibility, "write_attribute_value", side_effect=write):
            elevation_server.execute_local(config, "visibility", {
                "GroupId": support.GROUP, "SettingId": support.RANGE,
                "Mode": "clear", "ExpectedValue": 7, "TargetValue": 6,
            })
            self.assertEqual(6, values[support.GROUP + "/" + support.RANGE])
            elevation_server.execute_local(config, "visibility", {
                "GroupId": support.GROUP, "SettingId": support.RANGE,
                "Mode": "restore", "ExpectedValue": 6, "TargetValue": 7,
            })
            self.assertEqual(7, values[support.GROUP + "/" + support.RANGE])
            with self.assertRaises(elevation.PrimitiveDenied):
                elevation_server.execute_local(config, "visibility", {
                    "GroupId": support.GROUP, "SettingId": support.RANGE,
                    "Mode": "clear", "ExpectedValue": 7, "TargetValue": 5,
                })
        self.assertEqual([(support.GROUP, support.RANGE, 6),
                          (support.GROUP, support.RANGE, 7)], writes)


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.config = es.helper_config(
            "activate", plan_id=es.PLAN_B
        )
        self.executor = es.RecordingExecutor()

    def start(self, channel):
        thread = threading.Thread(
            target=elevation_server._serve_channel,
            args=(self.config, channel, self.executor), daemon=True,
        )
        thread.start()
        return thread

    def test_valid_request_executes_and_replay_is_rejected(self):
        server, client = es.socket_pair()
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        thread = self.start(server)
        message = es.request(self.config, 1, "setactive", {
            "PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A,
        })
        client.write_frame(message)
        response = client.read_frame()
        self.assertTrue(response["Ok"])
        self.assertEqual([("setactive", message["Payload"])], self.executor.calls)

        client.write_frame(message)
        response = client.read_frame()
        self.assertFalse(response["Ok"])
        self.assertEqual("protocol_error", response["Code"])
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_unknown_field_wrong_session_and_sequence_gap_are_rejected(self):
        cases = []
        extra = es.request(self.config, 1, "setactive", {
            "PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A,
        })
        extra["Extra"] = True
        cases.append(extra)
        cases.append(es.request(
            self.config, 1, "setactive",
            {"PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A},
            session_id=es.PLAN_C,
        ))
        gap = es.request(self.config, 2, "setactive", {
            "PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A,
        })
        cases.append(gap)
        for message in cases:
            server, client = es.socket_pair()
            self.addCleanup(server.close)
            self.addCleanup(client.close)
            thread = self.start(server)
            client.write_frame(message)
            response = client.read_frame()
            self.assertFalse(response["Ok"])
            self.assertEqual("protocol_error", response["Code"])
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual([], self.executor.calls)

    def test_executor_denial_and_unconfirmed_are_structured(self):
        for error, code, unconfirmed in (
            (elevation.PrimitiveDenied("拒绝", code="access_denied"),
             "access_denied", False),
            (elevation.PrimitiveDenied("未知", code="unconfirmed",
                                       unconfirmed=True),
             "unconfirmed", True),
        ):
            config = es.helper_config("activate", plan_id=es.PLAN_B)
            executor = es.RecordingExecutor({"setactive": error})
            server, client = es.socket_pair()
            self.addCleanup(server.close)
            self.addCleanup(client.close)
            thread = threading.Thread(
                target=elevation_server._serve_channel,
                args=(config, server, executor), daemon=True,
            )
            thread.start()
            client.write_frame(es.request(config, 1, "setactive", {
                "PlanId": es.PLAN_B, "ExpectedActive": support.PLAN_A,
            }))
            response = client.read_frame()
            self.assertFalse(response["Ok"])
            self.assertEqual(code, response["Code"])
            self.assertEqual(unconfirmed, response["Unconfirmed"])
            client.close()
            thread.join(2)

    def test_oversized_frame_closes_without_execution(self):
        server, client = es.socket_pair()
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        thread = self.start(server)
        import struct
        client.sock.sendall(struct.pack("<I", elevation.MAX_MESSAGE + 1))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], self.executor.calls)


class PeerVerificationTests(unittest.TestCase):
    def setUp(self):
        # The production pipe requests a Medium mandatory label
        # (S:(ML;;NW;;;ME)). A Low-integrity test shell cannot create that
        # label (Win32 error 1314), so these four native-pipe cases are not
        # runnable there. A normal medium-integrity desktop runs them.
        if startup.process_integrity_level() == 'Low':
            raise unittest.SkipTest(
                'Low integrity shell cannot create the Medium-labeled pipe'
            )
        self.peer_checked = threading.Event()
        original = elevation.verify_client
        def verify(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            finally:
                self.peer_checked.set()
        patcher = patch.object(elevation, "verify_client", side_effect=verify)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _readonly_connect(self, name):
        self.peer_checked.clear()
        deadline = time.monotonic() + 5
        path = "\\\\.\\pipe\\" + name
        while time.monotonic() < deadline:
            if elevation._kernel32.WaitNamedPipeW(path, 200):
                break
            time.sleep(0.02)
        ctypes.set_last_error(0)
        handle = elevation._kernel32.CreateFileW(
            path, elevation.GENERIC_READ, 0, None, elevation.OPEN_EXISTING,
            0, None,
        )
        if not handle or handle == elevation.INVALID_HANDLE_VALUE:
            raise OSError(ctypes.get_last_error(), "open pipe")
        # Keep the peer alive until the server actually checked its identity;
        # closing immediately can race ConnectNamedPipe and produce error 232.
        if not self.peer_checked.wait(3):
            elevation.close_handle(handle)
            self.fail("server did not verify connected peer")
        return handle

    def test_real_pipe_accepts_same_pid_and_rejects_wrong_pid(self):
        config = es.helper_config("activate", plan_id=es.PLAN_B)
        ready = threading.Event()
        result = []
        thread = threading.Thread(
            target=lambda: result.append(
                elevation_server.serve(config, es.RecordingExecutor(),
                                       ready=ready)
            ),
            daemon=True,
        )
        thread.start()
        self.assertTrue(ready.wait(3))
        handle = self._readonly_connect(config.pipe)
        elevation.close_handle(handle)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual([0], result)

        wrong = es.helper_config(
            "activate", plan_id=es.PLAN_B,
            parent_pid=os.getpid() + 10000,
        )
        ready = threading.Event()
        result = []
        thread = threading.Thread(
            target=lambda: result.append(
                elevation_server.serve(wrong, es.RecordingExecutor(),
                                       ready=ready)
            ),
            daemon=True,
        )
        thread.start()
        self.assertTrue(ready.wait(3))
        try:
            handle = self._readonly_connect(wrong.pipe)
            elevation.close_handle(handle)
        except OSError:
            pass
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual([3], result)

    def test_cross_user_peer_is_rejected(self):
        config = es.helper_config("activate", plan_id=es.PLAN_B)
        ready = threading.Event()
        result = []
        real_current = elevation.current_identity()
        real_process = elevation.process_identity

        def identity(pid):
            value = real_process(pid)
            if pid == os.getpid():
                return dict(value, sid="S-1-5-21-0-0-0-9999")
            return value

        thread = threading.Thread(
            target=lambda: result.append(
                elevation_server.serve(config, es.RecordingExecutor(),
                                       ready=ready)
            ),
            daemon=True,
        )
        thread.start()
        self.assertTrue(ready.wait(3))
        with patch.object(elevation, "current_identity", return_value=real_current), \
                patch.object(elevation, "process_identity", side_effect=identity):
            try:
                handle = self._readonly_connect(config.pipe)
                elevation.close_handle(handle)
            except OSError:
                pass
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual([3], result)

    def test_real_pipe_framing_over_test_pipe(self):
        """Exercise Win32 ReadFile/WriteFile framing with a test-only null DACL.

        The low-integrity test sandbox denies write access to a user-SID-only
        pipe, so the production DACL is verified separately by inspection.
        """
        name = elevation.new_pipe_name()
        handle = elevation.create_server_pipe(name)
        errors = []

        def server():
            try:
                elevation.connect_server_pipe(handle)
                request = elevation.read_frame(handle)
                elevation.write_frame(
                    handle,
                    elevation.response_message(
                        request["RequestId"], ok=True,
                        result={"Echo": request["Payload"]},
                    ),
                )
            except Exception as error:
                errors.append(error)
            finally:
                elevation.close_handle(handle)

        thread = threading.Thread(target=server, daemon=True)
        thread.start()
        client = elevation.connect_pipe(name, expected_server_pid=os.getpid())
        self.addCleanup(elevation.close_handle, client)
        message = elevation.request_message(
            str(uuid.uuid4()), 1, int(time.time()) + 60,
            "setactive", {"PlanId": es.PLAN_A},
        )
        elevation.write_frame(client, message)
        response = elevation.read_frame(client)
        self.assertTrue(response["Ok"])
        self.assertEqual(message["Payload"], response["Result"]["Echo"])
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], errors)

    def test_pipe_dacl_is_current_user_only(self):
        name = elevation.new_pipe_name()
        handle = elevation.create_server_pipe(name)
        self.addCleanup(elevation.close_handle, handle)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.GetSecurityInfo.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID),
        ]
        advapi32.GetSecurityInfo.restype = wintypes.DWORD
        advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
        dacl = wintypes.LPVOID()
        descriptor = wintypes.LPVOID()
        result = advapi32.GetSecurityInfo(
            handle, 6, 0x14, None, None, ctypes.byref(dacl), None,
            ctypes.byref(descriptor),
        )
        self.assertEqual(0, result)
        text = wintypes.LPWSTR()
        size = wintypes.DWORD()
        self.assertTrue(advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, 0x14, ctypes.byref(text), ctypes.byref(size)
        ))
        try:
            sddl = text.value
        finally:
            elevation._kernel32.LocalFree(text)
            elevation._kernel32.LocalFree(descriptor)
        identity = elevation.current_identity()
        self.assertIn("(ML;;NW;;;ME)", sddl)
        dacl_part = sddl.split("S:", 1)[0]
        match = re.fullmatch(r"D:P\(A;;FA;;;([^()]+)\)", dacl_part)
        self.assertIsNotNone(match, sddl)
        advapi32.ConvertStringSidToSidW.argtypes = [
            wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID)
        ]
        advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [
            wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        psid = wintypes.LPVOID()
        self.assertTrue(advapi32.ConvertStringSidToSidW(
            match.group(1), ctypes.byref(psid)
        ))
        try:
            sid_text = wintypes.LPWSTR()
            self.assertTrue(advapi32.ConvertSidToStringSidW(
                psid, ctypes.byref(sid_text)
            ))
            try:
                self.assertEqual(identity["sid"], sid_text.value)
            finally:
                elevation._kernel32.LocalFree(sid_text)
        finally:
            elevation._kernel32.LocalFree(psid)
        self.assertNotIn("WD", sddl)
        self.assertNotIn("AU", sddl)
        self.assertNotIn("BU", sddl)


if __name__ == "__main__":
    unittest.main()
