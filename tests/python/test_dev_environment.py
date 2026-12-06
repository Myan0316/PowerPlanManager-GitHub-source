"""Development preflight protects executable/output locations, not just cwd."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    'dev_environment', Path(__file__).resolve().parents[2] / 'scripts/dev_environment.py')
dev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev)


@unittest.skipUnless(os.name == 'nt', 'Windows integrity and path policy')
class DevelopmentEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def check(self, source_label='Medium', process='Medium', allow=False, output_label='Medium'):
        source = Path('C:/ppm-source-for-test')
        target = dev.default_dev_root() / 'build' / 'test-output'
        def labels(path):
            if Path(path) == source:
                return source_label
            if Path(path) == target:
                return output_label
            return 'Medium'
        with patch.object(dev, 'process_integrity_level', return_value=process), \
                patch.object(dev, 'path_integrity', side_effect=labels):
            dev.check_environment(source, (target,), allow)

    def test_low_source_requires_explicit_override(self):
        with self.assertRaisesRegex(ValueError, '源码目录'):
            self.check(source_label='Low')
        self.check(source_label='Low', allow=True)

    def test_override_does_not_allow_low_or_unknown_process(self):
        for label in ('Low', 'Untrusted', 'Unknown'):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, '进程'):
                self.check(source_label='Low', process=label, allow=True)

    def test_override_does_not_allow_unknown_source(self):
        with self.assertRaisesRegex(ValueError, '源码目录'):
            self.check(source_label='Unknown', allow=True)

    def test_override_does_not_allow_low_or_unknown_output(self):
        for label in ('Low', 'Untrusted', 'Unknown'):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, '构建目录'):
                self.check(source_label='Low', output_label=label, allow=True)

    def test_override_does_not_allow_low_interpreter(self):
        with patch.object(dev, 'process_integrity_level', return_value='Medium'), \
                patch.object(dev, 'path_integrity', return_value='Low'), \
                self.assertRaisesRegex(ValueError, '解释器'):
            dev.check_environment(allow_low_source=True)

    def test_label_read_failure_is_not_reported_as_medium(self):
        with patch.object(dev, 'process_integrity_level', return_value='Medium'), \
                patch.object(dev, 'path_integrity', side_effect=OSError('denied')), \
                self.assertRaises(OSError):
            dev.check_environment()

    def test_rejects_workspace_system_interpreter_and_ancestors(self):
        paths = [dev.ROOT, dev.ROOT / 'dist', dev.ROOT.parent,
                 Path(os.environ['SystemRoot']) / 'Temp/ppm',
                 Path(dev.sys.prefix) / 'build', Path(dev.sys.prefix).anchor,
                 Path.home(), Path(os.environ['LOCALAPPDATA'])]
        for path in paths:
            with self.subTest(path=path), self.assertRaises(ValueError):
                dev.validate_output_path(path)

    def test_accepts_dedicated_external_output(self):
        path = dev.default_dev_root() / 'build/dist'
        self.assertEqual(dev.validate_output_path(path), path.resolve())

    def test_directory_and_new_child_labels_can_be_read(self):
        with tempfile.TemporaryDirectory(prefix='ppm-preflight-') as root:
            label = dev.path_integrity(root)
            self.assertIn(label, ('Untrusted', 'Low', 'Medium', 'High', 'System'))
            self.assertEqual(label, dev.path_integrity(Path(root) / 'not-created'))

    def test_medium_environment_passes(self):
        self.check()
