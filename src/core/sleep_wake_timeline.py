"""Bounded, on-demand projection of the local Windows System event log."""

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import os
import re
import time
from xml.etree import ElementTree

_SOURCE = "windows.event_log.system"
_WINDOW_MS = 7 * 24 * 60 * 60 * 1000
_MAX_EVENTS = 12
_MAX_XML_BYTES = 64 * 1024
_MAX_CLOCK_DRIFT_MS = 1000
_KERNEL = "Microsoft-Windows-Kernel-Power"
_TROUBLESHOOTER = "Microsoft-Windows-Power-Troubleshooter"
_PROVIDER_GUIDS = {
    _KERNEL: "{331c3b3a-2005-44c2-ac5e-77220c37d6b4}",
    _TROUBLESHOOTER: "{cdc05e28-c449-49c6-b9d2-88cf761644df}",
}
_KINDS = {
    (_KERNEL, "42"): "enter_sleep",
    (_KERNEL, "107"): "resume_sleep",
    (_KERNEL, "506"): "enter_modern_standby",
    (_KERNEL, "507"): "leave_modern_standby",
    (_TROUBLESHOOTER, "1"): "observe_wake",
}
# Use a structured query across providers and fixed window; no caller-supplied
# channel, computer, XML, or command. The native result set can grow during reads.
_QUERY = (
    '<QueryList><Query Id="0" Path="System"><Select Path="System">'
    '*[System[TimeCreated[timediff(@SystemTime) &gt;= 0 and '
    f'timediff(@SystemTime) &lt;= {_WINDOW_MS}] and '
    f"((Provider[@Name='{_KERNEL}'] and (EventID=42 or EventID=107 or EventID=506 or EventID=507)) or "
    f"(Provider[@Name='{_TROUBLESHOOTER}'] and EventID=1))]]"
    '</Select></Query></QueryList>'
)
_NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
_UTC_FORMAT = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2}(?:\.[0-9]{1,7})?Z")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_TIMESTAMP = 253402300799999  # Last millisecond of year 9999, also representable in JS.
_ERROR_ACCESS_DENIED = 5
_ERROR_NOT_SUPPORTED = 50
_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_NO_MORE_ITEMS = 259
_ERROR_TIMEOUT = 1460
_ERROR_EVT_CHANNEL_NOT_FOUND = 15007


