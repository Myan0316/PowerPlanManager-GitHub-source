"""Volatile, system-visible physical memory facts via GlobalMemoryStatusEx."""

import ctypes as C
import os
import time


class MemoryStatus(C.Structure):
    _fields_ = [("length", C.c_uint32), ("load", C.c_uint32),
                ("total", C.c_uint64), ("available", C.c_uint64),
                ("total_page", C.c_uint64), ("available_page", C.c_uint64),
                ("total_virtual", C.c_uint64), ("available_virtual", C.c_uint64),
                ("extended_virtual", C.c_uint64)]


def read_memory(*, read=None, clock=lambda:time.time_ns()//1_000_000):
    status = MemoryStatus(length=C.sizeof(MemoryStatus), load=0xFFFFFFFF, available=0xFFFFFFFFFFFFFFFF)
    reason = None
    try:
        if read is None:
            if os.name != "nt":
                raise OSError
            read = C.WinDLL("kernel32.dll", winmode=0x800).GlobalMemoryStatusEx
            read.argtypes = [C.POINTER(MemoryStatus)]
            read.restype = C.c_int32
        if not read(C.byref(status)):
            reason = "memory_provider_failed"
        elif not (status.length == C.sizeof(MemoryStatus) and
                  0 < status.total <= 2**53-1 and 0 <= status.available <= status.total and 0 <= status.load <= 100):
            reason = "memory_reading_unverified"
    except (AttributeError, OSError):
        reason = "memory_provider_failed"
    return {"status":"available" if reason is None else "unavailable","reason":reason,
            "observed_at_ms":clock() if reason is None else None,
            "source":"windows.global_memory_status_ex",
            "utilization":status.load if reason is None else None,
            "total":status.total if reason is None else None,
            "available":status.available if reason is None else None}
