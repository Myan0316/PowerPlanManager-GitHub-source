import ctypes
from ctypes import wintypes
from uuid import UUID


class Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(UUID(value).bytes_le)


def reader(name):
    function = getattr(ctypes.windll.powrprof, name)
    function.argtypes = [
        wintypes.HKEY, ctypes.POINTER(Guid), ctypes.POINTER(Guid),
        ctypes.POINTER(Guid), ctypes.POINTER(wintypes.DWORD),
    ]
    function.restype = wintypes.DWORD
    return function


READ_AC = reader("PowerReadACValueIndex")
READ_DC = reader("PowerReadDCValueIndex")
SETTINGS = {
    "display": (Guid.parse("7516b95f-f776-4464-8c53-06167f40cc99"),
                Guid.parse("3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e")),
    "sleep": (Guid.parse("238c9fa8-0aad-41ed-83f4-97be242c8f20"),
              Guid.parse("29f6c1db-86da-48c5-9fdb-f2b67b1f44da")),
}


def read_timeouts(plan_id):
    plan = Guid.parse(plan_id)
    result = {}
    for name, (group, setting) in SETTINGS.items():
        result[name] = {}
        for source, read in (("ac", READ_AC), ("dc", READ_DC)):
            seconds = wintypes.DWORD()
            error = read(None, plan, group, setting, ctypes.byref(seconds))
            result[name][source] = None if error else seconds.value
    return result
