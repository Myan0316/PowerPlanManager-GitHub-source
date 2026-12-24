"""Common read-only fingerprint of a pinned ordinary local executable.

Not a content signature, executable publisher, or proof of loaded image bytes.
The owning caller must independently hold/verify the file and its ancestry.
"""
import ctypes as C
from hashlib import sha256
import json


class _Basic(C.Structure):
    _fields_ = [("created", C.c_int64), ("accessed", C.c_int64),
                ("written", C.c_int64), ("changed", C.c_int64), ("attributes", C.c_uint32)]


def fingerprint(kernel, selected):
    proof = selected.proof
    stamp = _Basic()
    if (kernel.GetFileInformationByHandleEx(selected.handles[-1], 0, C.byref(stamp), C.sizeof(stamp)) != 1
            or min(stamp.created, stamp.written, stamp.changed) <= 0):
        raise ValueError("Executable file identity is unavailable.")
    value = (proof.dos, proof.volume_path,
             tuple((volume, file_id.hex()) for volume, file_id in proof.identities),
             (stamp.created, stamp.written, stamp.changed))
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
