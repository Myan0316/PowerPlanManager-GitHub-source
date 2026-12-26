"""The desktop exposes a shared, read-only catalog status and preview source."""

import ctypes
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import support
from core.common import app_settings
from core.scheduling.cpu_catalog_store import CpuCatalogStore
from core.scheduling.cpu_model_catalog import CATALOG_VERSION
from core.scheduling import cpu_architecture as architecture, cpu_set_map
from test_scheduling import test_cpu_catalog_store as signed_fixtures
from test_scheduling.test_cpu_architecture import _fixture, _cpu_set

if not hasattr(ctypes, "WinDLL"):
    raise unittest.SkipTest("Requires Windows bindings or the mocked-Windows runner.")

from desktop.app.api import PlanApi


class DesktopCatalogStatusTests(unittest.TestCase):
    def test_unconfigured_desktop_exposes_truthful_disabled_operations_without_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            api = object.__new__(PlanApi)
            api._cpu_catalog_store = CpuCatalogStore(path)
            with patch("core.scheduling.cpu_catalog_store._read_bounded",
                       side_effect=AssertionError("unconfigured catalog must not read disk")):
                status = api.get_cpu_catalog_status()
            self.assertEqual(status, {
                "schema_version": 1, "builtin_version": CATALOG_VERSION,
                "active_version": CATALOG_VERSION, "active_source": "builtin",
                "status": "update_source_not_configured", "update_source_status": "update_source_not_configured",
                "last_check_at_ms": None, "rollback_available": False,
                "operations": {action: {"enabled": False, "reason": "update_source_not_configured"}
                               for action in ("check_update", "import_offline", "rollback")},
            })
            self.assertFalse(path.exists())
            with self.assertRaises(TypeError):
                api.get_cpu_catalog_status("unexpected")

    @unittest.skipIf(signed_fixtures.Ed25519PrivateKey is None, "optional cryptography dependency not installed")
    def test_native_injected_catalog_shared_by_status_public_layout_and_preview(self):
        # Ephemeral signed catalog fixture lives solely in a temporary test directory.
        fixture = signed_fixtures.SignedCatalogStoreTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        store = fixture.catalog_store
        store.import_bundle(fixture.bundle(1), expected_revision=0)
        raw = _fixture((0, (0,), 0))
        data = _cpu_set(99, 0, 0)
        with patch.object(app_settings, "read_settings", return_value=deepcopy(app_settings.DEFAULT)), \
             patch.object(PlanApi, "_check_rule_startup", return_value=True), \
             patch.object(architecture, "_read_windows_records", return_value=raw), \
             patch.object(architecture, "read_cpu_identity", return_value=("amd", "AMD Model A")), \
             patch.object(cpu_set_map, "_windows_reader", return_value=lambda: data):
            api = PlanApi(catalog_store=store)
            status = api.get_cpu_catalog_status()
            exposed = api.get_cpu_architecture()
            preview, _ = api._process_preview_bridge._read_architecture()
            self.assertEqual(exposed, preview)
            self.assertEqual(exposed["catalog_version"], status["active_version"])
            self.assertEqual(exposed["model_specification"]["sku"], "Model A")
            self.assertEqual(status["active_version"], "signed-1")
            self.assertEqual(status["active_source"], "signed_offline")
            self.assertEqual(status["status"], "offline_ready")
            self.assertIsNone(status["last_check_at_ms"])
            self.assertTrue(status["rollback_available"])
            self.assertTrue(all(not operation["enabled"] for operation in status["operations"].values()))
            # An offline store revision changes the shared snapshot identity;
            # the stale preview cannot be reused on the new model catalog.
            store.import_bundle(fixture.bundle(2, [fixture.row("Model B")]), expected_revision=1)
            newer = api.get_cpu_architecture()
            coupled, _ = api._process_preview_bridge._read_architecture()
            self.assertEqual(newer, coupled)
            self.assertEqual(newer["catalog_version"], "signed-2")
            self.assertNotEqual(newer["snapshot_id"], exposed["snapshot_id"])
            self.assertEqual(api.get_cpu_catalog_status()["active_version"], "signed-2")
