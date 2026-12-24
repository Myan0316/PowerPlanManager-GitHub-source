import ctypes
import json
import os
import struct
import unittest
from unittest.mock import patch

import support  # noqa: F401  (adds src to sys.path)
import elevation_support as es
from core.platform import elevation, system as system_module


class FrameTests(unittest.TestCase):
    def test_length_prefixed_json_round_trip(self):
        message = {"Version": 1, "Text": "中文 & quotes \"x\""}
        frame = elevation.encode_frame(message)
        length = struct.unpack("<I", frame[:4])[0]
        self.assertEqual(len(frame) - 4, length)
        self.assertEqual(message, elevation.decode_json(frame[4:]))

    def test_oversized_malformed_and_duplicate_json_are_rejected(self):
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.encode_frame({"x": "a" * (elevation.MAX_MESSAGE + 1)})
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.decode_json(b"\xff\xfe")
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.decode_json(b'{"a":1,"a":2}')
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.decode_json(b"NaN")

    def test_socket_channel_uses_the_same_frames(self):
        left, right = es.socket_pair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        left.write_frame({"Hello": "中文"})
        self.assertEqual({"Hello": "中文"}, right.read_frame())


class SessionConfigTests(unittest.TestCase):
    def test_valid_operations_and_bindings(self):
        cases = [
            ("activate", {"plan_id": es.PLAN_A}),
            ("copy", {"plan_id": es.PLAN_A, "new_id": es.PLAN_B, "name": "副本"}),
            ("rename", {"plan_id": es.PLAN_A, "name": "新名称"}),
            ("delete", {"plan_id": es.PLAN_A}),
            ("import", {"new_id": es.PLAN_B, "staging_id": "a" * 32}),
            ("save", {"plan_id": es.PLAN_A, "group_id": es.GROUP,
                      "setting_id": es.SETTING}),
            ("visibility", {"group_id": es.GROUP, "setting_id": es.SETTING}),
        ]
        for operation, binding in cases:
            config = elevation.SessionConfig(operation=operation, **binding)
            self.assertIs(config, config.validate())

    def test_group_level_visibility_allows_empty_setting(self):
        config = elevation.SessionConfig(
            operation="visibility", group_id=es.GROUP, setting_id=""
        ).validate()
        self.assertEqual("", config.setting_id)

    def test_unknown_extra_invalid_and_missing_fields_are_rejected(self):
        bad = [
            {"operation": "explode", "plan_id": es.PLAN_A},
            {"operation": "activate"},
            {"operation": "activate", "plan_id": "not-a-guid"},
            {"operation": "activate", "plan_id": es.PLAN_A, "name": "x"},
            {"operation": "save", "plan_id": es.PLAN_A, "group_id": es.GROUP,
             "setting_id": ""},
            {"operation": "import", "new_id": es.PLAN_B,
             "staging_id": "../escape"},
        ]
        for values in bad:
            with self.assertRaises(elevation.ElevationError, msg=values):
                elevation.SessionConfig(**values).validate()

    def test_mapping_requires_exact_fields(self):
        config = elevation.SessionConfig(operation="activate",
                                         plan_id=es.PLAN_A)
        mapping = config.to_mapping()
        self.assertEqual(config, elevation.SessionConfig.from_mapping(mapping))
        mapping["unknown"] = 1
        with self.assertRaises(elevation.ElevationError):
            elevation.SessionConfig.from_mapping(mapping)


class ResponseTests(unittest.TestCase):
    def test_response_validation_and_structured_errors(self):
        request_id = "44444444-4444-4444-8444-444444444444"
        ok = elevation.response_message(request_id, ok=True,
                                        result={"Changed": True})
        self.assertEqual({"Changed": True},
                         elevation.validate_response(ok, request_id))
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.validate_response(ok, "55555555-5555-4555-8555-555555555555")
        bad = dict(ok, Extra=True)
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.validate_response(bad, request_id)
        for code, error_type in (
            ("access_denied", elevation.ElevationDenied),
            ("policy_denied", elevation.ElevationPolicyDenied),
            ("unconfirmed", elevation.ElevationUnconfirmed),
            ("execution_timeout", elevation.ElevationExecutionTimeout),
            ("crashed", elevation.ElevationCrashed),
        ):
            response = elevation.response_message(
                request_id, ok=False, code=code, message="x",
                unconfirmed=code in ("unconfirmed", "execution_timeout", "crashed"),
            )
            with self.assertRaises(error_type):
                elevation.validate_response(response, request_id)

    def test_request_message_has_one_time_id_and_bound_header(self):
        message = elevation.request_message(
            es.PLAN_A, 1, 1000, "setactive",
            {"PlanId": es.PLAN_A, "ExpectedActive": es.PLAN_B},
        )
        self.assertEqual(es.PLAN_A, message["SessionId"])
        self.assertEqual(1, message["Seq"])
        self.assertNotEqual(message["RequestId"],
                            elevation.request_message(
                                es.PLAN_A, 1, 1000, "setactive", {}
                            )["RequestId"])
        with self.assertRaises(elevation.ElevationProtocolError):
            elevation.request_message("bad", 1, 1000, "setactive", {})


