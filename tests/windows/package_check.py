"""Verify an extracted portable build with external Python absent from its PATH."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile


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
    report={'zip':str(archive),'extracted_root':str(root),'bytes':archive.stat().st_size,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'checks':[],'passed':False}
    try:
        assert archive.with_suffix('.zip.sha256').read_text(encoding='ascii').split()[0]==report['sha256']
        with zipfile.ZipFile(archive) as bundle:
            assert bundle.testzip() is None
            for name in bundle.namelist():
                assert (root/name).resolve().is_relative_to(root.resolve())
                assert Path(name).suffix.lower() not in {'.ps1','.cs'}
            bundle.extractall(root)
        report['checks'].append('ZIP SHA256, CRC, contained paths, no legacy PS1/C#')
        package=root/'PowerPlanManager-Preview'
        manifest=json.loads((package/'SHA256.json').read_text(encoding='utf-8'))
        actual={str(p.relative_to(package)).replace('\\','/') for p in package.rglob('*') if p.is_file() and p.name!='SHA256.json'}
        assert actual==set(manifest)
        for name,expected in manifest.items(): assert hashlib.sha256((package/name).read_bytes()).hexdigest()==expected,name
        report['manifest_files']=len(manifest);report['checks'].append('all extracted files match manifest')
        exe=package/'PowerPlanManager-Preview.exe';report['exe']=str(exe)
        env=dict(os.environ)
        env['PATH']=str(Path(os.environ['SystemRoot'])/'System32')
        env.pop('PYTHONPATH',None);env.pop('PYTHONHOME',None)
        for option,name in [('--diagnose','isolated-diagnose.json'),('--smoke-test','isolated-smoke-test.json')]:
            destination=output/name
            destination.unlink(missing_ok=True)
            result=subprocess.run([str(exe),option,str(destination)],env=env,cwd=root,timeout=65)
            assert result.returncode==0,(option,result.returncode)
            data=json.loads(destination.read_text(encoding='utf-8'))
            assert data['passed'],data
            report['checks'].append(option+' passed without Python on PATH')
        result=subprocess.run([str(exe),'--elevation-helper','--unknown-option'],env=env,cwd=root,timeout=15)
        assert result.returncode==2,result.returncode
        report['checks'].append('windowed invalid helper exits 2 without blocking dialog')
        report['passed']=True
    except Exception as error:
        report['error']=str(error)
    finally:
        (output/'package-checks.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    return 0 if report['passed'] else 1

if __name__=='__main__': raise SystemExit(main())
