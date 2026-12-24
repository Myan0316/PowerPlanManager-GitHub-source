"""R-06: exercise the shared whitelist and the actual PowerShell export path."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from release_tools import release_metadata
from release_tools import release_check


class PublicSourceListTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.object(release_metadata, "ROOT", self.root))
        self.enterContext(patch.object(release_metadata, "PUBLIC_ROOT", ("README.md", "docs/notes.md")))
        for name, text in (("README.md", "public"), ("docs/notes.md", "notes"),
                           ("src/main.py", "pass"), ("scripts/build.ps1", "# build"),
                           ("tests/test.py", "# tests")):
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")

    def test_new_source_files_are_shared_and_private_root_files_are_excluded(self):
        (self.root / "src/new.js").write_text("// new", encoding="utf-8")
        (self.root / "local-config.json").write_text('{"private":true}', encoding="utf-8")
        cache = self.root / "src/__pycache__"
        cache.mkdir()
        (cache / "main.pyc").write_bytes(b"cache")
        expected = {"README.md", "docs/notes.md", "src/main.py", "src/new.js",
                    "scripts/build.ps1", "tests/test.py"}
        self.assertEqual(expected, set(release_metadata.public_source_files()))
        snapshot = release_metadata.source_snapshot()
        self.assertEqual(expected, set(snapshot))
        self.assertEqual(hashlib.sha256(b"// new").hexdigest(), snapshot["src/new.js"])

    def test_unexpected_source_documents_or_data_fail_closed(self):
        for name in ("private.md", "config.json"):
            with self.subTest(name=name):
                file = self.root / "src" / name
                file.write_text("private", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Unexpected public source file type"):
                    release_metadata.public_source_files()
                file.unlink()

    def test_missing_required_document_fails_both_build_and_export_list(self):
        (self.root / "docs/notes.md").unlink()
        for function in (release_metadata.public_source_files, release_metadata.source_snapshot):
            with self.assertRaises((FileNotFoundError, ValueError)):
                function()

    def test_inaccessible_source_directory_fails_instead_of_omitting_inputs(self):
        denied = self.root / "src/unreadable"
        denied.mkdir()
        scan = release_metadata.os.scandir

        def restricted(path):
            if Path(path) == denied:
                raise PermissionError("unreadable source directory")
            return scan(path)

        with patch.object(release_metadata.os, "scandir", side_effect=restricted):
            with self.assertRaisesRegex(PermissionError, "unreadable source directory"):
                release_metadata.public_source_files()

    def test_links_in_files_and_parent_directories_are_rejected(self):
        target = self.root / "outside.py"
        target.write_text("private", encoding="utf-8")
        link = self.root / "src/linked.py"
        try:
            link.symlink_to(target)
        except OSError as error:
            self.skipTest("This host cannot create symbolic links: " + str(error))
        with self.assertRaisesRegex(ValueError, "do not follow links"):
            release_metadata.source_snapshot()
        link.unlink()
        (self.root / "docs/notes.md").unlink()
        (self.root / "docs").rmdir()
        other = self.root / "private-docs"
        other.mkdir()
        (other / "notes.md").write_text("private notes", encoding="utf-8")
        (self.root / "docs").symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "do not follow links"):
            release_metadata.public_source_files()


class ReleaseVersionTests(unittest.TestCase):
    def test_candidate_and_stable_windows_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            resource = Path(directory) / "version.txt"
            for suffix, revision in (("-rc2", 2), ("-rc3", 3), ("", 0)):
                version = "0.5.0" + suffix
                with self.subTest(version=version):
                    release_metadata.write_version_resource(resource, version, "PowerPlanManager", "电源计划管理器")
                    text = resource.read_text(encoding="utf-8")
                    for key in ("filevers", "prodvers"):
                        self.assertIn(f"{key}=(0, 5, 0, {revision})", text)
                    for key in ("FileVersion", "ProductVersion"):
                        self.assertIn(f"StringStruct('{key}', '{version}')", text)
                    self.assertIn(f"flags={2 if revision else 0},", text)


class SourceExporterIntegrationTests(unittest.TestCase):
    def test_cli_matches_real_build_inputs_and_current_version_documents(self):
        result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/release_tools/release_metadata.py"),
                                 "--source-files"], capture_output=True, text=True, check=True, timeout=30)
        files = set(json.loads(result.stdout))
        self.assertEqual(set(release_metadata.source_snapshot()), files)
        # Only the public guide, release notes needed by the release workflow
        # and standalone public acceptance instructions enter the source ZIP.
        public_docs = {name for name in files if name.startswith("docs/")}
        self.assertEqual(public_docs, {
            "docs/USER_GUIDE.md", "docs/WINDOWS_ACCEPTANCE.md",
            "docs/RELEASE_NOTES_v0.3.1.md", "docs/RELEASE_NOTES_v0.3.2.md",
            "docs/RELEASE_NOTES_v" + release_metadata.VERSION + ".md",
        })
        internal = {"docs/REQUIREMENTS_v0.4.0_GA.md", "docs/REQUIREMENTS_v0.5.0.md",
                    "docs/REQUIREMENTS_v0.5.0-rc2.md", "docs/REVIEW_RULES.md"}
        self.assertTrue(internal.isdisjoint(files))
        # The exporter writes a new ZIP manifest from the exact current inputs;
        # a historical, repository-root manifest is never a build input.
        self.assertNotIn("SOURCE_MANIFEST.sha256", files)

    def test_real_export_zip_passes_release_validator_with_real_build_input_set(self):
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            self.skipTest("PowerShell is required for the actual source-export integration")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repository with spaces"
            inputs = release_metadata.source_snapshot()
            for name in inputs:
                destination = root / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, destination)
            result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(root / "scripts/export-source.ps1"), "-Python", sys.executable],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            source = root / "dist/PowerPlanManager-GitHub-source.zip"
            with zipfile.ZipFile(source) as bundle:
                self.assertEqual(set(inputs) | {"SOURCE_MANIFEST.sha256"}, set(bundle.namelist()))
                for name, digest in inputs.items():
                    self.assertEqual(digest, hashlib.sha256(bundle.read(name)).hexdigest(), name)

            # An integrity fixture is sufficient; this test does not claim an EXE build or launch.
            archive = root / "dist" / (release_check.ARCHIVE_NAME + ".zip")
            payload = {"PowerPlanManager.exe": b"release-validator fixture",
                       "BUILD-INFO.json": json.dumps({"version": release_check.VERSION,
                                                       "inputs": inputs}).encode("utf-8")}
            prefix = release_check.PRODUCT_NAME + "/"
            with zipfile.ZipFile(archive, "w") as bundle:
                for name, data in payload.items():
                    bundle.writestr(prefix + name, data)
                bundle.writestr(prefix + "SHA256.json", json.dumps({name: hashlib.sha256(data).hexdigest()
                                                                    for name, data in payload.items()}))
            checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
            archive.with_suffix(".zip.sha256").write_text(checksum + "  " + archive.name + "\n", encoding="ascii")
            report = release_check.validate_assets(archive, source)
            self.assertEqual(len(inputs), report["public_input_count"])


if __name__ == "__main__":
    unittest.main()
