"""Exercise the native event-log call boundary and projected sleep records."""

import ast
import ctypes
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from core.monitoring import sleep_wake_timeline as timeline

WHEN = "2026-12-23T10:00:00.1234567Z"
WHEN_MS = int(datetime(2026, 12, 23, 10, tzinfo=timezone.utc).timestamp() * 1000) + 123
NOW = WHEN_MS + 65_000
KERNEL = "Microsoft-Windows-Kernel-Power"
WAKE = "Microsoft-Windows-Power-Troubleshooter"
KERNEL_GUID = "{331C3B3A-2005-44C2-AC5E-77220C37D6B4}"
WAKE_GUID = "{CDC05E28-C449-49C6-B9D2-88CF761644DF}"


def event(identifier=42, *, provider=KERNEL, version=3, timestamp=WHEN, channel="System", payload="", guid="actual"):
    if guid == "actual":
        guid = {KERNEL: KERNEL_GUID, WAKE: WAKE_GUID}.get(provider)
    identity = f' Guid="{guid}"' if guid is not None else ""
    return f'''<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
    <System><Provider Name="{provider}"{identity}/><EventID>{identifier}</EventID><Version>{version}</Version>
    <TimeCreated SystemTime="{timestamp}"/><Channel>{channel}</Channel>
    <Computer>PRIVATE-COMPUTER</Computer><Security UserID="PRIVATE-SID"/></System>
    <EventData>{payload}</EventData>
    </Event>'''


def timer(observed=6, **changes):
    return event(1, provider=WAKE,
        payload=f'''<Data Name="WakeSourceType">{observed}</Data>
        <Data Name="WakeTimerOwner">C:\\Users\\PRIVATE-USER\\producer.exe</Data>
        <Data Name="WakeTimerContext">PRIVATE-TASK</Data>
        <Data Name="WakeSourceText">PRIVATE-DEVICE</Data>''', **changes)


