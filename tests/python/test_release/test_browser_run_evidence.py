"""A download report from another GitHub run cannot satisfy this run's gate."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

WINDOWS_TESTS = Path(__file__).resolve().parents[2] / "windows"
with patch.object(sys, "path", [str(WINDOWS_TESTS), *sys.path]):
    from distribution_cases import distribution_acceptance as distribution

EXTRACTION = "real_browser_download_and_shell_extraction"
STARTUP = "real_browser_package_startup"


class BrowserRunEvidenceTests(unittest.TestCase):
    def exercise(self, source, environment, status="PASS"):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            archive = directory / "portable.zip"
            archive.write_bytes(b"test fixture")
            download = directory / "browser.zip"
            download.write_bytes(b"outer fixture")
            source_json = directory / "browser-download.json"
            data = {"status": status, "run_id": source, "browser_download": True,
                    "real_internet_source": True, "zone_id": 3, "downloaded_file": download.name,
                    "artifact_sha256": distribution.sha(download.read_bytes())}
            source_json.write_text(json.dumps(data), encoding="utf-8")
            report = {"checks": {}}
            with patch.dict(os.environ, environment, clear=True), \
                 patch.object(distribution, "zone", return_value={"zone_id": 3}), \
                 patch.object(distribution, "shell_extract", side_effect=RuntimeError("extract sentinel")) as extract:
                distribution.browser_chain(report, archive, source_json, None, directory,
                                           None, None, None, None)
            return report["checks"], extract.call_count

    def test_stale_missing_or_invalid_run_is_blocked_before_extraction(self):
        for run, env in ((101, {"GITHUB_RUN_ID": "202"}), (None, {"GITHUB_RUN_ID": "202"}),
                         ("202", {"GITHUB_RUN_ID": "202"}), (202, {})):
            with self.subTest(run=run, environment=env):
                checks, extracted = self.exercise(run, {"GITHUB_ACTIONS": "true", **env})
                self.assertEqual(extracted, 0)
                self.assertEqual(checks[EXTRACTION]["status"], "BLOCKED")
                self.assertIn("this GitHub Actions run", checks[EXTRACTION]["error"])
                self.assertEqual(checks[STARTUP]["status"], "BLOCKED")

    def test_matching_run_and_local_capture_proceed_to_extraction(self):
        for run, env in ((202, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "202"}), (None, {})):
            with self.subTest(run=run, environment=env):
                checks, extracted = self.exercise(run, env)
                self.assertEqual(extracted, 1)
                self.assertEqual(checks[EXTRACTION]["error"], "extract sentinel")

    def test_current_report_can_still_fail_an_integrity_check(self):
        checks, extracted = self.exercise(202, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "202"},
                                          status="FAILED")
        self.assertEqual(extracted, 0)
        self.assertEqual(checks[EXTRACTION]["status"], "FAILED")
        self.assertIn("evidence-integrity", checks[EXTRACTION]["error"])


if __name__ == "__main__":
    unittest.main()
