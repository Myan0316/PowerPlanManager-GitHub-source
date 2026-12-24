"""Only synthetic trace decisions are proven; no hardware or provider is used."""

import copy
import json
import subprocess
import sys
import unittest

import support
from core.monitoring.package_capture_acceptance import MAX_BYTES, assess_trace


def fixture():
    first = {"source": "lab-private-provider", "sensor": "lab-private-package",
             "session": "private-session-A", "target": "cpu.package", "unit": "°C",
             "value": 53.125, "session_started_at_ms": 990, "observed_at_ms": 1_000}
    advances = {**first, "observed_at_ms": 1_020}
    restarted = {**first, "session": "private-session-B", "session_started_at_ms": 1_141,
                 "observed_at_ms": 1_160, "value": 57.125}
    events = [(1_001, first, "initial"),
              (1_021, advances, "same_value_advance"),
              (1_121, copy.copy(advances), "responsive_but_frozen"),
              (1_130, None, "permission_denied"),
              (1_140, None, "provider_exit"),
              (1_161, restarted, "new_session"),
              (1_170, copy.copy(advances), "retired_session_replay"),
              (1_190, {**restarted, "observed_at_ms": 1_180}, "new_session_advances")]
    return {"schema_version": 1, "source": first["source"], "sensor": first["sensor"],
            "freshness_ms": 100, "events": [
                {"receipt_time_ms": ms, "measurement": row, "phase": name} for ms, row, name in events]}


def encode(trace):
    return json.dumps(trace).encode()


