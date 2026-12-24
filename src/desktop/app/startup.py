"""Read-only runtime diagnostics, download-mark cleanup and a visible startup error.

The portable ZIP contains .NET Framework assemblies (pythonnet's
``Python.Runtime.dll`` and the WebView2 interop assemblies). Windows adds a
Zone.Identifier ("Mark of the Web") stream to files extracted from a ZIP that was
downloaded from the internet, and the .NET Framework refuses to load such an
assembly by default. pythonnet then reports only
``Failed to resolve Python.Runtime.Loader.Initialize``. Removing the stream from
this program's own files before the CLR starts is the targeted fix; the packaged
``*.exe.config`` enables loadFromRemoteSources as a fallback for locked-down
folders where the stream cannot be removed.
"""
import ctypes
from ctypes import wintypes
import errno
import json
import os
from pathlib import Path
import platform
import stat
import sys

from core.common.version import VERSION

RUNTIME_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'
ZONE_IDENTIFIER = 'Zone.Identifier'
ALLOWED_ASSEMBLIES = (
    Path('_internal/pythonnet/runtime/Python.Runtime.dll'),
    Path('_internal/webview/lib/Microsoft.Web.WebView2.Core.dll'),
    Path('_internal/webview/lib/Microsoft.Web.WebView2.WinForms.dll'),
)
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_READ_ATTRIBUTES = 0x00000080
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
GENERIC_DELETE = 0x00010000
FILE_DISPOSITION_INFO_EX = 21
FILE_DISPOSITION_DELETE = 0x00000001
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25
_INTEGRITY = {
    0x0000: 'Untrusted',
    0x1000: 'Low',
    0x2000: 'Medium',
    0x3000: 'High',
    0x4000: 'System',
    0x5000: 'Protected',
}

class _FILETIME(ctypes.Structure):
    _fields_ = [('dwLowDateTime', wintypes.DWORD),
                ('dwHighDateTime', wintypes.DWORD)]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('dwFileAttributes', wintypes.DWORD),
        ('ftCreationTime', _FILETIME),
        ('ftLastAccessTime', _FILETIME),
        ('ftLastWriteTime', _FILETIME),
        ('dwVolumeSerialNumber', wintypes.DWORD),
        ('nFileSizeHigh', wintypes.DWORD),
        ('nFileSizeLow', wintypes.DWORD),
        ('nNumberOfLinks', wintypes.DWORD),
        ('nFileIndexHigh', wintypes.DWORD),
        ('nFileIndexLow', wintypes.DWORD),
    ]


class _FILE_DISPOSITION_INFO_EX(ctypes.Structure):
    _fields_ = [('Flags', wintypes.DWORD)]


_kernel32 = None


def _kernel():
    global _kernel32
    if _kernel32 is None:
        _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
        _kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        _kernel32.CreateFileW.restype = wintypes.HANDLE
        _kernel32.GetFileInformationByHandle.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)
        ]
        _kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
        _kernel32.GetFinalPathNameByHandleW.argtypes = [
            wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD
        ]
        _kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        _kernel32.GetLongPathNameW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD
        ]
        _kernel32.GetLongPathNameW.restype = wintypes.DWORD
        _kernel32.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD
        ]
        _kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    return _kernel32


def package_root():
    """Return the folder containing the executable, without resolving links.

    Resolving here would erase the information needed to reject a reparse-point
    package root, so the lexical absolute path is retained deliberately.
    """
    if getattr(sys, 'frozen', False):
        return Path(os.path.abspath(sys.executable)).parent
    return Path(os.path.abspath(__file__)).parents[3]


def _package_roots():
    # Do not trust an arbitrary _MEIPASS/bundle path. The current onedir build
    # only permits cleanup relative to the executable's own lexical root.
    return [package_root()]


