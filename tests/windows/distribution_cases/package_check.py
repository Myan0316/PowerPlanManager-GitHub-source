"""Verify an extracted portable build with external Python absent from its PATH."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

ZONE = ':Zone.Identifier'
MARK = '[ZoneTransfer]\r\nZoneId=3\r\n'


def has_zone(path):
    try:
        with open(str(path) + ZONE, 'rb'):
            return True
    except FileNotFoundError:
        return False


def add_zone(path):
    with open(str(path) + ZONE, 'w', encoding='ascii') as stream:
        stream.write(MARK)


def token_integrity():
    """Return Low/Medium/High for the current process using the token RID."""
    if os.name != 'nt':
        return 'Unknown'
    try:
        advapi = ctypes.WinDLL('advapi32')
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        advapi.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
        ]
        advapi.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
        token = wintypes.HANDLE()
        assert advapi.OpenProcessToken(
            kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token))
        try:
            size = wintypes.DWORD()
            advapi.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            assert advapi.GetTokenInformation(
                token, 25, buffer, size.value, ctypes.byref(size))
            class Label(ctypes.Structure):
                _fields_ = [('Sid', ctypes.c_void_p), ('Attributes', wintypes.DWORD)]
            class Mandatory(ctypes.Structure):
                _fields_ = [('Label', Label)]
            label = ctypes.cast(buffer, ctypes.POINTER(Mandatory)).contents
            count = advapi.GetSidSubAuthorityCount(label.Label.Sid).contents.value
            rid = advapi.GetSidSubAuthority(label.Label.Sid, count - 1).contents.value
            return {0x1000: 'Low', 0x2000: 'Medium', 0x3000: 'High'}.get(rid, hex(rid))
        finally:
            kernel.CloseHandle(token)
    except Exception:
        return 'Unknown'


def native_smoke_conclusion(integrity, execution):
    """Classify a real smoke execution without claiming Medium from other ILs."""
    environment = integrity if integrity in ('Low', 'Medium', 'High') else 'Unknown'
    passed = bool(execution.get('passed'))
    if environment == 'Medium':
        medium = 'PASS' if passed else 'FAILED (Medium)'
        medium_verified = bool(passed)
    elif environment == 'Low':
        medium = 'NOT VERIFIED (Low integrity)'
        medium_verified = False
    elif environment == 'High':
        medium = 'NOT VERIFIED (High integrity)'
        medium_verified = False
    else:
        medium = 'NOT VERIFIED (Unknown integrity)'
        medium_verified = False
    if passed:
        native = ('PASS' if environment == 'Medium'
                  else f'PASS ({environment} integrity; Medium validation not exercised)')
    else:
        native = f"FAILED ({environment} integrity; returncode={execution.get('returncode')})"
    return {
        'native_smoke': native,
        'native_smoke_passed': passed,
        'native_smoke_medium': medium,
        'native_smoke_medium_verified': medium_verified,
        'native_smoke_environment': environment,
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip',required=True)
    parser.add_argument('--output-dir',required=True)
    parser.add_argument('--extract-dir',help='New directory for a persistent verified copy; must not exist')
    args=parser.parse_args()
    archive=Path(args.zip).resolve();output=Path(args.output_dir).resolve();output.mkdir(parents=True,exist_ok=True)
    if args.extract_dir:
        root=Path(args.extract_dir).resolve()
        root.mkdir(parents=True,exist_ok=False)
    else:
        root=Path(tempfile.mkdtemp(prefix='PowerPlanManager-最终 便携-'))
    report={'zip':str(archive),'extracted_root':str(root),'bytes':archive.stat().st_size,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'checks':[],'integrity':token_integrity(),'passed':False}
    try:
        assert archive.with_suffix('.zip.sha256').read_text(encoding='ascii').split()[0]==report['sha256']
        with zipfile.ZipFile(archive) as bundle:
            assert bundle.testzip() is None
            for name in bundle.namelist():
                assert (root/name).resolve().is_relative_to(root.resolve())
                assert Path(name).suffix.lower() not in {'.ps1','.cs'}
            bundle.extractall(root)
        report['checks'].append('ZIP SHA256, CRC, contained paths, no legacy PS1/C#')
        package=root/'PowerPlanManager'
        manifest=json.loads((package/'SHA256.json').read_text(encoding='utf-8'))
        actual={str(p.relative_to(package)).replace('\\','/') for p in package.rglob('*') if p.is_file() and p.name!='SHA256.json'}
        assert actual==set(manifest)
        for name,expected in manifest.items(): assert hashlib.sha256((package/name).read_bytes()).hexdigest()==expected,name
        report['manifest_files']=len(manifest);report['checks'].append('all extracted files match manifest')
        report['version']=json.loads((package/'BUILD-INFO.json').read_text(encoding='utf-8'))['version']
        exe=package/'PowerPlanManager.exe';report['exe']=str(exe)
        env=dict(os.environ)
        env['PATH']=str(Path(os.environ['SystemRoot'])/'System32')
        env.pop('PYTHONPATH',None);env.pop('PYTHONHOME',None)

        # Simulate a ZIP downloaded from a browser: extraction leaves a
        # Zone.Identifier on the bundled .NET assemblies. The EXE must remove
        # them before pythonnet starts.
        marked=[package/'_internal/pythonnet/runtime/Python.Runtime.dll']
        webview_dll=next(package.rglob('Microsoft.Web.WebView2.Core.dll'),None)
        if webview_dll: marked.append(webview_dll)
        marked=[path for path in marked if path.is_file()]
        assert len(marked)>=1, 'expected bundled .NET assemblies'
        for path in marked: add_zone(path)
        report['marked_for_download']=[str(p.relative_to(package)) for p in marked]
        unblock=output/'unblock-self-test.json'
        result=subprocess.run([str(exe),'--unblock-self-test',str(unblock)],env=env,cwd=root,timeout=65)
        assert result.returncode==0,(result.returncode,unblock.read_text(encoding='utf-8') if unblock.is_file() else '')
        unblocked=json.loads(unblock.read_text(encoding='utf-8'))
        assert unblocked['attempted'] and not unblocked['failed'],unblocked
        assert unblocked['removed']>=len(marked),unblocked
        assert all(not has_zone(path) for path in marked),'download mark remains'
        report['removed_download_marks']=unblocked['removed']
        report['checks'].append('frozen EXE removed simulated Mark-of-the-Web from .NET DLLs')

        for option,name in [('--diagnose','isolated-diagnose.json')]:
            destination=output/name
            destination.unlink(missing_ok=True)
            result=subprocess.run([str(exe),option,str(destination)],env=env,cwd=root,timeout=65)
            assert result.returncode==0,(option,result.returncode)
            data=json.loads(destination.read_text(encoding='utf-8'))
            assert data['passed'],data
            assert data['version']==report['version'],data
            report['checks'].append(option+' passed without Python on PATH')
        smoke=output/'isolated-smoke-test.json'
        smoke.unlink(missing_ok=True)
        smoke_record={
            'executed': False, 'launched': False, 'returncode': None,
            'timed_out': False, 'passed': False, 'error': None, 'output': {},
        }
        smoke_record['executed']=True
        try:
            result=subprocess.run([str(exe),'--smoke-test',str(smoke)],env=env,cwd=root,timeout=90)
            smoke_record['launched']=True
            smoke_record['returncode']=result.returncode
        except subprocess.TimeoutExpired as error:
            smoke_record['launched']=True
            smoke_record['timed_out']=True
            smoke_record['error']=f'timed out after {error.timeout}s'
        except OSError as error:
            smoke_record['error']=str(error)
        smoke_data={}
        if smoke.is_file():
            try:
                smoke_data=json.loads(smoke.read_text(encoding='utf-8'))
            except (OSError, ValueError) as error:
                smoke_record['error']='invalid smoke report: '+str(error)
        smoke_record['output']=smoke_data
        smoke_record['error']=smoke_record['error'] or smoke_data.get('error')
        smoke_record['passed']=(
            not smoke_record['timed_out']
            and smoke_record['returncode']==0
            and bool(smoke_data.get('passed'))
        )
        conclusion = native_smoke_conclusion(report['integrity'], smoke_record)
        smoke_record['medium_verified']=conclusion['native_smoke_medium_verified']
        smoke_record['medium_status']=conclusion['native_smoke_medium']
        report['native_smoke_execution']=smoke_record
        report['native_smoke']=conclusion['native_smoke']
        report['native_smoke_passed']=conclusion['native_smoke_passed']
        report['native_smoke_medium_verified']=conclusion['native_smoke_medium_verified']
        report['native_smoke_medium']=conclusion['native_smoke_medium']
        report['native_smoke_environment']=conclusion['native_smoke_environment']
        report['native_smoke_observed']=(
            smoke_record['error'] or ('returncode '+str(smoke_record['returncode']))
        )
        if conclusion['native_smoke_passed']:
            report['checks'].append(
                'native smoke command executed and PASSED in '
                + conclusion['native_smoke_environment']
                + ' integrity; Medium native validation '
                + conclusion['native_smoke_medium']
            )
        else:
            report['checks'].append(
                'native smoke command executed and FAILED in '
                + conclusion['native_smoke_environment']
                + ' integrity; Medium native validation '
                + conclusion['native_smoke_medium']
                + '; error=' + repr(smoke_record['error'])
            )
        result=subprocess.run([str(exe),'--elevation-helper','--unknown-option'],env=env,cwd=root,timeout=15)
        assert result.returncode==2,result.returncode
        report['checks'].append('windowed invalid helper exits 2 without blocking dialog')
        report['structural_checks_passed']=True
        report['passed']=bool(smoke_record['passed'])
    except Exception as error:
        report['error']=str(error)
    finally:
        (output/'package-checks.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    return 0 if report['passed'] else 1

if __name__=='__main__': raise SystemExit(main())
