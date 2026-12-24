"""Injected ABI tests; no actual Windows session or display is accessed."""

import ctypes
import unittest
from unittest.mock import Mock, patch

import support
from desktop.rules import rule_profile_win_interactive as interactive


Status = interactive.InteractiveReadStatus
State = interactive.ConnectionState
DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
HANDLE = ctypes.c_void_p


class FakeWindows:
    def __init__(self, test):
        self.test, self.trace = test, []
        self.samples, self.index = [{}, {}], -1
        self.allocations = []
        self.kernel = Mock(spec_set=["GetCurrentProcessId", "GetCurrentThreadId", "ProcessIdToSessionId"])
        self.user = Mock(spec_set=["GetProcessWindowStation", "GetThreadDesktop", "GetUserObjectInformationW"])
        self.wts = Mock(spec_set=["WTSQuerySessionInformationW", "WTSFreeMemory"])
        self.kernel.GetCurrentProcessId.side_effect = self.pid
        self.kernel.GetCurrentThreadId.side_effect = lambda: self.sample.get("tid", 60)
        self.kernel.ProcessIdToSessionId.side_effect = self.session
        self.user.GetProcessWindowStation.side_effect = lambda: self.sample.get("station", 11)
        self.user.GetThreadDesktop.side_effect = self.desktop
        self.user.GetUserObjectInformationW.side_effect = self.object_information
        self.wts.WTSQuerySessionInformationW.side_effect = self.query
        self.wts.WTSFreeMemory.side_effect = lambda allocation: self.trace.append(("free", allocation.value))

    @property
    def sample(self):
        return self.samples[self.index]

    def read(self):
        return interactive.read_interactive_session(apis=interactive._Apis(self.kernel, self.user, self.wts))

    def pid(self):
        self.index += 1
        return self.sample.get("pid", 50)

    def session(self, pid, out):
        self.test.assertEqual(pid, self.sample.get("pid", 50))
        value = self.sample.get("session", 4)
        if value is not None:
            ctypes.cast(out, ctypes.POINTER(DWORD)).contents.value = int(value)
        return self.sample.get("session_ok", 1)

    def desktop(self, tid):
        self.test.assertEqual(tid, self.sample.get("tid", 60))
        return self.sample.get("desktop", 22)

    def query(self, server, session, kind, out, size):
        self.test.assertEqual((server, session, kind), (None, self.sample.get("session", 4), 8))
        raw = BOOL(self.sample.get("state", 0))
        self.allocations.append(raw)
        pointer = ctypes.addressof(raw) + self.sample.get("allocation_offset", 0)
        if self.sample.get("null_allocation"):
            pointer = None
        ctypes.cast(out, ctypes.POINTER(HANDLE)).contents.value = pointer
        ctypes.cast(size, ctypes.POINTER(DWORD)).contents.value = self.sample.get("wts_size", 4)
        self.trace.append(("query", pointer))
        return self.sample.get("wts_ok", 1)

    def object_information(self, handle, index, out, capacity, size):
        self.trace.append(("object_info", handle, index, capacity))
        if index == 1:
            self.test.assertEqual((handle, capacity), (self.sample.get("station", 11), 12))
            flags = ctypes.cast(out, ctypes.POINTER(interactive._UserObjectFlags)).contents
            flags.reserved = self.sample.get("reserved", 0)
            flags.flags = self.sample.get("station_flags", 1)
            ctypes.cast(size, ctypes.POINTER(DWORD)).contents.value = self.sample.get("flags_size", 12)
            return self.sample.get("flags_ok", 1)
        self.test.assertEqual((handle, index, capacity), (self.sample.get("desktop", 22), 6, 4))
        ctypes.cast(out, ctypes.POINTER(BOOL)).contents.value = self.sample.get("receiving_input", 1)
        ctypes.cast(size, ctypes.POINTER(DWORD)).contents.value = self.sample.get("io_size", 4)
        return self.sample.get("io_ok", 1)

    def freed(self):
        return [item[1] for item in self.trace if item[0] == "free"]