class PackageCaptureAcceptanceTests(unittest.TestCase):
    def test_good_trace_only_reports_unverified_contract_not_temperature_or_ids(self):
        result = assess_trace(encode(fixture()))
        self.assertEqual(result, {"status": "trace_contract_passed_provenance_unverified",
                                  "provenance": "unverified", "live_support": False,
                                  "reason": None, "phase": None})
        for private in ("53.125", "57.125", "lab-private", "private-session"):
            self.assertNotIn(private, json.dumps(result))

    def test_same_value_requires_forward_marker_not_just_a_higher_receipt(self):
        for changes in ({"observed_at_ms": 1_000}, {"value": 60}, {"session": "private-session-B",
                                                                "session_started_at_ms": 1_010}):
            with self.subTest(changes=changes):
                trace = fixture()
                trace["events"][1]["measurement"].update(changes)
                result = assess_trace(encode(trace))
                self.assertEqual((result["status"], result["reason"], result["phase"]),
                                 ("trace_rejected", "not_same_value_with_advanced_marker", "same_value_advance"))

    def test_stale_requires_expiry_and_the_exact_last_available_measurement(self):
        previous = fixture()["events"][1]["measurement"]
        for changes, reason in (({"receipt_time_ms": 1_120}, "unexpected_channel_verdict"),
                                ({"receipt_time_ms": 1_122, "measurement": {**previous, "observed_at_ms": 1_021}},
                                 "not_the_frozen_measurement")):
            with self.subTest(changes=changes):
                trace = fixture()
                trace["events"][2].update(changes)
                result = assess_trace(encode(trace))
                self.assertEqual((result["status"], result["reason"], result["phase"]),
                                 ("trace_rejected", reason, "responsive_but_frozen"))

    def test_old_identity_alone_is_not_proof_of_original_replay(self):
        trace = fixture()
        trace["events"][6]["measurement"].update(observed_at_ms=1_167, session_started_at_ms=1_166)
        result = assess_trace(encode(trace))
        self.assertEqual((result["status"], result["reason"], result["phase"]),
                         ("trace_rejected", "not_the_original_retired_measurement", "retired_session_replay"))
        trace = fixture()
        trace["events"][6]["measurement"] = trace["events"][5]["measurement"]
        result = assess_trace(encode(trace))
        self.assertEqual((result["status"], result["reason"], result["phase"]),
                         ("trace_rejected", "unexpected_channel_verdict", "retired_session_replay"))
        trace = fixture()
        trace["events"][7]["measurement"] = trace["events"][5]["measurement"]
        result = assess_trace(encode(trace))
        self.assertEqual((result["status"], result["reason"], result["phase"]),
                         ("trace_rejected", "unexpected_channel_verdict", "new_session_advances"))

    def test_permission_and_exit_require_empty_events_restart_must_be_new(self):
        for index in (3, 4):
            trace = fixture()
            trace["events"][index]["measurement"] = trace["events"][1]["measurement"]
            self.assertEqual(assess_trace(encode(trace))["reason"], "unexpected_measurement")
        trace = fixture()
        trace["events"][5]["measurement"].update(session="private-session-A", session_started_at_ms=990)
        self.assertEqual(assess_trace(encode(trace))["reason"], "session_did_not_change")

    def test_restart_must_start_strictly_after_the_exit_receipt(self):
        for started in (1_139, 1_140):
            with self.subTest(started=started):
                trace = fixture()
                for index in (5, 7):
                    trace["events"][index]["measurement"]["session_started_at_ms"] = started
                result = assess_trace(encode(trace))
                self.assertEqual((result["status"], result["reason"], result["phase"]),
                                 ("trace_rejected", "session_did_not_start_after_exit", "new_session"))

    def test_invalid_sensors_shapes_and_bounds_fail_closed(self):
        duplicate = encode(fixture()).replace(b'"schema_version": 1', b'"schema_version": 1, "schema_version": 1')
        traces = [b"", b" " * (MAX_BYTES + 1), duplicate, b'{"events":[NaN]}',
                  b'\xff', b'[' * 4_000 + b']' * 4_000, encode({**fixture(), "schema_version": True})]
        for changes in ({"target": "system.thermal_zone"}, {"target": "cpu.ccd1"}, {"unit": "°F"},
                        {"sensor": "unapproved"}, {"host_name": "leak"}, {"observed_at_ms": True}):
            trace = fixture()
            trace["events"][0]["measurement"].update(changes)
            traces.append(encode(trace))
        trace = fixture()
        trace["events"][1]["receipt_time_ms"] = trace["events"][0]["receipt_time_ms"]
        traces.append(encode(trace))
        for payload in traces:
            with self.subTest(payload=payload[:60]):
                result = assess_trace(payload)
                self.assertEqual((result["status"], result["live_support"]), ("trace_rejected", False))
                self.assertNotIn("leak", json.dumps(result))

    def test_real_cli_reads_stdin_only_bounded_and_does_not_echo_arguments(self):
        def run(data, *args):
            result = subprocess.run([sys.executable, "-B", "-m", "core.monitoring.package_capture_acceptance", *args],
                                    cwd=support.SRC, input=data, capture_output=True, timeout=10)
            self.assertEqual(result.stderr, b"")
            self.assertNotIn(b"private", result.stdout)
            return result.returncode, json.loads(result.stdout)

        self.assertEqual(run(encode(fixture())), (0, assess_trace(encode(fixture()))))
        self.assertEqual(run(b"x" * (MAX_BYTES + 1))[1]["reason"], "trace_empty_or_over_limit")
        code, result = run(b"", "https://private.example/path")
        self.assertEqual((code, result["reason"]), (2, "use_stdin_without_arguments"))

    def test_real_subprocess_closed_or_missing_stdin_fails_without_traceback(self):
        for setup in ("sys.stdin.close()", "sys.stdin = None"):
            for args, reason in (([], "trace_input_unavailable"),
                                 (["private-argument"], "use_stdin_without_arguments")):
                with self.subTest(setup=setup, args=args):
                    command = ("import sys; " + setup
                               + "; from core.monitoring.package_capture_acceptance import main; raise SystemExit(main())")
                    result = subprocess.run([sys.executable, "-B", "-c", command, *args], cwd=support.SRC,
                                            input=b"", capture_output=True, timeout=10)
                    self.assertEqual((result.returncode, result.stderr), (2, b""))
                    self.assertEqual(json.loads(result.stdout), {"status": "trace_rejected",
                                     "provenance": "unverified", "live_support": False,
                                     "reason": reason, "phase": None})


if __name__ == "__main__":
    unittest.main()
