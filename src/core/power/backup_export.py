"""Restricted backup export: administrator-owned scratch directory, bounded pipe data.
The caller never supplies a filesystem path to the elevated process.
"""
import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
import tempfile
import uuid
import zlib
from core.platform import elevation
from core.common import paths
from core.platform import system

MAX_COMPRESSED = 40 * 1024


@contextmanager
def private_directory():
    kernel=elevation._load_system_dll('kernel32.dll')
    advapi=elevation._load_system_dll('advapi32.dll')
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,ctypes.POINTER(wintypes.LPVOID),ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype=wintypes.BOOL
    kernel.CreateDirectoryW.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(elevation.SECURITY_ATTRIBUTES)]
    kernel.CreateDirectoryW.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[wintypes.LPVOID]
    descriptor=wintypes.LPVOID()
    # No medium-integrity process may replace the scratch file or its directory.
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW('D:P(A;;FA;;;SY)(A;;FA;;;BA)S:(ML;;NW;;;HI)',1,ctypes.byref(descriptor),None):
        raise ctypes.WinError(ctypes.get_last_error())
    directory=Path(tempfile.gettempdir())/('PowerPlanManager-export-'+uuid.uuid4().hex)
    try:
        attributes=elevation.SECURITY_ATTRIBUTES(ctypes.sizeof(elevation.SECURITY_ATTRIBUTES),descriptor,False)
        if not kernel.CreateDirectoryW(str(directory),ctypes.byref(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    try:
        yield directory
    finally:
        (directory/'plan.pow').unlink(missing_ok=True)
        directory.rmdir()


def export_data(plan_id):
    if not elevation.is_process_elevated():
        raise elevation.PrimitiveDenied('备份导出需要 Windows 授权。',code='access_denied')
    with private_directory() as directory:
        path=directory/'plan.pow'
        system.powercfg('/export',str(path),plan_id)
        paths.assert_plan_file(path)
        data=zlib.compress(path.read_bytes())
        if len(data)>MAX_COMPRESSED:
            raise elevation.PrimitiveDenied('备份数据超过授权通道大小限制，已停止操作；请手动导出备份。',code='command_failed')
        return {'Data':base64.b64encode(data).decode('ascii')}


def decode_data(result):
    value=result.get('Data')
    if not isinstance(value,str) or len(value)>4*((MAX_COMPRESSED+2)//3):
        raise ValueError('授权备份数据无效。')
    compressed=base64.b64decode(value,validate=True)
    stream=zlib.decompressobj()
    data=stream.decompress(compressed,paths.MAX_PLAN_FILE+1)
    if not stream.eof or stream.unused_data or stream.unconsumed_tail or not paths.MIN_PLAN_FILE<=len(data)<=paths.MAX_PLAN_FILE:
        raise ValueError('授权备份数据大小或格式无效。')
    return data
