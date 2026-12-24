"""ABI buffers and Win32 calls are injected; no real token access."""

import ctypes
import unittest
from unittest.mock import Mock, patch

import support
from desktop.rules import rule_profile_win_token as collector


USER = "S-1-5-21-1111111111-2222222222-3333333333-1001"
MEDIUM = "S-1-16-8192"
Status = collector.TokenReadStatus
DWORD = ctypes.c_uint32
HANDLE = ctypes.c_void_p
_PROCESS = HANDLE(-1).value
_THREAD = HANDLE(-2).value
_TOKEN = 313


def sid_bytes(text):
    _, revision, authority, *subauthorities = text.split("-")
    return (bytes([int(revision), len(subauthorities)]) + int(authority).to_bytes(6, "big")
            + b"".join(int(part).to_bytes(4, "little") for part in subauthorities))


class FakeWindows:
    def __init__(self, test):
        self.test = test
        self.trace = []
        self.error = 0
        self.thread_replies = [(False, 1008, None), (False, 1008, None)]
        self.process_reply = True, _TOKEN
        self.process_session = 4
        self.session_ok = True
        self.close_ok = True
        self.users = {1: sid_bytes(USER), 25: sid_bytes(MEDIUM)}
        self.numbers = {8: 1, 20: 0, 12: 4}
        self.query_sizes = {}
        self.query_errors = {}
        self.pointers = {}
        self.kernel = Mock(spec_set=["GetCurrentProcess", "GetCurrentThread", "GetCurrentProcessId",
                                     "ProcessIdToSessionId", "CloseHandle"])
        self.advapi = Mock(spec_set=["OpenThreadToken", "OpenProcessToken", "GetTokenInformation"])
        self.kernel.GetCurrentProcess.return_value = _PROCESS
        self.kernel.GetCurrentThread.return_value = _THREAD
        self.kernel.GetCurrentProcessId.return_value = 50
        self.kernel.ProcessIdToSessionId.side_effect = self.session
        self.kernel.CloseHandle.side_effect = self.close
        self.advapi.OpenThreadToken.side_effect = self.open_thread
        self.advapi.OpenProcessToken.side_effect = self.open_process
        self.advapi.GetTokenInformation.side_effect = self.query

    def read(self):
        return collector.read_process_token(apis=collector._Apis(self.kernel, self.advapi, self.last_error))

    def last_error(self):
        self.trace.append(("last_error", self.error))
        return self.error

    def open_thread(self, handle, access, as_self, out):
        self.test.assertEqual((handle, access, as_self), (_THREAD, 0x0008, 1))
        self.trace.append(("open_thread",))
        ok, self.error, value = self.thread_replies.pop(0)
        ctypes.cast(out, ctypes.POINTER(HANDLE)).contents.value = value
        return ok

    def open_process(self, handle, access, out):
        self.test.assertEqual((handle, access), (_PROCESS, 0x0008))
        self.trace.append(("open_process",))
        ok, value = self.process_reply
        ctypes.cast(out, ctypes.POINTER(HANDLE)).contents.value = value
        return ok

    def query(self, handle, category, buffer, limit, used):
        self.test.assertEqual(handle.value, _TOKEN)
        self.trace.append(("query", category))
        count = ctypes.cast(used, ctypes.POINTER(DWORD)).contents
        self.test.assertEqual(len(buffer), limit)
        self.test.assertEqual(limit, 256 if category in self.users else 4)
        if category in self.query_errors:
            self.error = self.query_errors[category]
            count.value = self.query_sizes.get(category, 0)
            return False
        if category in self.users:
            base = ctypes.addressof(buffer)
            shape = collector._SidAndAttributes.from_buffer(buffer)
            offset = ctypes.sizeof(shape)
            blob = self.users[category]
            ctypes.memmove(base + offset, blob, len(blob))
            shape.sid = self.pointers.get(category, lambda address: address + offset)(base)
            count.value = self.query_sizes.get(category, offset + len(blob))
        else:
            DWORD.from_buffer(buffer).value = self.numbers[category]
            count.value = self.query_sizes.get(category, 4)
        return True

    def session(self, pid, out):
        self.test.assertEqual(pid, 50)
        self.trace.append(("session",))
        if self.process_session is not None:
            ctypes.cast(out, ctypes.POINTER(DWORD)).contents.value = self.process_session
        return self.session_ok

    def close(self, handle):
        self.trace.append(("close", handle.value))
        return self.close_ok

    def closed(self):
        return [event[1] for event in self.trace if event[0] == "close"]


