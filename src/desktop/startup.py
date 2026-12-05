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
import json
import os
from pathlib import Path
import platform
import sys

RUNTIME_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'
ZONE_IDENTIFIER = 'Zone.Identifier'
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

_kernel32 = None


def _kernel():
    global _kernel32
    if _kernel32 is None:
        _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        _kernel32.DeleteFileW.argtypes = [wintypes.LPCWSTR]
        _kernel32.DeleteFileW.restype = wintypes.BOOL
        _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
    return _kernel32


def package_root():
    """Return the folder that contains the executable and its bundled files."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _package_roots():
    roots = [package_root()]
    # A one-file build extracts its payload into sys._MEIPASS. The current
    # onedir build does not set it, but handling it keeps this safe if the
    # distribution format changes.
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle:
        candidate = Path(bundle).resolve()
        if candidate not in roots:
            roots.append(candidate)
    return roots


def _delete_zone_identifier(path):
    """Delete ``path:Zone.Identifier``; return True only when it existed."""
    if not _kernel().DeleteFileW(f'{path}:{ZONE_IDENTIFIER}'):
        error = ctypes.get_last_error()
        if error in (2, 3):  # ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND
            return False
        raise OSError(error, ctypes.FormatError(error), str(path))
    return True


def unblock_package(root=None, *, force=False):
    """Remove Mark-of-the-Web from this program's files before .NET loads.

    Only the packaged application folder is touched. Running from source does
    nothing unless ``force`` is supplied, so a checkout is never modified.
    """
    result = {'attempted': False, 'root': None, 'removed': 0, 'failed': []}
    if os.name != 'nt':
        return result
    if not force and not getattr(sys, 'frozen', False):
        return result
    roots = [Path(root).resolve()] if root else _package_roots()
    result['attempted'] = True
    result['root'] = str(roots[0])
    for base in roots:
        if not base.is_dir():
            continue
        for path in base.rglob('*'):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                if _delete_zone_identifier(path):
                    result['removed'] += 1
            except OSError as error:
                if len(result['failed']) < 20:
                    result['failed'].append(
                        {'path': str(path), 'error': str(error)}
                    )
    return result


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

def diagnose():
    from core import power_plans, elevation
    page = Path(__file__).resolve().parents[1] / 'web' / 'index.html'
    result = dict(frozen=bool(getattr(sys,'frozen',False)), python=sys.version.split()[0],
                  executable=sys.executable, windows=platform.platform(), elevated=elevation.is_process_elevated(),
                  integrity=process_integrity_level(), package_root=str(package_root()),
                  resources={name:(page.parent/name).is_file() for name in ['index.html','app.js','editor.js','management.js','styles.css']})
    try:
        result['webview2']=webview2_version()
        plans=power_plans.list_plans()
        result['plan_count']=len(plans)
        result['active_count']=sum(bool(p['active']) for p in plans)
        result['passed']=all(result['resources'].values()) and result['active_count']==1
    except Exception as error:
        result.update(passed=False,error=str(error))
    return result

def save_report(path, result):
    Path(path).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')

def startup_error_message(error, integrity=None):
    detail = str(error)
    if 'Python.Runtime' in detail or '0x80131515' in detail or 'FileLoadException' in detail:
        instruction = (
            'Python/.NET 桥接组件未能加载。最常见原因是 ZIP 从浏览器下载后被 Windows 标记，'
            '解压后 DLL 仍带有“来自 Internet”的阻止标记。\n'
            '1. 右键下载的 ZIP → 属性 → 勾选“解除锁定” → 确定，再完整解压。\n'
            '2. 将 ZIP 完整解压到仓库之外的新建普通本地文件夹（如桌面或文档），保留 _internal；'
            '不要只复制 EXE，也不要解压到源码仓库或带锁标的目录。\n'
            '3. 首次启动会自动移除本程序文件的下载标记；若仍失败，请提供下面的错误详情。'
        )
        if integrity == 'Low':
            instruction += (
                '\n当前进程运行在 Windows 低完整性级别，通常是因为从源码仓库或受限制目录启动。'
                '请把整个解压文件夹复制到桌面或文档后重新运行。'
            )
    else:
        instruction = '程序未能启动。请根据下面的具体错误检查运行环境，并保留完整便携包文件。'
    return instruction + '\n\n错误详情：\n' + detail


def show_startup_error(error):
    message = startup_error_message(error, process_integrity_level())
    try:
        from core.paths import data_directory
        folder=data_directory(); folder.mkdir(parents=True,exist_ok=True)
        (folder/'startup-error.txt').write_text(message,encoding='utf-8')
    except OSError: pass
    ctypes.windll.user32.MessageBoxW(None,message,'电源计划管理器 · 启动失败',0x10)
