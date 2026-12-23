"""Single on-demand Windows power status read; no hardware monitoring session."""

import ctypes as ct
from typing import Literal, TypedDict


_NO_SYSTEM_BATTERY = 0x80
_KNOWN_BATTERY_FLAGS = _NO_SYSTEM_BATTERY | 0x0F


# Windows winbase.h SYSTEM_POWER_STATUS: four BYTE fields, two DWORDs.
class PowerStatus(ct.Structure):
    _fields_ = [("ac", ct.c_ubyte), ("flags", ct.c_ubyte), ("percent", ct.c_ubyte),
                ("saver", ct.c_ubyte), ("seconds", ct.c_uint32), ("full", ct.c_uint32)]


class PowerSnapshot(TypedDict):
    source: Literal["ac", "battery"] | None
    battery_present: bool | None


def read() -> PowerSnapshot:
    """Return the verified source and independently known battery presence."""
    status = PowerStatus(ac=255, flags=255)
    try:
        get_status = ct.WinDLL("kernel32.dll", winmode=0x800).GetSystemPowerStatus
        get_status.argtypes = [ct.POINTER(PowerStatus)]
        get_status.restype = ct.c_int32  # Win32 BOOL, not C++ bool.
        if not get_status(ct.byref(status)):
            return {"source": None, "battery_present": None}
    except (AttributeError, OSError):
        return {"source": None, "battery_present": None}

    return classify(status)


def classify(status: PowerStatus) -> PowerSnapshot:
    """Qualify a completed read without calling Windows again."""
    # 255 means unavailable and is not a combination of the documented bits.
    battery = (None if status.flags & ~_KNOWN_BATTERY_FLAGS
               else not bool(status.flags & _NO_SYSTEM_BATTERY))
    # AC offline alone does not establish that a battery is supplying power.
    source = "ac" if status.ac == 1 else "battery" if status.ac == 0 and battery is True else None
    return {"source": source, "battery_present": battery}
