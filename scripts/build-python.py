"""Build the Python/WebView2 portable application. Does not publish or modify power settings."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from dev_environment import check_environment, default_dev_root, validate_output_path

from release_tools.release_metadata import source_snapshot, write_icon, write_version_resource
from core.common.version import VERSION, PRODUCT_NAME, DISPLAY_NAME, TITLE, ARCHIVE_NAME

ROOT=Path(__file__).resolve().parents[1]
NAME=PRODUCT_NAME


def run(*args):
    subprocess.run(args,cwd=ROOT,check=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, help='ZIP output directory outside the repository')
    parser.add_argument('--work', type=Path, help='Build cache parent outside the repository')
    args = parser.parse_args()
    inputs = source_snapshot()
    try:
        base = default_dev_root() / 'build'
        dist = validate_output_path(args.dist or base / 'dist')
        work_root = validate_output_path(args.work or base / 'work')
        check_environment(ROOT, (dist, work_root), allow_low_source=True)
        dist.mkdir(parents=True, exist_ok=True)
        work_root.mkdir(parents=True, exist_ok=True)
        # Recheck newly-created directories rather than trusting only their parents.
        check_environment(ROOT, (dist, work_root), allow_low_source=True)
    except (OSError, ValueError) as error:
        raise SystemExit(f'Build environment rejected: {error}')
    work = Path(tempfile.mkdtemp(prefix='run-', dir=work_root))
    staging = work / 'dist'
    print(f'Build intermediates: {work}', flush=True)
    write_icon(work/'app.ico')
    write_version_resource(work/'version.txt', VERSION, NAME, DISPLAY_NAME)
    if importlib.metadata.version('pyinstaller') != '6.22.0': raise SystemExit('Install requirements-build.txt first.')
    run(sys.executable,'-X','utf8','-m','unittest','discover','-s','tests/python','-p','test_*.py')
    for test in ['t001-ui-flow.test.mjs','t003-elevation-ui.test.mjs',
                 'monitor-lifecycle.test.mjs']:
        run('node',str(ROOT/'tests/web'/test))
    run(sys.executable,'-m','PyInstaller','--noconfirm','--onedir','--windowed','--noupx',
        '--name',NAME,'--icon',str(work/'app.ico'),'--version-file',str(work/'version.txt'),'--distpath',str(staging),'--workpath',str(work/'work'),'--specpath',str(work),
        '--paths',str(ROOT/'src'),'--add-data',str(ROOT/'src/web')+';web',
        '--hidden-import','webview.platforms.edgechromium',str(ROOT/'src/main.py'))
    package=staging/NAME
    (package/'使用说明.txt').write_text(
        f'{TITLE}\n完整解压后运行 {NAME}.exe，保留 _internal 文件夹。\n'
        '请将 ZIP 完整解压到仓库之外的新建普通本地目录（如桌面或文档），不要只复制 EXE，也不要解压到源码仓库。\n'
        '如果 ZIP 是从浏览器下载的，首次启动只会移除白名单内必要程序集（pythonnet 的 Python.Runtime.dll 与 WebView2 互操作程序集）的“来自 Internet”阻止标记，不会处理全部程序文件；'
        '若 Windows 仍阻止加载，请右键 ZIP → 属性 → 勾选“解除锁定”后再解压。\n'
        '无需安装 Python。需要 Windows x64、.NET Framework 4.8 与 Microsoft Edge WebView2 Evergreen Runtime。\n'
        '普通权限启动，写入需要额外权限时请求 Windows UAC；不要手动以管理员身份启动主程序。\n'
        '数据：%LOCALAPPDATA%\\PowerPlanManager。限制与实测结果见源码 README.md。\n'
        '本包未签名；当前发布状态和已验证范围见随附发布说明。\n',encoding='utf-8')
    shutil.copy2(ROOT/'LICENSE',package/'LICENSE.txt')
    shutil.copy2(ROOT/'docs/USER_GUIDE.md',package/'使用指南.md')
    shutil.copy2(ROOT/f'docs/RELEASE_NOTES_v{VERSION}.md',package/'RELEASE_NOTES.txt')
    (package/'BUILD-INFO.json').write_text(json.dumps({'version':VERSION,'inputs':inputs},ensure_ascii=False,indent=2),encoding='utf-8')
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
    (work/'environment.txt').write_text(subprocess.check_output([sys.executable,'-m','pip','freeze'],text=True),encoding='utf-8')
    # Publish only complete archives. PyInstaller never removes a previous build.
    if source_snapshot() != inputs:
        raise SystemExit('Source changed during build; archive not published.')
    pending = Path(shutil.make_archive(str(work/ARCHIVE_NAME), 'zip', staging, NAME))
    archive = dist / pending.name
    with tempfile.NamedTemporaryFile(dir=dist, suffix='.pending', delete=False) as stream:
        pending_copy = Path(stream.name)
    try:
        shutil.copyfile(pending, pending_copy)
        os.replace(pending_copy, archive)
    finally:
        pending_copy.unlink(missing_ok=True)
    archive.with_suffix('.zip.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest()+'  '+archive.name+'\n',encoding='ascii')
    print(archive)

if __name__=='__main__': main()
