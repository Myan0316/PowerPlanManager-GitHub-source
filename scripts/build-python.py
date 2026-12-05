"""Build the Python/WebView2 onedir preview. Does not publish or modify power settings."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import struct

ROOT=Path(__file__).resolve().parents[1]
NAME='PowerPlanManager-Preview'
DIST=ROOT/'dist/python-preview'
WORK=ROOT/'artifacts/python-build'

def run(*args):
    subprocess.run(args,cwd=ROOT,check=True)

def main():
    if sys.platform != 'win32' or struct.calcsize('P') != 8: raise SystemExit('Build on Windows x64 with Python 3.11.')
    if importlib.metadata.version('pyinstaller') != '6.22.0': raise SystemExit('Install requirements-build.txt first.')
    run(sys.executable,'-X','utf8','-m','unittest','discover','-s','tests/python','-p','test_*.py')
    for test in ['t001-ui-flow.test.mjs','t003-elevation-ui.test.mjs']:
        run('node',str(ROOT/'tests/web'/test))
    for target in [DIST, WORK]:
        if not target.resolve().is_relative_to(ROOT.resolve()) or target.resolve() == ROOT.resolve():
            raise SystemExit('Build output must stay inside this workspace.')
    WORK.mkdir(parents=True,exist_ok=True)
    run(sys.executable,'-m','PyInstaller','--noconfirm','--onedir','--windowed','--noupx',
        '--name',NAME,'--distpath',str(DIST),'--workpath',str(WORK/'work'),'--specpath',str(WORK),
        '--paths',str(ROOT/'src'),'--add-data',str(ROOT/'src/web')+';web',
        '--hidden-import','webview.platforms.edgechromium',str(ROOT/'src/main.py'))
    package=DIST/NAME
    (package/'使用说明.txt').write_text(
        '电源计划管理器 Python 预览版\n完整解压后运行 PowerPlanManager-Preview.exe，保留 _internal 文件夹。\n'
        '请将 ZIP 完整解压到仓库之外的新建普通本地目录（如桌面或文档），不要只复制 EXE，也不要解压到源码仓库。\n'
        '如果 ZIP 是从浏览器下载的，首次启动只会移除白名单内必要程序集（pythonnet 的 Python.Runtime.dll 与 WebView2 互操作程序集）的“来自 Internet”阻止标记，不会处理全部程序文件；'
        '若 Windows 仍阻止加载，请右键 ZIP → 属性 → 勾选“解除锁定”后再解压。\n'
        '无需安装 Python。需要 Windows x64、.NET Framework 4.8 与 Microsoft Edge WebView2 Evergreen Runtime。\n'
        '普通权限启动，写入需要额外权限时请求 Windows UAC；不要手动以管理员身份启动主程序。\n'
        '数据：%LOCALAPPDATA%\\PowerPlanManager。限制与实测结果见源码 README.md。\n'
        '本包未签名、未发布。\n',encoding='utf-8')
    shutil.copy2(ROOT/'LICENSE',package/'LICENSE.txt')
    licenses=package/'licenses';licenses.mkdir(exist_ok=True)
    for name in ['pywebview','pythonnet','clr-loader','cffi','pyinstaller','bottle','proxy-tools','typing-extensions']:
        distribution=importlib.metadata.distribution(name)
        for entry in distribution.files or []:
            if any(word in str(entry).lower() for word in ['license','copying']) and Path(distribution.locate_file(entry)).is_file():
                source=Path(distribution.locate_file(entry))
                shutil.copy2(source,licenses/(name+'-'+source.name))
    manifest={str(p.relative_to(package)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(package.rglob('*')) if p.is_file() and p.name!='SHA256.json'}
    (package/'SHA256.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    (WORK/'environment.txt').write_text(subprocess.check_output([sys.executable,'-m','pip','freeze'],text=True),encoding='utf-8')
    archive=Path(shutil.make_archive(str(DIST/NAME),'zip',DIST,NAME))
    archive.with_suffix('.zip.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest()+'  '+archive.name+'\n',encoding='ascii')
    print(archive)

if __name__=='__main__': main()