class _EventLogError(OSError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _CleanupUnconfirmed(RuntimeError):
    pass


def _result(status, reason=None, *, observed_at=None, records=(), limited=False):
    return {
        "schema_version": 1, "source": _SOURCE, "status": status, "reason": reason,
        "observed_at_ms": observed_at, "window_ms": _WINDOW_MS, "limited": limited,
        "records": list(records),
    }


def unavailable(reason):
    return _result("unavailable", reason)


def _wire_time(value):
    if not value or not _UTC_FORMAT.fullmatch(value):
        raise ValueError("Non-UTC Windows event timestamp")
    stamp = datetime.fromisoformat(value[:-1] + "+00:00") - _EPOCH
    millis = (stamp.days * 86400 + stamp.seconds) * 1000 + stamp.microseconds // 1000
    if not 0 <= millis <= _MAX_TIMESTAMP:
        raise ValueError("Invalid timestamp")
    return millis


def _project_event(xml):
    # Only bounded native XML. Reject DTDs and entity declarations before parsing.
    if type(xml) is not str or not xml or len(xml) > _MAX_XML_BYTES // 2 or "<!" in xml:
        raise ValueError("Non-event data")
    event = ElementTree.fromstring(xml)
    system = event.find("e:System", _NS)
    if event.tag != "{" + _NS["e"] + "}Event" or system is None or system.findtext("e:Channel", namespaces=_NS) != "System":
        raise ValueError("Not a System event")
    provider = system.find("e:Provider", _NS)
    created = system.find("e:TimeCreated", _NS)
    if provider is None or created is None:
        raise ValueError("Missing event identity")
    name = provider.get("Name")
    kind = _KINDS.get((name, system.findtext("e:EventID", namespaces=_NS)))
    if kind is None or provider.get("Guid", "").lower() != _PROVIDER_GUIDS[name]:
        raise ValueError("Not a verified allowlisted event")
    logged_at = _wire_time(created.get("SystemTime"))
    wake_source = None
    if kind == "observe_wake":
        reported = event.findall("e:EventData/e:Data[@Name='WakeSourceType']", _NS)
        # Match only the known structured timer value. No text heuristics,
        # attribution to individual tasks, or borrowing from adjacent events.
        is_timer = (system.findtext("e:Version", namespaces=_NS) == "3" and len(reported) == 1
                    and not len(reported[0]) and reported[0].text == "6")
        wake_source = "reported_timer" if is_timer else "unknown"
    return {"kind": kind, "logged_at_ms": logged_at, "wake_source": wake_source}


def _bind(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, arguments
    return fn


def _native_records():
    try:
        # Resolve only a Windows system DLL, not one from the app or working directory.
        dll = ctypes.WinDLL("wevtapi.dll", use_last_error=True, winmode=0x800)
    except AttributeError as error:
        raise _EventLogError(_ERROR_NOT_SUPPORTED) from error
    except OSError as error:
        code = getattr(error, "winerror", None)
        raise _EventLogError(_ERROR_NOT_SUPPORTED if code in (126, 127) else code) from error
    handle = wintypes.HANDLE
    dword = wintypes.DWORD
    pointer = ctypes.POINTER
    query = _bind(dll, "EvtQuery", handle, handle, wintypes.LPCWSTR, wintypes.LPCWSTR, dword)
    next_event = _bind(dll, "EvtNext", wintypes.BOOL, handle, dword, pointer(handle), dword, dword, pointer(dword))
    render = _bind(dll, "EvtRender", wintypes.BOOL, handle, handle, dword, dword,
                   ctypes.c_void_p, pointer(dword), pointer(dword))
    close = _bind(dll, "EvtClose", wintypes.BOOL, handle)

    def release(owned):
        # We still attempt query closure after a child-close failure. Never
        # call EvtClose again on the same ownership or publish its old rows.
        if not close(owned):
            raise _CleanupUnconfirmed

    # EvtQueryChannelPath | EvtQueryReverseDirection. Do not tolerate query errors.
    result = query(None, "System", _QUERY, 0x1 | 0x200)
    if not result:
        raise _EventLogError(ctypes.get_last_error())
    rows = []
    try:
        end = time.monotonic() + 2
        for _ in range(_MAX_EVENTS + 1):
            event = handle()
            returned = dword()
            remaining = int((end - time.monotonic()) * 1000)
            if remaining <= 0:
                raise _EventLogError(_ERROR_TIMEOUT)
            if not next_event(result, 1, ctypes.byref(event), remaining, 0, ctypes.byref(returned)):
                error = ctypes.get_last_error()
                if error == _ERROR_NO_MORE_ITEMS:
                    break
                raise _EventLogError(error)
            if not event.value or event.value == result:
                raise ValueError("Missing or aliased native event handle")
            try:
                if returned.value != 1:
                    raise ValueError("Unexpected native event count")
                if len(rows) == _MAX_EVENTS:
                    # Merely prove that the observed result has more records.
                    rows.append(None)
                    break
                needed, fields = dword(), dword()
                # EvtRenderEventXml. The bounded temporary XML can contain
                # machine names, SIDs or paths. Only the later allowlisted
                # projection leaves this read; raw XML isn't saved or exposed.
                if render(None, event, 1, 0, None, ctypes.byref(needed), ctypes.byref(fields)):
                    raise ValueError("Unexpected measurement result")
                error = ctypes.get_last_error()
                if error != _ERROR_INSUFFICIENT_BUFFER:
                    raise _EventLogError(error)
                size = needed.value
                width = ctypes.sizeof(ctypes.c_wchar)
                if not width <= size <= _MAX_XML_BYTES or size % width:
                    rows.append(None)
                    continue
                data = ctypes.create_unicode_buffer(size // width)
                if not render(None, event, 1, size, data, ctypes.byref(needed), ctypes.byref(fields)):
                    raise _EventLogError(ctypes.get_last_error())
                used = needed.value
                if not width <= used <= size or used % width or data[used // width - 1] != "\0":
                    rows.append(None)
                    continue
                rows.append(data[:used // width - 1])
            finally:
                release(event)
    finally:
        release(result)
    return rows


def _clock_ms():
    return time.time_ns() // 1_000_000


def get_sleep_wake_timeline(*, read=_native_records, clock=_clock_ms,
                            elapsed=time.monotonic_ns, supported=None):
    """Return only log timestamps, event categories and an explicitly reported timer hint."""
    if supported is False or (supported is None and os.name != "nt"):
        return unavailable("unsupported_platform")
    try:
        start = elapsed()
        before = clock()
        if (type(start) is not int or start < 0 or type(before) is not int
                or not _WINDOW_MS <= before <= _MAX_TIMESTAMP):
            return unavailable("invalid_observation_time")
        native = read()
        after = clock()
        end = elapsed()
        if (type(after) is not int or not before <= after <= _MAX_TIMESTAMP
                or type(end) is not int or end < start
                or abs(after - before - (end - start) // 1_000_000) > _MAX_CLOCK_DRIFT_MS):
            # EvtQuery's time window depends on wall time. Never report an
            # empty or populated window if the clock moved during the read.
            return unavailable("invalid_observation_time")
        if type(native) is not list or len(native) > _MAX_EVENTS + 1:
            return unavailable("read_failed")
    except (PermissionError, _EventLogError) as error:
        code = error.code if isinstance(error, _EventLogError) else _ERROR_ACCESS_DENIED
        return unavailable({
            _ERROR_ACCESS_DENIED: "permission_denied",
            _ERROR_NOT_SUPPORTED: "log_unavailable",
            _ERROR_EVT_CHANNEL_NOT_FOUND: "log_unavailable",
            _ERROR_TIMEOUT: "timeout",
        }.get(code, "read_failed"))
    except _CleanupUnconfirmed:
        return unavailable("cleanup_unconfirmed")
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return unavailable("read_failed")
    records = []
    incomplete = False
    for xml in native[:_MAX_EVENTS]:
        try:
            row = _project_event(xml)
            if row["logged_at_ms"] > after:
                raise ValueError("Future event timestamp")
            if row["logged_at_ms"] >= after - _WINDOW_MS:
                records.append(row)
        except (ElementTree.ParseError, ValueError):
            incomplete = True
    records.sort(key=lambda row: row["logged_at_ms"], reverse=True)
    limited = len(native) > _MAX_EVENTS
    if incomplete or (limited and not records):
        return _result("partial" if records else "unavailable", "unverified_records",
                       observed_at=after, records=records, limited=limited)
    return _result("available" if records else "empty", observed_at=after, records=records, limited=limited)
