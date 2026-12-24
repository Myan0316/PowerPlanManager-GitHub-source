"""Static affinity-launcher recipe checks. These do not certify a Windows package."""

import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support  # noqa: F401
from desktop.scheduling import local_initial_affinity_host as host

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("check_affinity_static", ROOT / "scripts/check-affinity-static.py")
proof = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proof)


class AffinityStaticRecipeTests(unittest.TestCase):
    def test_snapshot_captures_only_fixed_host_with_hard_off_gates(self):
        source = proof._snapshot(ROOT / "src")
        self.assertEqual(set(source), set(proof.REAL_INPUTS))
        self.assertNotIn("main.py", source)
        self.assertNotIn("query_cli.py", source)
        self.assertEqual(proof.DISABLED_EXIT, host._DISABLED_EXIT)
        for input_file, gate in proof.GATES.items():
            proof._must_false(source[input_file], gate)

    def test_enabled_duplicate_or_nonliteral_gate_rejected(self):
        for source in (b"flag = True", b"flag = 0", b"flag: bool = False",
                       b"flag = False\nif False:\n flag=True", b"flag = False\nflag = False",
                       b"flag = False\ndel flag", b"other = False", b"flag = bool(0)"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                proof._must_false(source, "flag")

    def test_fixed_entry_cannot_accept_coordinates_target_paths_or_old_host(self):
        raw = (ROOT / "src" / "affinity_launcher.py").read_bytes()
        proof._fixed_entry(raw)
        for bad in (raw.replace(b"SystemExit(main())", b"SystemExit(main(2))"),
                    raw.replace(b"SystemExit(main())", b"SystemExit(main(input()))"),
                    raw.replace(b"local_initial_affinity_host", b"local_initial_affinity_win")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                proof._fixed_entry(bad)

    def test_static_scan_rejects_known_launcher_references_in_other_product_entries(self):
        proof._check_known_routes(ROOT / "src")
        for link in (
                "import affinity_launcher",
                "from desktop.scheduling.local_initial_affinity_host import main",
                "from desktop import local_initial_affinity_win",
                "from desktop.scheduling.local_initial_affinity_win import _bind_kernel",
                "from desktop import local_initial_affinity_selector",
                'launch = import_module("desktop.scheduling.local_initial_affinity_host")',
                "def run_local_initial_affinity_once(): pass",
                'filename = "PowerPlanManager-InitialAffinity.exe"'):
            with self.subTest(link=link), tempfile.TemporaryDirectory() as sandbox:
                src = Path(sandbox)
                (src / "main.py").write_text(link, encoding="utf-8")
                with self.assertRaises(ValueError):
                    proof._check_known_routes(src)

    def test_namespaced_privileges_must_be_explicit_and_unambiguous(self):
        proof._validate_xml(proof.MANIFEST)
        for raw in (
            proof.MANIFEST.replace(b"asInvoker", b"highestAvailable"),
            proof.MANIFEST.replace(b"asInvoker", b"requireAdministrator"),
            proof.MANIFEST.replace(b'uiAccess="false"', b'uiAccess="true"'),
            proof.MANIFEST.replace(b' uiAccess="false"', b""),
            proof.MANIFEST.replace(b"<requestedExecutionLevel", b'<requestedExecutionLevel xmlns=""'),
            proof.MANIFEST.replace(b"</requestedPrivileges>", b'<requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges>'),
            proof.MANIFEST.replace(b"</assembly>", b'<requestedExecutionLevel uiAccess="true"/></assembly>'),
            b"<manifest malformed",
        ):
            with self.subTest(raw=raw[-100:]), self.assertRaises(ValueError):
                proof._validate_xml(raw)

    def test_script_has_no_native_build_execution_or_worktree_helper_imports(self):
        tree = ast.parse(Path(SPEC.origin).read_bytes())
        imported = {name.name for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
        imported.update(node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
        self.assertTrue(imported.isdisjoint({"subprocess", "ctypes", "pefile", "pyinstaller", "dev_environment"}))
        self.assertNotIn("WinDLL", {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)})
        self.assertFalse(hasattr(proof, "build"))
        self.assertFalse(hasattr(proof, "_disabled_proof"))
        for platform in ("win32", "linux"):
            with patch.object(proof.sys, "platform", platform):
                data = proof.static_review()
            self.assertEqual(data["scope"], "static_recipe_only")
            self.assertIn("blocked", data["native_build_and_execution"])
            self.assertFalse(data["publisher_verified"])
            self.assertFalse(data["ordinary_user_positive_acceptance"])
            self.assertEqual(data["expected_exit_codes_not_observed"],
                             {"no_arguments": 78, "unexpected_argument": 78})
            self.assertNotIn("artifact_sha256", data)

    def test_cli_performs_only_static_reading_and_rejects_build_or_enable(self):
        script = ROOT / "scripts/check-affinity-static.py"
        for flag in ("--build", "--enable", "--run"):
            rejected = subprocess.run([sys.executable, str(script), flag], capture_output=True, timeout=20)
            self.assertEqual(rejected.returncode, 2)
        current = subprocess.run([sys.executable, str(script)], capture_output=True, timeout=20)
        self.assertEqual(current.returncode, 0)
        self.assertEqual(json.loads(current.stdout)["scope"], "static_recipe_only")


if __name__ == "__main__":
    unittest.main()
