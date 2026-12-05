"""Read-only runtime diagnostics and a visible startup error for windowed builds."""
import ctypes
import json
import os
from pathlib import Path
import platform
import sys

RUNTIME_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'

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

def startup_error_message(error):
    detail = str(error)
    if 'Python.Runtime' in detail or '0x80131515' in detail:
        instruction = (
            'Python/.NET 桥接组件未能加载。\n'
            '请将便携 ZIP 完整解压到仓库之外的新建本地文件夹，再运行其中的 EXE；'
            '保留 _internal 文件夹，不要只复制 EXE。\n'
            '受限构建目录的文件标签可能阻止 .NET 加载。若解压到新目录后仍失败，'
            '请提供下面的错误详情以便检查 .NET Framework 4.8 和文件完整性。'
        )
    else:
        instruction = '程序未能启动。请根据下面的具体错误检查运行环境，并保留完整便携包文件。'
    return instruction + '\n\n错误详情：\n' + detail


def show_startup_error(error):
    message = startup_error_message(error)
    try:
        from core.paths import data_directory
        folder=data_directory(); folder.mkdir(parents=True,exist_ok=True)
        (folder/'startup-error.txt').write_text(message,encoding='utf-8')
    except OSError: pass
    ctypes.windll.user32.MessageBoxW(None,message,'电源计划管理器 · 启动失败',0x10)
