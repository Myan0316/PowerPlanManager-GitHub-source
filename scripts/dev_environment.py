"""Read-only Windows development preflight. Never changes security labels."""
import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from desktop.app.startup import process_integrity_level


def default_dev_root():
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        raise ValueError('缺少 LOCALAPPDATA，无法确定仓库外开发目录。')
    return Path(local) / 'PowerPlanManager-dev'


def path_integrity(path):
    """Read the nearest existing ancestor's label; no label implies Medium.

    LABEL_SECURITY_INFORMATION does not request the privileged audit SACL.
    Object labels are distinct from the token of the process reading them.
    """
    path = Path(path).resolve()
    while not path.exists() and path.parent != path:
        path = path.parent
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetAce.restype = wintypes.BOOL
    advapi.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    code = advapi.GetNamedSecurityInfoW(str(path), 1, 0x10, None, None,
                                      None, ctypes.byref(acl), ctypes.byref(descriptor))
    if code:
        raise OSError(code, '无法读取目录/文件完整性标签', str(path))
    try:
        if not acl.value:
            return 'Medium'
        # ACL header: BYTE revision, BYTE reserved, WORD size, WORD AceCount.
        count = ctypes.c_ushort.from_address(acl.value + 4).value
        for index in range(count):
            ace = ctypes.c_void_p()
            if not advapi.GetAce(acl, index, ctypes.byref(ace)):
                raise ctypes.WinError(ctypes.get_last_error())
            if ctypes.c_ubyte.from_address(ace.value).value != 0x11:
                continue  # SYSTEM_MANDATORY_LABEL_ACE
            if ctypes.c_ubyte.from_address(ace.value + 1).value & 0x08:
                continue  # INHERIT_ONLY_ACE does not label this object
            sid = ace.value + 8
            last = advapi.GetSidSubAuthorityCount(sid).contents.value - 1
            rid = advapi.GetSidSubAuthority(sid, last).contents.value
            return {0: 'Untrusted', 0x1000: 'Low', 0x2000: 'Medium',
                    0x3000: 'High', 0x4000: 'System'}.get(rid, 'Unknown')
        return 'Medium'
    finally:
        kernel.LocalFree(descriptor)


def validate_output_path(path):
    raw = Path(path).absolute()
    for part in (raw, *raw.parents):
        if part.exists() and getattr(part.stat(follow_symlinks=False),
                                    'st_file_attributes', 0) & 0x400:
            raise ValueError(f'构建路径不能经过联接或符号链接：{part}')
    target = raw.resolve()
    forbidden_trees = [ROOT, Path(sys.prefix), Path(sys.base_prefix)]
    for variable in ('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramData'):
        if os.environ.get(variable):
            forbidden_trees.append(Path(os.environ[variable]).resolve())
    for forbidden in forbidden_trees:
        if target.is_relative_to(forbidden) or forbidden.is_relative_to(target):
            raise ValueError(f'构建路径与源码、解释器或系统目录重叠：{target}')
    for base in (Path.home(), Path(os.environ.get('LOCALAPPDATA', Path.home()))):
        if target == base.resolve():
            raise ValueError(f'请使用专用构建子目录：{target}')
    return target


def check_environment(source=ROOT, outputs=(), allow_low_source=False):
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 11) or struct.calcsize('P') != 8:
        raise ValueError('请使用 Windows x64 Python 3.11。')
    process = process_integrity_level()
    print(f'Python: {sys.executable}\n进程完整性：{process}', flush=True)
    if process not in ('Medium', 'High', 'System'):
        raise ValueError('进程处于 Low/未知完整性环境，请从普通 Windows 终端运行。')
    for path in sorted({Path(sys.executable), Path(sys.prefix), Path(sys.base_prefix)}):
        label = path_integrity(path)
        print(f'解释器完整性：{label} — {path}', flush=True)
        if label not in ('Medium', 'High', 'System'):
            raise ValueError('解释器处于 Low/未知目录，请在仓库外创建虚拟环境。')
    label = path_integrity(source)
    print(f'源码目录完整性：{label} — {source}', flush=True)
    if label == 'Low' and allow_low_source:
        print('已显式允许读取 Low 源码；这不代表允许 Low 进程或构建产物。', flush=True)
    elif label not in ('Medium', 'High', 'System'):
        raise ValueError('源码目录处于 Low/未知环境；外部解释器与输出验证后可使用 -AllowLowSource。')
    for output in outputs:
        target = validate_output_path(output)
        label = path_integrity(target)
        print(f'输出目录完整性：{label} — {target}', flush=True)
        if label not in ('Medium', 'High', 'System'):
            raise ValueError(f'构建目录处于 Low/未知环境：{target}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path.cwd())
    parser.add_argument('--dist', type=Path)
    parser.add_argument('--work', type=Path)
    parser.add_argument('--allow-low-source', action='store_true')
    args = parser.parse_args()
    try:
        base = default_dev_root() / 'build'
        check_environment(args.source, (args.dist or base / 'dist',
                                        args.work or base / 'work'), args.allow_low_source)
    except (OSError, ValueError) as error:
        print(f'环境检查失败：{error}', file=sys.stderr)
        return 1
    print('环境检查通过。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