class LaunchTests(unittest.TestCase):
    def _fake_execute(self, error, hprocess=0):
        def call(pointer):
            ctypes.set_last_error(error)
            if error == 0:
                info = ctypes.cast(
                    pointer, ctypes.POINTER(elevation.SHELLEXECUTEINFOW)
                ).contents
                info.hProcess = hprocess
            return 0 if error else 1
        return call

    def test_cancel_1223_is_distinct_and_reports_draft_preserved(self):
        config = elevation.SessionConfig(operation="activate", plan_id=es.PLAN_A)
        with patch.object(elevation._shell32, "ShellExecuteExW",
                          side_effect=self._fake_execute(1223)):
            with self.assertRaises(elevation.ElevationCancelled) as caught:
                elevation.launch_helper(config, elevation.new_pipe_name(),
                                        es.PLAN_A, 1000)
        self.assertIn("草稿", str(caught.exception))

    def test_start_error_is_not_reported_as_cancelled(self):
        config = elevation.SessionConfig(operation="activate", plan_id=es.PLAN_A)
        with patch.object(elevation._shell32, "ShellExecuteExW",
                          side_effect=self._fake_execute(5)):
            with self.assertRaises(elevation.ElevationStartFailed):
                elevation.launch_helper(config, elevation.new_pipe_name(),
                                        es.PLAN_A, 1000)

    def test_source_and_frozen_parameters_are_distinct(self):
        config = elevation.SessionConfig(operation="activate", plan_id=es.PLAN_A)
        captured = []

        def call(pointer):
            info = ctypes.cast(
                pointer, ctypes.POINTER(elevation.SHELLEXECUTEINFOW)
            ).contents
            captured.append((info.lpFile, info.lpParameters, info.lpDirectory))
            info.hProcess = 1234
            return 1

        with patch.object(elevation._shell32, "ShellExecuteExW", side_effect=call), \
                patch.object(elevation._kernel32, "GetProcessId", return_value=99):
            elevation.launch_helper(config, elevation.new_pipe_name(),
                                    es.PLAN_A, 1000)
        parameters = captured[-1][1]
        self.assertIn("-m desktop.helper", parameters)
        self.assertIn("--elevation-helper", parameters)
        self.assertTrue(captured[-1][2].endswith("src"))

        captured.clear()
        with patch.object(elevation._shell32, "ShellExecuteExW", side_effect=call), \
                patch.object(elevation._kernel32, "GetProcessId", return_value=99), \
                patch.object(elevation.sys, "frozen", True, create=True):
            elevation.launch_helper(config, elevation.new_pipe_name(),
                                    es.PLAN_A, 1000)
        parameters = captured[-1][1]
        self.assertNotIn("-m desktop.helper", parameters)
        self.assertIn("--elevation-helper", parameters)


class FailureClassificationTests(unittest.TestCase):
    def test_access_denied_and_policy_1260_are_distinct(self):
        self.assertEqual((True, False), system_module.classify_failure(
            5, "Access is denied"
        ))
        self.assertEqual((True, False), system_module.classify_failure(
            1314, "A required privilege is not held by the client."
        ))
        self.assertEqual((False, True), system_module.classify_failure(
            1260, "This operation has been disabled by policy."
        ))
        self.assertEqual((False, True), system_module.classify_failure(
            1, "组策略禁止此操作。"
        ))


class NativeReadOnlyTests(unittest.TestCase):
    def test_identity_and_elevation_are_readable(self):
        identity = elevation.current_identity()
        self.assertRegex(identity["sid"], r"^S-1-\d")
        self.assertGreaterEqual(identity["session"], 0)
        self.assertGreater(identity["created"], 0)
        self.assertIsInstance(elevation.is_process_elevated(), bool)

    def test_required_shell_and_pipe_symbols_exist(self):
        self.assertTrue(hasattr(elevation._shell32, "ShellExecuteExW"))
        self.assertTrue(hasattr(elevation._advapi32,
                                "ConvertStringSecurityDescriptorToSecurityDescriptorW"))
        self.assertTrue(hasattr(elevation._kernel32,
                                "GetNamedPipeClientProcessId"))
        self.assertTrue(hasattr(elevation._kernel32,
                                "GetNamedPipeServerProcessId"))


if __name__ == "__main__":
    unittest.main()