def _is_reparse_info(info):
    return bool(
        stat.S_ISLNK(info.st_mode)
        or (getattr(info, 'st_file_attributes', 0) & FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _assert_safe_directory(base):
    info = os.lstat(base)
    if _is_reparse_info(info):
        raise OSError(errno.ELOOP, 'reparse point rejected', str(base))
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(errno.ENOTDIR, 'not a directory', str(base))


def _link_count(path):
    """Return the number of hard links for *path* without following links."""
    if os.name != 'nt':
        return os.lstat(path).st_nlink
    kernel = _kernel()
    handle = kernel.CreateFileW(
        str(path), FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        raise OSError(error, ctypes.FormatError(error), str(path))
    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
            error = ctypes.get_last_error()
            raise OSError(error, ctypes.FormatError(error), str(path))
        return int(info.nNumberOfLinks)
    finally:
        kernel.CloseHandle(handle)


def _assert_safe_chain(base, path):
    """Reject escapes, reparse points, and multiply-linked final files."""
    base = os.path.abspath(str(base))
    path = os.path.abspath(str(path))
    base_cmp = os.path.normcase(base)
    path_cmp = os.path.normcase(path)
    if path_cmp != base_cmp and not path_cmp.startswith(base_cmp + os.sep):
        raise OSError(errno.EACCES, 'path escapes package root', path)
    relative = os.path.relpath(path, base)
    parts = [] if relative == '.' else relative.split(os.sep)
    current = base
    for index in range(len(parts) + 1):
        info = os.lstat(current)
        if _is_reparse_info(info):
            raise OSError(errno.ELOOP, 'reparse point rejected', current)
        if index == len(parts):
            if not stat.S_ISREG(info.st_mode):
                raise OSError(errno.EINVAL, 'not a regular file', current)
            if _link_count(current) != 1:
                raise OSError(errno.EMLINK, 'multiple hard links rejected', current)
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise OSError(errno.ENOTDIR, 'not a directory', current)
            current = os.path.join(current, parts[index])
    return Path(path)


def _safe_assembly(base, relative):
    path = os.path.join(str(base), *Path(relative).parts)
    return _assert_safe_chain(base, path)


def _handle_info(handle, path):
    info = _BY_HANDLE_FILE_INFORMATION()
    if not _kernel().GetFileInformationByHandle(handle, ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise OSError(error, ctypes.FormatError(error), str(path))
    return info


def _open_base_handle(path):
    handle = _kernel().CreateFileW(
        str(path), FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError(error, ctypes.FormatError(error), str(path))
        raise OSError(error, ctypes.FormatError(error), str(path))
    return handle


def _open_stream_handle(path):
    return _kernel().CreateFileW(
        f'{path}:{ZONE_IDENTIFIER}', GENERIC_DELETE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING, 0, None,
    )


def _final_path(handle, path):
    buffer = ctypes.create_unicode_buffer(32768)
    length = _kernel().GetFinalPathNameByHandleW(
        handle, buffer, len(buffer), 0
    )
    if not length or length >= len(buffer):
        error = ctypes.get_last_error()
        raise OSError(
            error,
            'final path unavailable; automatic deletion skipped; '
            'manually unblock the file with Explorer/ZIP properties',
            str(path),
        )
    value = buffer.value
    if value.startswith('\\\\?\\UNC\\'):
        value = '\\\\' + value[8:]
    elif value.startswith('\\\\?\\'):
        value = value[4:]
    return os.path.abspath(value)


def _long_path(value):
    """Expand 8.3 short names on Windows without resolving reparse points."""
    if os.name != 'nt':
        return value
    buffer = ctypes.create_unicode_buffer(32768)
    prefixed = value if value.startswith('\\\\?\\') else (
        '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value
    )
    length = _kernel().GetLongPathNameW(prefixed, buffer, len(buffer))
    if not length or length >= len(buffer):
        return value
    expanded = buffer.value
    if expanded.startswith('\\\\?\\UNC\\'):
        return '\\\\' + expanded[8:]
    if expanded.startswith('\\\\?\\'):
        return expanded[4:]
    return expanded


def _normalize_path(path):
    """Normalize a Windows path for exact path equality, not prefix admission."""
    value = os.fspath(path)
    if value.startswith('\\\\?\\UNC\\'):
        value = '\\\\' + value[8:]
    elif value.startswith('\\\\?\\'):
        value = value[4:]
    return os.path.normcase(_long_path(os.path.abspath(value)))


def _assert_final_path(expected, final):
    expected_norm = _normalize_path(expected)
    final_norm = _normalize_path(final)
    if final_norm != expected_norm:
        raise OSError(
            errno.EACCES,
            'final path does not match whitelist candidate; automatic deletion '
            'skipped; manually unblock the file',
            final,
        )


def _delete_zone_by_handle(base, path):
    """Delete the ADS through a verified stream handle.

    The base handle is kept open while the stream is opened and its file
    identity is compared. Deletion uses the stream handle, so replacing the
    pathname after verification cannot redirect the deletion. If identity
    cannot be confirmed, automatic deletion is skipped with a manual remedy.
    """
    kernel = _kernel()
    base_handle = _open_base_handle(path)
    stream_handle = None
    try:
        base_info = _handle_info(base_handle, path)
        if int(base_info.nNumberOfLinks) != 1:
            raise OSError(
                errno.EMLINK,
                'multiple hard links rejected; automatic deletion skipped; '
                'manually unblock the file',
                str(path),
            )
        _assert_final_path(path, _final_path(base_handle, path))
        stream_handle = _open_stream_handle(path)
        if not stream_handle or stream_handle == INVALID_HANDLE_VALUE:
            error = ctypes.get_last_error()
            if error in (2, 3):
                return False
            raise OSError(
                error,
                'stream open failed; automatic deletion skipped; '
                'manually unblock the file with Explorer/ZIP properties',
                str(path),
            )
        stream_info = _handle_info(stream_handle, path)
        base_id = (base_info.dwVolumeSerialNumber, base_info.nFileIndexHigh,
                   base_info.nFileIndexLow)
        stream_id = (stream_info.dwVolumeSerialNumber, stream_info.nFileIndexHigh,
                     stream_info.nFileIndexLow)
        if stream_id != base_id:
            raise OSError(
                errno.EIO,
                'stream identity changed after verification; automatic deletion '
                'skipped; manually unblock the file',
                str(path),
            )
        disposition = _FILE_DISPOSITION_INFO_EX(FILE_DISPOSITION_DELETE)
        if not kernel.SetFileInformationByHandle(
                stream_handle, FILE_DISPOSITION_INFO_EX,
                ctypes.byref(disposition), ctypes.sizeof(disposition)):
            error = ctypes.get_last_error()
            raise OSError(
                error,
                'handle-bound ADS deletion failed; automatic deletion skipped; '
                'manually unblock the file',
                str(path),
            )
        return True
    finally:
        if stream_handle and stream_handle != INVALID_HANDLE_VALUE:
            kernel.CloseHandle(stream_handle)
        kernel.CloseHandle(base_handle)


def unblock_package(root=None, *, force=False):
    """Remove Mark-of-the-Web only from the packaged .NET assemblies.

    Only an explicit allowlist is touched. The package root and every path
    component are checked lexically and with ``lstat`` before deletion; reparse
    points and multiply-linked final files are rejected. Running from source
    does nothing unless ``force`` is supplied.
    """
    result = {'attempted': False, 'root': None, 'checked': 0, 'removed': 0,
              'failed': []}
    if os.name != 'nt':
        return result
    if not force and not getattr(sys, 'frozen', False):
        return result
    base = Path(os.path.abspath(str(root))) if root else _package_roots()[0]
    result['attempted'] = True
    result['root'] = str(base)
    try:
        _assert_safe_directory(base)
    except OSError as error:
        result['failed'].append({'path': str(base), 'error': str(error)})
        return result
    for relative in ALLOWED_ASSEMBLIES:
        candidate = os.path.join(str(base), *Path(relative).parts)
        try:
            path = _safe_assembly(base, relative)
            result['checked'] += 1
            if _delete_zone_by_handle(base, path):
                result['removed'] += 1
        except FileNotFoundError:
            # Optional/not-yet-extracted assembly; absence is not a cleanup
            # failure. An existing but unsafe path is reported below.
            continue
        except OSError as error:
            result['failed'].append({'path': str(candidate), 'error': str(error)})
    return result


def unblock_error_text(result):
    """Return a visible, per-path explanation of cleanup failures."""
    lines = ['下载标记清理未完成（仅必要程序集白名单）：']
    for item in result.get('failed', []):
        lines.append(f"- {item.get('path')}: {item.get('error')}")
    lines.append('请对上述文件手动解除下载标记（右键属性/解除锁定，或重新完整解压后解除锁定）；程序不会按路径猜测删除。')
    return '\n'.join(lines)


def process_integrity_level():
    """Return the current token integrity label, or ``Unknown``."""
    if os.name != 'nt':
        return 'Unknown'
    try:
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        advapi.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
        ]
        advapi.OpenProcessToken.restype = wintypes.BOOL
        advapi.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi.GetTokenInformation.restype = wintypes.BOOL
        advapi.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi.GetSidSubAuthority.argtypes = [
            ctypes.c_void_p, wintypes.DWORD
        ]
        advapi.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(
                _kernel().GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            return 'Unknown'
        try:
            size = wintypes.DWORD(0)
            advapi.GetTokenInformation(
                token, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
            if not size.value:
                return 'Unknown'
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi.GetTokenInformation(
                    token, TOKEN_INTEGRITY_LEVEL, buffer, size.value,
                    ctypes.byref(size)):
                return 'Unknown'
            label = ctypes.cast(
                buffer, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)
            ).contents
            count = advapi.GetSidSubAuthorityCount(
                label.Label.Sid).contents.value
            rid = advapi.GetSidSubAuthority(
                label.Label.Sid, count - 1).contents.value
            return _INTEGRITY.get(rid, f'0x{rid:04x}')
        finally:
            _kernel().CloseHandle(token)
    except (OSError, AttributeError, ValueError):
        return 'Unknown'


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [('Sid', ctypes.c_void_p), ('Attributes', wintypes.DWORD)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [('Label', _SID_AND_ATTRIBUTES)]


def webview2_version():
    import webview
    architecture = 'win-arm64' if platform.machine().lower() == 'arm64' else ('win-x64' if ctypes.sizeof(ctypes.c_void_p)==8 else 'win-x86')
    loader_path = Path(webview.__file__).parent / 'lib' / 'runtimes' / architecture / 'native' / 'WebView2Loader.dll'
    loader = ctypes.WinDLL(str(loader_path))
    method = loader.GetAvailableCoreWebView2BrowserVersionString
    method.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
    method.restype = ctypes.c_long
    pointer = ctypes.c_void_p()
    result = method(None, ctypes.byref(pointer))
    if result < 0 or not pointer.value:
        raise RuntimeError('未检测到 Microsoft Edge WebView2 Runtime。请安装 Evergreen Runtime 后重新启动：\n'+RUNTIME_URL)
    try: return ctypes.wstring_at(pointer.value)
    finally:
        free = ctypes.OleDLL('ole32').CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(pointer)

def diagnose(unblock_result=None):
    from core.power import power_plans
    from core.platform import elevation
    page = Path(__file__).resolve().parents[2] / 'web' / 'index.html'
    result = dict(version=VERSION, frozen=bool(getattr(sys,'frozen',False)), python=sys.version.split()[0],
                  executable=sys.executable, windows=platform.platform(), elevated=elevation.is_process_elevated(),
                  integrity=process_integrity_level(), package_root=str(package_root()),
                  resources={Path(name).name: (page.parent / name).is_file() for name in (
                      'index.html', 'shell/app.js', 'power/editor.js', 'shell/management.js',
                      'shell/features.js', 'shell/workspace.js', 'shell/styles.css', 'shell/workspace.css')})
    if unblock_result is not None:
        result['unblock'] = unblock_result
    try:
        result['webview2']=webview2_version()
        plans=power_plans.list_plans()
        result['plan_count']=len(plans)
        result['active_count']=sum(bool(p['active']) for p in plans)
        result['passed']=(all(result['resources'].values())
                          and result['active_count']==1
                          and not (unblock_result and unblock_result.get('failed')))
    except Exception as error:
        result.update(passed=False,error=str(error))
    return result

def save_report(path, result):
    Path(path).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')

def startup_error_message(error, integrity=None):
    detail = str(error)
    if 'WebView2' in detail:
        instruction = ('Microsoft Edge WebView2 Runtime 不可用或加载失败。请安装/修复 Evergreen Runtime，'
                       '完整解压后重试：\nhttps://developer.microsoft.com/microsoft-edge/webview2/')
    elif any(word in detail for word in ('Python.Runtime', '0x80131515', 'FileLoadException', '.NET', 'netfx', 'clr')):
        instruction = (
            'Python/.NET 桥接组件未能加载。最常见原因是 ZIP 从浏览器下载后被 Windows 标记，'
            '解压后 DLL 仍带有“来自 Internet”的阻止标记。\n'
            '1. 右键下载的 ZIP → 属性 → 勾选“解除锁定” → 确定，再完整解压。\n'
            '2. 将 ZIP 完整解压到仓库之外的新建普通本地文件夹（如桌面或文档），保留 _internal；'
            '不要只复制 EXE，也不要解压到源码仓库或带锁标的目录。\n'
            '3. 确认 Windows 已安装 .NET Framework 4.8；首次启动仅处理必要程序集的下载标记，若仍失败，请提供下面的错误详情。'
        )
    else:
        instruction = '程序未能启动。请根据下面的具体错误检查运行环境，并保留完整便携包文件。'
    if integrity == 'Low':
        instruction += ('\n当前进程处于 Windows 低完整性级别。请从普通 Windows 终端运行，'
                        '并将整个便携包解压到桌面或文档中的新建普通目录；不要只复制 EXE。')
    return instruction + '\n\n错误详情：\n' + detail


def show_startup_error(error):
    message = startup_error_message(error, process_integrity_level())
    try:
        from core.common.paths import data_directory
        folder=data_directory(); folder.mkdir(parents=True,exist_ok=True)
        (folder/'startup-error.txt').write_text(message,encoding='utf-8')
    except OSError: pass
    ctypes.windll.user32.MessageBoxW(None,message,'电源计划管理器 · 启动失败',0x10)