class SleepWakeProjectionTests(unittest.TestCase):
    def project(self, *events, clock=lambda: NOW):
        return timeline.get_sleep_wake_timeline(read=lambda: list(events), clock=clock, supported=True)

    def test_bounded_log_event_categories_and_no_raw_fields(self):
        result = self.project(
            timer(), event(506, timestamp="2026-12-23T09:00:00Z"),
            event(507, timestamp="2026-12-23T09:05:00Z"), event(),
            event(107, timestamp="2026-12-23T10:00:30Z"),
        )
        self.assertEqual(result["status"], "available")
        self.assertEqual([row["kind"] for row in result["records"]],
                         ["resume_sleep", "observe_wake", "enter_sleep",
                          "leave_modern_standby", "enter_modern_standby"])
        self.assertEqual(result["records"][1],
                         {"kind": "observe_wake", "logged_at_ms": WHEN_MS, "wake_source": "reported_timer"})
        self.assertIsNone(result["records"][0]["wake_source"])
        self.assertFalse(result["limited"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("WakeTimer", json.dumps(result))
        self.assertNotIn("cause", json.dumps(result))

    def test_unknown_source_does_not_borrow_or_infer_from_text(self):
        duplicate = event(1, provider=WAKE, payload='<Data Name="WakeSourceType">6</Data>'
                                                   '<Data Name="WakeSourceType">0</Data>')
        no_type = event(1, provider=WAKE, version=1, payload='<Data Name="WakeSourceText">Timer</Data>')
        result = self.project(timer(), timer(0), timer(6, version=99), duplicate, no_type)
        self.assertEqual([row["wake_source"] for row in result["records"]],
                         ["reported_timer", "unknown", "unknown", "unknown", "unknown"])

    def test_same_named_publisher_with_incorrect_or_missing_identity_cannot_supply_evidence(self):
        for unverified in (timer(guid=KERNEL_GUID), timer(guid=None),
                           event(guid=WAKE_GUID), event(guid=None)):
            with self.subTest(unverified=unverified):
                result = self.project(unverified, event())
                self.assertEqual((result["status"], result["reason"]), ("partial", "unverified_records"))
                self.assertEqual(result["records"],
                    [{"kind": "enter_sleep", "logged_at_ms": WHEN_MS, "wake_source": None}])
                self.assertEqual(self.project(unverified)["status"], "unavailable")
        self.assertEqual(self.project(timer(guid=WAKE_GUID.lower()))["records"][0]["wake_source"],
                         "reported_timer")

    def test_empty_is_not_unsupported_and_outside_window_is_excluded(self):
        self.assertEqual(self.project()["status"], "empty")
        self.assertEqual(self.project(event(timestamp="2026-11-01T00:00:00Z"))["status"], "empty")
        read = Mock()
        result = timeline.get_sleep_wake_timeline(read=read, supported=False)
        self.assertEqual((result["status"], result["reason"]), ("unavailable", "unsupported_platform"))
        read.assert_not_called()

    def test_invalid_times_future_and_malformed_events_are_not_empty(self):
        for bad in (event(timestamp="2026-02-30T00:00:00Z"), event(timestamp="2026-12-24T00:00:00Z"),
                    event(timestamp="2026-12-23T10:00:00-01:00"), event(99),
                    event(42, channel="Application"), event(provider="Unrelated"),
                    '<!DOCTYPE x [<!ENTITY x "PRIVATE">]><x>&x;</x>', "<nonsense", None):
            with self.subTest(bad=bad):
                unavailable = self.project(bad)
                self.assertEqual((unavailable["status"], unavailable["reason"], unavailable["records"]),
                                 ("unavailable", "unverified_records", []))
                partial = self.project(bad, event())
                self.assertEqual((partial["status"], len(partial["records"])), ("partial", 1))

    def test_ambiguous_clock_never_exposes_log_times(self):
        for times, expected_reads in (([False], 0), ([None], 0), ([0], 0),
                                      ([NOW, None], 1), ([NOW, NOW - 1], 1), ([NOW, 10**18], 1)):
            read = Mock(return_value=[event()])
            result = timeline.get_sleep_wake_timeline(read=read, clock=Mock(side_effect=times), supported=True)
            self.assertEqual((result["reason"], result["records"]), ("invalid_observation_time", []))
            self.assertEqual(read.call_count, expected_reads)

    def test_wall_clock_jump_cannot_make_an_old_query_look_like_an_empty_new_window(self):
        period = 8 * 86_400_000
        for wall, steady in (([NOW, NOW + period], [0, 40_000_000]),
                             ([NOW, NOW - period], [0, 40_000_000]),
                             ([NOW, NOW + 100], [40_000_000, 0]),
                             ([NOW, NOW + 100], [0, None])):
            for native in ([], [event()]):
                with self.subTest(wall=wall, steady=steady, rows=len(native)):
                    result = timeline.get_sleep_wake_timeline(read=lambda: native, supported=True,
                        clock=Mock(side_effect=wall), elapsed=Mock(side_effect=steady))
                    self.assertEqual(result, timeline.unavailable("invalid_observation_time"))
        stable = timeline.get_sleep_wake_timeline(read=lambda: [event()], supported=True,
            clock=Mock(side_effect=[NOW, NOW + 100]), elapsed=Mock(side_effect=[0, 96_000_000]))
        self.assertEqual(stable["status"], "available")

    def test_limit_and_failure_reason_contract(self):
        self.assertTrue(self.project(*[event()] * 13)["limited"])
        self.assertEqual(len(self.project(*[event()] * 13)["records"]), 12)
        self.assertEqual(self.project(*[event()] * 14)["reason"], "read_failed")
        for error, reason in ((PermissionError("PRIVATE"), "permission_denied"),
                              (timeline._EventLogError(15007), "log_unavailable"),
                              (timeline._EventLogError(50), "log_unavailable"),
                              (timeline._EventLogError(1460), "timeout"),
                              (OSError("PRIVATE"), "read_failed")):
            with self.subTest(reason=reason):
                result = timeline.get_sleep_wake_timeline(
                    read=Mock(side_effect=error), clock=lambda: NOW, supported=True)
                self.assertEqual((result["reason"], result["records"]), (reason, []))
                self.assertNotIn("PRIVATE", json.dumps(result))


class NativeBoundaryTests(unittest.TestCase):
    def native(self, count, *, failed_at=None, oversize=False, failed_closes=()):
        fixture = event()
        error = 0
        iterations = 0

        def next_event(query, cap, handle, timeout, flags, returned):
            nonlocal iterations, error
            self.assertEqual((query, cap, flags), (5, 1, 0))
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 2000)
            iterations += 1
            if iterations == failed_at:
                error = 1460
                return False
            if iterations > count:
                error = 259
                return False
            handle._obj.value = 100 + iterations
            returned._obj.value = 1
            return True

        def render(context, handle, flags, size, buf, needed, fields):
            nonlocal error
            self.assertEqual((context, flags), (None, 1))
            self.assertEqual(handle.value, 100 + iterations)
            width = ctypes.sizeof(ctypes.c_wchar)
            needed._obj.value = 2 * timeline._MAX_XML_BYTES if oversize else (len(fixture) + 1) * width
            if not size:
                error = 122
                return False
            buf.value = fixture
            return True

        native = SimpleNamespace(EvtQuery=Mock(return_value=5), EvtNext=Mock(side_effect=next_event),
            EvtRender=Mock(side_effect=render),
            EvtClose=Mock(side_effect=lambda handle: int(
                (handle.value if hasattr(handle, "value") else handle) not in failed_closes)))
        with patch.object(ctypes, "WinDLL", return_value=native, create=True) as dll, \
                patch.object(ctypes, "get_last_error", side_effect=lambda: error, create=True):
            result = timeline.get_sleep_wake_timeline(clock=lambda: NOW, supported=True)
        dll.assert_called_once_with("wevtapi.dll", use_last_error=True, winmode=0x800)
        native.EvtQuery.assert_called_once_with(None, "System", timeline._QUERY, 0x201)
        closed = [arg[0].value if hasattr(arg[0], "value") else arg[0] for arg, _ in native.EvtClose.call_args_list]
        return result, native, closed

    def test_native_read_stops_at_limit_and_closes_every_owned_handle(self):
        result, native, closed = self.native(50)
        self.assertTrue(result["limited"])
        self.assertEqual(len(result["records"]), 12)
        self.assertEqual(native.EvtNext.call_count, 13)
        self.assertEqual(native.EvtRender.call_count, 24)
        self.assertEqual(closed, list(range(101, 114)) + [5])

    def test_native_empty_timeout_and_oversize_close_every_owned_handle(self):
        result, native, closed = self.native(0)
        self.assertEqual((result["status"], closed), ("empty", [5]))
        native.EvtRender.assert_not_called()
        result, _, closed = self.native(2, failed_at=2)
        self.assertEqual((result["reason"], result["records"], closed), ("timeout", [], [101, 5]))
        result, native, closed = self.native(1, oversize=True)
        self.assertEqual((result["reason"], closed), ("unverified_records", [101, 5]))
        self.assertEqual(native.EvtRender.call_count, 1)

    def test_native_cleanup_failure_never_publishes_or_retries_any_handle(self):
        for count, failed_next, failed_closes, expected in (
                (1, None, (101,), [101, 5]), (2, None, (101, 5), [101, 5]),
                (1, None, (5,), [101, 5]), (0, None, (5,), [5]),
                (2, 2, (5,), [101, 5])):
            with self.subTest(count=count, failed_next=failed_next, closers=failed_closes):
                result, _, closed = self.native(count, failed_at=failed_next, failed_closes=failed_closes)
                self.assertEqual(closed, expected)
                self.assertEqual(result, timeline.unavailable("cleanup_unconfirmed"))

    @unittest.skipUnless(sys.platform == "win32", "requires Windows System event log")
    def test_real_windows_query_is_accepted_without_system_writes(self):
        # No event fixture, installation, sleep action, or write. A host with
        # an ACL denial legitimately returns an unavailable snapshot.
        result = timeline.get_sleep_wake_timeline()
        self.assertEqual(result["source"], "windows.event_log.system")
        if result["status"] == "unavailable":
            self.assertIn(result["reason"], {"permission_denied", "log_unavailable", "timeout", "unverified_records"})
        else:
            self.assertIn(result["status"], {"empty", "available", "partial"})
        self.assertLessEqual(len(result["records"]), 12)


def _bridge():
    if sys.platform == "win32":
        from desktop.app.api import PlanApi
        return PlanApi.get_sleep_wake_timeline_locally
    # Exercise the exact bridge method without importing unrelated Windows-only modules.
    source = Path(__file__).resolve().parents[3] / "src/desktop/app/api.py"
    cls = next(node for node in ast.parse(source.read_bytes()).body
               if isinstance(node, ast.ClassDef) and node.name == "PlanApi")
    method = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == "get_sleep_wake_timeline_locally")
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
    return namespace[method.name]


class DesktopRouteTests(unittest.TestCase):
    def test_local_bridge_rejects_hidden_non_pro_and_changed_desktop_epoch(self):
        read = _bridge()
        for workspace, epochs, reads in (("normal", [1], 0), ("pro", [None], 0), ("pro", [1, 2], 1),
                                          ("pro", [1, None], 1), ("pro", [1, 1], 1)):
            with self.subTest(workspace=workspace, epochs=epochs):
                desktop = SimpleNamespace(_workspace=workspace, _visible_desktop_epoch=Mock(side_effect=epochs))
                evidence = timeline._result("available", observed_at=NOW, records=[timeline._project_event(event())])
                with patch.object(timeline, "get_sleep_wake_timeline", return_value=evidence) as collect:
                    shown = read(desktop)
                if epochs == [1, 1]:
                    self.assertIs(shown, evidence)
                else:
                    self.assertEqual(shown, timeline.unavailable("view_unavailable"))
                self.assertEqual(collect.call_count, reads)

    def test_existing_external_authority_does_not_include_historical_events(self):
        from core.assistant.read_queries import QUERY_NAMES
        self.assertFalse(any("sleep" in query or "wake" in query for query in QUERY_NAMES))


if __name__ == "__main__":
    unittest.main()