class ProfileWinTokenTests(unittest.TestCase):
    def fail_status(self, fake, expected):
        result = fake.read()
        self.assertIs(result.status, expected)
        self.assertIsNone(result._observation)
        return result

    def test_native_signatures_are_fixed_win32_width_and_loader_uses_system32(self):
        fake = FakeWindows(self)
        with (patch.object(ctypes, "WinDLL", side_effect=[fake.kernel, fake.advapi], create=True) as load,
              patch.object(ctypes, "get_last_error", side_effect=fake.last_error, create=True)):
            result = collector.read_process_token()
        self.assertIs(result.status, Status.OBSERVED_PROCESS_TOKEN)
        self.assertEqual([call.args for call in load.call_args_list], [("kernel32.dll",), ("advapi32.dll",)])
        self.assertTrue(all(call.kwargs == {"winmode": 0x800, "use_last_error": True} for call in load.call_args_list))
        query = fake.advapi.GetTokenInformation
        self.assertEqual(ctypes.sizeof(query.restype), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[1]), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[3]), 4)
        self.assertEqual(ctypes.sizeof(query.argtypes[4]._type_), 4)
        self.assertEqual(ctypes.sizeof(fake.kernel.GetCurrentProcess.restype), ctypes.sizeof(HANDLE))
        self.assertEqual(ctypes.sizeof(fake.advapi.OpenThreadToken.argtypes[2]), 4)

    def test_observation_is_redacted_partial_and_checks_thread_on_both_sides(self):
        fake = FakeWindows(self)
        private = fake.read()
        self.assertIs(private.status, Status.OBSERVED_PROCESS_TOKEN)
        result = private._observation
        self.assertEqual((result.sid, result.integrity_sid, result.process_session, result.token_session),
                         (USER, MEDIUM, 4, 4))
        self.assertTrue(result.primary)
        self.assertFalse(result.elevated)
        self.assertTrue(result.thread_tokens_absent_at_checks)
        for attribute in ("active_session", "visible_station", "input_desktop", "owned", "eligible"):
            self.assertFalse(hasattr(result, attribute))
        for text in (repr(private), repr(result)):
            self.assertNotIn(USER, text)
            self.assertNotIn(MEDIUM, text)
            self.assertNotIn("process_session", text)
        self.assertEqual(fake.trace, [
            ("open_thread",), ("last_error", 1008), ("open_process",),
            ("query", 1), ("query", 25), ("query", 8), ("query", 20), ("query", 12),
            ("session",), ("close", _TOKEN), ("open_thread",), ("last_error", 1008),
        ])

    def test_real_or_late_thread_token_is_unsupported_and_only_owned_handle_closes(self):
        for replies, closed in (([(True, 0, 77)], [77]),
                                ([(False, 1008, None), (True, 0, 78)], [_TOKEN, 78])):
            with self.subTest(replies=replies):
                fake = FakeWindows(self)
                fake.thread_replies = list(replies)
                self.fail_status(fake, Status.UNSUPPORTED_TOKEN)
                self.assertEqual(fake.closed(), closed)
                if len(replies) == 1:
                    fake.advapi.OpenProcessToken.assert_not_called()

    def test_denial_anonymous_or_ambiguous_thread_query_never_means_no_token(self):
        for reply, status in (((False, 5, None), Status.UNAVAILABLE),
                              ((False, 1347, None), Status.UNAVAILABLE),
                              ((False, 0, None), Status.UNAVAILABLE),
                              ((False, 1008, 77), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, 0, _THREAD), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, 0, _PROCESS), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, 0, None), Status.INVALID_NATIVE_EVIDENCE)):
            with self.subTest(reply=reply):
                fake = FakeWindows(self)
                fake.thread_replies = [reply]
                self.fail_status(fake, status)
                self.assertEqual(fake.closed(), [])
                fake.advapi.OpenProcessToken.assert_not_called()
                if not reply[0]:
                    self.assertEqual(fake.trace, [("open_thread",), ("last_error", reply[1])])

    def test_process_open_failure_or_pseudo_handle_never_closes_unowned_value(self):
        for reply, status in (((False, None), Status.UNAVAILABLE),
                              ((False, 78), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, None), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, _PROCESS), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, _THREAD), Status.INVALID_NATIVE_EVIDENCE),
                              ((True, HANDLE(-4).value), Status.INVALID_NATIVE_EVIDENCE)):
            with self.subTest(reply=reply):
                fake = FakeWindows(self)
                fake.process_reply = reply
                self.fail_status(fake, status)
                self.assertEqual(fake.closed(), [])
                fake.advapi.GetTokenInformation.assert_not_called()

    def test_fixed_bounds_and_query_errors_do_not_retry_or_leak_token(self):
        for category, answer, size, status in ((1, 122, 10000, Status.INVALID_NATIVE_EVIDENCE),
                                               (1, 5, 0, Status.UNAVAILABLE),
                                               (1, None, 257, Status.INVALID_NATIVE_EVIDENCE),
                                               (20, None, 2, Status.INVALID_NATIVE_EVIDENCE),
                                               (8, None, 0, Status.INVALID_NATIVE_EVIDENCE)):
            with self.subTest(category=category, answer=answer, size=size):
                fake = FakeWindows(self)
                fake.query_sizes[category] = size
                if answer is not None:
                    fake.query_errors[category] = answer
                self.fail_status(fake, status)
                self.assertEqual(fake.closed(), [_TOKEN])
                self.assertEqual(fake.trace.count(("query", category)), 1)
                if answer is not None:
                    position = fake.trace.index(("query", category))
                    self.assertEqual(fake.trace[position + 1], ("last_error", answer))

    def test_declines_malformed_or_out_of_bounds_sid_without_dereferencing(self):
        for category in (1, 25):
            for pointer in (lambda _: None, lambda base: base - 1, lambda base: base + 2,
                            lambda base: base + 255, lambda _: 1):
                fake = FakeWindows(self)
                fake.pointers[category] = pointer
                self.fail_status(fake, Status.INVALID_NATIVE_EVIDENCE)
                self.assertEqual(fake.closed(), [_TOKEN])
            for blob in (b"\x02\x01" + b"\0" * 10, b"\x01\x00" + b"\0" * 6,
                         b"\x01\x10" + b"\0" * 70, b"\x01\x02" + b"\0" * 10):
                fake = FakeWindows(self)
                fake.users[category] = blob
                self.fail_status(fake, Status.INVALID_NATIVE_EVIDENCE)
                self.assertEqual(fake.closed(), [_TOKEN])

    def test_other_security_states_and_failed_close_never_yield_evidence(self):
        for category, result in ((25, "S-1-16-12288"), (25, "S-1-16-8448"),
                                 (1, "S-1-5-18"), (20, 1), (8, 2), (12, 5), (12, 0)):
            with self.subTest(category=category, result=result):
                fake = FakeWindows(self)
                if category in fake.users:
                    fake.users[category] = sid_bytes(result)
                else:
                    fake.numbers[category] = result
                    if category == 12 and result == 0:
                        fake.process_session = 0
                self.fail_status(fake, Status.UNSUPPORTED_TOKEN)
                self.assertEqual(fake.closed(), [_TOKEN])
        for category, number in ((8, 3), (20, 2), (12, 0xFFFFFFFF)):
            fake = FakeWindows(self)
            fake.numbers[category] = number
            self.fail_status(fake, Status.INVALID_NATIVE_EVIDENCE)
            self.assertEqual(fake.closed(), [_TOKEN])
        fake = FakeWindows(self)
        fake.process_session = None
        self.fail_status(fake, Status.INVALID_NATIVE_EVIDENCE)
        self.assertEqual(fake.closed(), [_TOKEN])
        fake = FakeWindows(self)
        fake.session_ok = False
        self.fail_status(fake, Status.UNAVAILABLE)
        self.assertEqual(fake.closed(), [_TOKEN])
        fake = FakeWindows(self)
        fake.close_ok = False
        self.fail_status(fake, Status.UNAVAILABLE)
        self.assertEqual(fake.closed(), [_TOKEN])

    def test_loader_or_late_thread_check_failure_is_not_partial_success(self):
        fake = FakeWindows(self)
        fake.thread_replies = [(False, 1008, None), (False, 5, None)]
        self.fail_status(fake, Status.UNAVAILABLE)
        self.assertEqual(fake.closed(), [_TOKEN])
        with patch.object(collector, "_windows_apis", side_effect=OSError("unavailable")):
            result = collector.read_process_token()
        self.assertIs(result.status, Status.UNAVAILABLE)
        self.assertIsNone(result._observation)
