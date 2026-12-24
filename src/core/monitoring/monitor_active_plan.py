"""Optional local active-plan observation, only for explicit monitor comparisons."""

import ctypes as ct
from functools import lru_cache
import os
import uuid


class _Guid(ct.Structure):
    _fields_ = [("data1", ct.c_uint32), ("data2", ct.c_uint16),
                ("data3", ct.c_uint16), ("data4", ct.c_ubyte * 8)]


@lru_cache(maxsize=1)
def _functions():
    if os.name != "nt":
        raise OSError("Windows power schemes are unavailable")
    powrprof = ct.WinDLL("powrprof.dll", winmode=0x00000800)
    kernel = ct.WinDLL("kernel32.dll", winmode=0x00000800)
    get = powrprof.PowerGetActiveScheme
    get.argtypes = [ct.c_void_p, ct.POINTER(ct.POINTER(_Guid))]
    get.restype = ct.c_uint32
    free = kernel.LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    return get, free


def read():
    """Return the current plan GUID or None; no subprocess or state change.

    PowerGetActiveScheme's reserved root is NULL. The OS allocates a GUID,
    which must be released by LocalFree even if later validation fails.
    """
    try:
        get, free = _functions()
        pointer = ct.POINTER(_Guid)()
        value = None
        try:
            if get(None, ct.byref(pointer)) == 0 and pointer:
                identifier = uuid.UUID(bytes_le=bytes(pointer.contents))
                if identifier.int:
                    value = str(identifier)
        finally:
            if pointer and free(ct.cast(pointer, ct.c_void_p)):
                value = None  # cleanup did not confirm; never publish the read
        return value
    except (AttributeError, OSError, ValueError, TypeError):
        return None