class InteractiveEvidenceTests(unittest.TestCase):
    def check(self, first, *, after=None, status=Status.OBSERVED):
        fake = FakeWindows(self)
        fake.samples = [first, first if after is None else after]
        result = fake.read()
        self.assertIs(result.status, status)
        if status is not Status.OBSERVED:
            self.assertIsNone(result._observation)
        return fake, result._observation

    def test_native_loader_signatures_and_borrowed_user_objects(self):
        fake = FakeWindows(self)
        with patch.object(ctypes, "WinDLL", side_effect=[fake.kernel, fake.user, fake.wts], create=True) as load:
            result = interactive.read_interactive_session()
        self.assertIs(result.status, Status.OBSERVED)
        self.assertEqual([call.args for call in load.call_args_list],
                         [("kernel32.dll",), ("user32.dll",), ("wtsapi32.dll",)])
        self.assertTrue(all(call.kwargs == {"winmode": 0x800} for call in load.call_args_list))
        query = fake.wts.WTSQuerySessionInformationW
        self.assertEqual(ctypes.sizeof(query.restype), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[1]), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[2]), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[3]._type_), ctypes.sizeof(HANDLE))
        self.assertEqual(ctypes.sizeof(query.argtypes[4]._type_), 4)
        self.assertIsNone(fake.wts.WTSFreeMemory.restype)
        self.assertEqual(ctypes.sizeof(interactive._UserObjectFlags), 12)
        self.assertEqual([call[0] for call in fake.user.mock_calls], [
            "GetProcessWindowStation", "GetThreadDesktop", "GetUserObjectInformationW", "GetUserObjectInformationW",
        ] * 2)
        self.assertEqual([call[0] for call in fake.wts.mock_calls],
                         ["WTSQuerySessionInformationW", "WTSFreeMemory"] * 2)
        self.assertEqual(fake.freed(), [ctypes.addressof(a) for a in fake.allocations])

    def test_active_session_visible_station_and_receiving_input_are_distinct_observations(self):
        _, observed = self.check({"session": 271, "station_flags": 0x4001, "receiving_input": -1})
        self.assertIs(observed.connection_state, State.ACTIVE)
        self.assertTrue(observed.active_session)
        self.assertTrue(observed.visible_station)
        self.assertTrue(observed.input_desktop)
        self.assertNotIn("271", repr(observed))
        for attribute in ("physical_console", "remote", "recent_activity", "foreground_window", "authorized"):
            self.assertFalse(hasattr(observed, attribute))
        # Active can be a remote or local connection. Neither infers the
        # current input desktop or even visible station display surfaces.
        _, observed = self.check({"receiving_input": 0})
        self.assertTrue(observed.active_session)
        self.assertTrue(observed.visible_station)
        self.assertFalse(observed.input_desktop)
        _, observed = self.check({"station_flags": 0, "receiving_input": 0})
        self.assertFalse(observed.visible_station)
        self.assertFalse(observed.input_desktop)

    def test_known_nonactive_connection_states_are_false_not_unavailable(self):
        for state in State:
            if state is State.ACTIVE:
                continue
            with self.subTest(state=state):
                _, observed = self.check({"state": state, "receiving_input": 0})
                self.assertIs(observed.connection_state, state)
                self.assertFalse(observed.active_session)
                self.assertFalse(observed.input_desktop)

    def test_isolated_zero_or_unavailable_session_never_queries_wts_or_user_objects(self):
        for sample, status in (({"session": 0}, Status.UNSUPPORTED_SESSION),
                               ({"session": None}, Status.INVALID_NATIVE_EVIDENCE),
                               ({"pid": 0}, Status.INVALID_NATIVE_EVIDENCE),
                               ({"tid": 0}, Status.INVALID_NATIVE_EVIDENCE),
                               ({"session_ok": 0}, Status.UNAVAILABLE)):
            with self.subTest(sample=sample):
                fake, _ = self.check(sample, status=status)
                self.assertEqual(fake.wts.mock_calls, [])
                self.assertEqual(fake.user.mock_calls, [])

    def test_missing_borrowed_handles_or_unsupported_queries_are_not_false(self):
        for sample in ({"station": 0}, {"desktop": None}, {"desktop": HANDLE(-1).value},
                       {"wts_ok": 0, "null_allocation": True}, {"flags_ok": 0}, {"io_ok": 0}):
            with self.subTest(sample=sample):
                fake, _ = self.check(sample, status=Status.UNAVAILABLE)
                if "flags_ok" in sample or "io_ok" in sample:
                    self.assertEqual(fake.freed(), [ctypes.addressof(fake.allocations[0])])
                else:
                    self.assertEqual(fake.freed(), [])
        with patch.object(interactive, "_windows_apis", side_effect=OSError("unsupported")):
            self.assertIs(interactive.read_interactive_session().status, Status.UNAVAILABLE)

    def test_wts_missing_malformed_or_oversized_buffers_never_become_states(self):
        for sample in ({"wts_size": 0}, {"wts_size": 3}, {"wts_size": 8}, {"state": -1}, {"state": 10},
                       {"allocation_offset": 1}):
            with self.subTest(sample=sample):
                fake, _ = self.check(sample, status=Status.INVALID_NATIVE_EVIDENCE)
                self.assertEqual(fake.freed(), [ctypes.addressof(fake.allocations[0]) +
                                                sample.get("allocation_offset", 0)])
                fake.user.GetUserObjectInformationW.assert_not_called()
        for sample in ({"null_allocation": True}, {"wts_ok": 0}):
            fake, _ = self.check(sample, status=Status.INVALID_NATIVE_EVIDENCE)
            self.assertEqual(fake.freed(), [])

    def test_wrong_object_result_length_or_reserved_flag_is_not_positive(self):
        for sample in ({"flags_size": 11}, {"flags_size": 13}, {"reserved": 1},
                       {"io_size": 0}, {"io_size": 5}):
            fake, _ = self.check(sample, status=Status.INVALID_NATIVE_EVIDENCE)
            self.assertEqual(fake.freed(), [ctypes.addressof(fake.allocations[0])])

    def test_second_sample_drift_invalidates_instead_of_reusing_first(self):
        for changed in ({"station": 13}, {"desktop": 24}, {"session": 9}, {"tid": 61},
                        {"state": State.DISCONNECTED}, {"station_flags": 0}, {"receiving_input": 0}):
            with self.subTest(changed=changed):
                fake, _ = self.check({}, after=changed, status=Status.UNSTABLE)
                self.assertEqual(fake.freed(), [ctypes.addressof(a) for a in fake.allocations])
        fake, _ = self.check({}, after={"wts_ok": 0, "null_allocation": True}, status=Status.UNAVAILABLE)
        self.assertEqual(fake.freed(), [ctypes.addressof(fake.allocations[0])])
