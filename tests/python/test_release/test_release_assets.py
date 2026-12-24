"""Release preflight must reject stale sources and altered assets without networking."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPTS = Path(__file__).resolve().parents[3] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from release_tools import release_check


class ReleaseAssetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / (release_check.ARCHIVE_NAME + '.zip')
        self.source = self.root / 'source.zip'
        self.input_name = 'src/example.py'
        self.content = b'print("hello")\n'
        self.inputs = {self.input_name: hashlib.sha256(self.content).hexdigest()}
        metadata = json.dumps({'version': release_check.VERSION, 'inputs': self.inputs}).encode()
        self.payload = {'PowerPlanManager.exe': b'fake exe for integrity tests', 'BUILD-INFO.json': metadata}
        self.write_portable()
        with zipfile.ZipFile(self.source, 'w') as bundle:
            bundle.writestr(self.input_name, self.content)
            bundle.writestr('SOURCE_MANIFEST.sha256', self.inputs[self.input_name] + '  ' + self.input_name + '\n')
        self.snapshot = patch.object(release_check, 'source_snapshot', return_value=self.inputs)
        self.snapshot.start()
        self.addCleanup(self.snapshot.stop)

    def write_portable(self):
        prefix = release_check.PRODUCT_NAME + '/'
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            for name, data in self.payload.items(): bundle.writestr(prefix + name, data)
            bundle.writestr(prefix+'SHA256.json', json.dumps({name:hashlib.sha256(data).hexdigest() for name,data in self.payload.items()}))
        self.archive.with_suffix('.zip.sha256').write_text(hashlib.sha256(self.archive.read_bytes()).hexdigest() + '  ' + self.archive.name + '\n',encoding='ascii')

    def test_consistent_assets_produce_local_manifest(self):
        report = release_check.validate_assets(self.archive, self.source)
        self.assertEqual('dry-run', report['mode'])
        self.assertEqual(3, len(report['assets']))
        self.assertEqual(release_check.VERSION, report['version'])

    def test_changed_source_rejects_previously_valid_build(self):
        self.inputs[self.input_name] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'stale'):
            release_check.validate_assets(self.archive, self.source)

    def test_modified_zip_without_updated_checksum_is_rejected(self):
        with self.archive.open('ab') as stream: stream.write(b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            release_check.validate_assets(self.archive, self.source)

    def test_source_archive_extra_or_changed_content_is_rejected(self):
        with zipfile.ZipFile(self.source, 'w') as bundle:
            bundle.writestr(self.input_name, b'changed')
            bundle.writestr('SOURCE_MANIFEST.sha256', self.inputs[self.input_name] + '  ' + self.input_name)
        with self.assertRaisesRegex(ValueError, 'stale'):
            release_check.validate_assets(self.archive, self.source)
