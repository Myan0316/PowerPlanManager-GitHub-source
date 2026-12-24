"""Validate release assets and print a manifest. Never performs network operations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from core.common.version import VERSION, PRODUCT_NAME, ARCHIVE_NAME, TITLE
sys.path.insert(0, str(ROOT / 'scripts'))
from release_tools.release_metadata import source_snapshot


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def archive_entries(bundle):
    entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
    names = [entry.filename for entry in entries]
    if len(names) != len(set(names)):
        raise ValueError('Archive contains duplicate entries.')
    if sum(entry.file_size for entry in entries) > 512 * 1024 * 1024:
        raise ValueError('Archive exceeds the release size limit.')
    return set(names)


def validate_assets(archive, source_archive):
    archive, source_archive = Path(archive).resolve(), Path(source_archive).resolve()
    checksum = archive.with_suffix('.zip.sha256')
    if archive.name != ARCHIVE_NAME + '.zip':
        raise ValueError('ZIP filename does not match the application version.')
    digest = sha256(archive.read_bytes())
    if checksum.read_text(encoding='ascii').strip().split() != [digest, archive.name]:
        raise ValueError('ZIP checksum or checksum filename mismatch.')
    inputs = source_snapshot()
    prefix = PRODUCT_NAME + '/'
    with zipfile.ZipFile(archive) as bundle:
        names = archive_entries(bundle)
        manifest = json.loads(bundle.read(prefix + 'SHA256.json'))
        expected = {prefix + name for name in manifest} | {prefix + 'SHA256.json'}
        if names != expected:
            raise ValueError('Portable ZIP file set differs from SHA256.json.')
        for name, expected_hash in manifest.items():
            if sha256(bundle.read(prefix + name)) != expected_hash:
                raise ValueError('Portable file checksum mismatch: ' + name)
        metadata = json.loads(bundle.read(prefix + 'BUILD-INFO.json'))
        if metadata != {'version': VERSION, 'inputs': inputs}:
            raise ValueError('Portable build is stale: rebuild from the current public sources.')
    with zipfile.ZipFile(source_archive) as bundle:
        names = archive_entries(bundle)
        if names != set(inputs) | {'SOURCE_MANIFEST.sha256'}:
            raise ValueError('Source ZIP file set differs from the public build inputs.')
        for name, expected_hash in inputs.items():
            if sha256(bundle.read(name)) != expected_hash:
                raise ValueError('Source ZIP is stale: ' + name)
        expected_manifest = {digest.lower() + '  ' + name for name, digest in inputs.items()}
        actual_manifest = {line.lower().split('  ', 1)[0] + '  ' + line.split('  ', 1)[1]
                           for line in bundle.read('SOURCE_MANIFEST.sha256').decode('utf-8-sig').splitlines()}
        if actual_manifest != expected_manifest:
            raise ValueError('Source checksum manifest mismatch.')
    notes = ROOT / 'docs' / ('RELEASE_NOTES_v' + VERSION + '.md')
    assets = [{'path': str(path), 'name': path.name, 'bytes': path.stat().st_size,
               'sha256': sha256(path.read_bytes())}
              for path in (archive, checksum, source_archive)]
    return {'version': VERSION, 'tag': 'v' + VERSION, 'title': TITLE,
            'notes': str(notes), 'assets': assets, 'mode': 'dry-run',
            'public_input_count': len(inputs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zip', type=Path, default=Path(os.environ['LOCALAPPDATA']) /
                        'PowerPlanManager-dev/build/dist' / (ARCHIVE_NAME + '.zip'))
    parser.add_argument('--source-zip', type=Path, default=ROOT / 'dist/PowerPlanManager-GitHub-source.zip')
    args = parser.parse_args()
    try:
        result = validate_assets(args.zip, args.source_zip)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        print('Release validation failed: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
