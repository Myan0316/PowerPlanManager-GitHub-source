"""Real Ed25519 verification with ephemeral test keys; never enables production trust."""
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import support
from core.scheduling import cpu_catalog_store as store
from core.scheduling.cpu_architecture import classify_cpu_architecture
from core.scheduling.cpu_model_catalog import CATALOG_VERSION, lookup_cpu_model

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None


class NoConfiguredTrustTests(unittest.TestCase):
    def test_default_offline_state_does_not_touch_supplied_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            offline = store.CpuCatalogStore(path)
            catalog, revision = offline.load()
            self.assertEqual(catalog.version, CATALOG_VERSION)
            self.assertEqual(catalog.update_status, "update_source_not_configured")
            self.assertFalse(catalog.rollback_available)
            self.assertIsNone(revision)
            self.assertEqual(lookup_cpu_model("amd", "AMD Ryzen 7 4800H", catalog=catalog)["sku"], "Ryzen 7 4800H")
            for action in (lambda: offline.import_bundle(b"{}", expected_revision=0),
                           lambda: offline.rollback(expected_revision=0)):
                with self.assertRaisesRegex(store.CatalogError, "update_source_not_configured"):
                    action()
            self.assertFalse(path.exists())


@unittest.skipIf(Ed25519PrivateKey is None, "optional cryptography dependency not installed")
class SignedCatalogStoreTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.path = Path(self.workspace.name) / "catalog.json"
        self.signer = Ed25519PrivateKey.generate()
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        self.trust = store.CatalogTrust(self.signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
        self.catalog_store = store.CpuCatalogStore(self.path, trust=self.trust)

    def row(self, sku="Model A"):
        return {
            "vendor": "amd", "sku": sku, "aliases": ["amd " + sku.lower()],
            "instruction_set": "x86-64", "architecture": "Illustrative fixture",
            "physical_core_count": 4, "logical_processor_count": 8, "core_types": {},
            "l3_mib": 0, "spec_checked_on": "2026-12-27",
            "source_urls": ["https://www.amd.com/example-not-fetched"],
        }

    def bundle(self, sequence=1, rows=None, *, min_app="0.5.1-rc1", payload_text=None, signer=None):
        payload = (json.dumps({"models": rows or [self.row()]}, separators=(",", ":"))
                   if payload_text is None else payload_text)
        raw = payload.encode("utf-8")
        manifest = {"schema_version": 1, "release_sequence": sequence, "min_app_version": min_app,
                    "payload_bytes": len(raw), "payload_sha256": hashlib.sha256(raw).hexdigest()}
        signature = (signer or self.signer).sign(store._DOMAIN + store._canonical(manifest))
        return store._canonical({"manifest": manifest, "payload": payload,
                                 "signature": base64.b64encode(signature).decode("ascii")})

    def test_signed_extension_and_explicit_rollback_preserve_builtin_and_high_water(self):
        initial, revision = self.catalog_store.load()
        self.assertEqual(revision, 0)
        self.assertEqual(initial.update_status, "offline_ready")
        one, revision = self.catalog_store.import_bundle(self.bundle(1), expected_revision=revision)
        self.assertEqual((one.version, revision), ("signed-1", 1))
        self.assertEqual(lookup_cpu_model("amd", "AMD Model A", catalog=one)["sku"], "Model A")
        self.assertEqual(lookup_cpu_model("amd", "AMD Model A", catalog=one)["expected_partition"], None)
        self.assertEqual(lookup_cpu_model("amd", "AMD Ryzen 7 4800H", catalog=one)["sku"], "Ryzen 7 4800H")
        self.assertEqual(self.catalog_store.load(), (one, revision))
        two, revision = self.catalog_store.import_bundle(self.bundle(2, [self.row("Model B")]), expected_revision=revision)
        self.assertEqual((two.version, revision), ("signed-2", 2))
        rolled, revision = self.catalog_store.rollback(expected_revision=revision)
        self.assertEqual((rolled.version, revision, rolled.rollback_available), ("signed-1", 3, False))
        for action, reason in (
            (lambda: self.catalog_store.import_bundle(self.bundle(2), expected_revision=revision), "non_increasing_version"),
            (lambda: self.catalog_store.import_bundle(self.bundle(3), expected_revision=0), "stale_catalog_revision"),
            (lambda: self.catalog_store.rollback(expected_revision=revision), "no_verified_previous_version"),
        ):
            with self.assertRaisesRegex(store.CatalogError, reason):
                action()
        self.assertEqual(self.catalog_store.load(), (rolled, revision))

    def test_invalid_signature_digest_schema_or_version_never_replaces_active(self):
        self.catalog_store.import_bundle(self.bundle(), expected_revision=0)
        valid = self.path.read_bytes()
        candidate = json.loads(self.bundle(2))
        candidate["payload"] += " "
        wrong_digest = store._canonical(candidate)
        candidate = json.loads(self.bundle(2))
        candidate["manifest"]["schema_version"] = 2
        for data, reason in (
            (wrong_digest, "digest_mismatch"),
            (self.bundle(2, signer=Ed25519PrivateKey.generate()), "signature_invalid"),
            (store._canonical(candidate), "invalid_schema"),
            (self.bundle(2, min_app="0.5.1"), "app_version_incompatible"),
            (self.bundle(2, rows=[{**self.row(), "cpu_mask": [0, 1]}]), "invalid_schema"),
            (self.bundle(2, rows=[{**self.row(), "vendor": "other"}]), "unsupported_model_scope"),
            (self.bundle(2, rows=[{**self.row(), "instruction_set": "arm"}]), "unsupported_model_scope"),
            (self.bundle(2, rows=[{**self.row(), "physical_core_count": True}]), "invalid_schema"),
            (self.bundle(2, rows=[{**self.row(), "sku": "Ryzen 7 4800H"}]), "conflicting_model"),
            (self.bundle(2, rows=[{**self.row(), "aliases": ["AMD Ryzen 7 4800H"]}]), "conflicting_model"),
            (self.bundle(2, rows=[self.row(), self.row("Other") | {"aliases": ["amd model a"]}]), "conflicting_model"),
            (self.bundle(2, payload_text='{"models":[],"models":[]}'), "duplicate_json_key"),
            (b"x" * (store._MAX_BUNDLE + 1), "invalid_size"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(store.CatalogError, reason):
                    self.catalog_store.import_bundle(data, expected_revision=1)
                self.assertEqual(self.path.read_bytes(), valid)

    def test_atomic_switch_failure_and_invalid_stored_bundle_keep_safe_previous_fallback(self):
        self.catalog_store.import_bundle(self.bundle(), expected_revision=0)
        valid = self.path.read_bytes()
        with patch.object(store.os, "replace", side_effect=OSError("details")):
            with self.assertRaisesRegex(store.CatalogError, "catalog_store_write_failed"):
                self.catalog_store.import_bundle(self.bundle(2), expected_revision=1)
        self.assertEqual(self.path.read_bytes(), valid)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        corrupted = json.loads(valid)
        corrupted["active"]["manifest"]["release_sequence"] = 8
        self.path.write_bytes(store._canonical(corrupted))
        snapshot, revision = self.catalog_store.load()
        self.assertIsNone(revision)
        self.assertEqual(snapshot.version, CATALOG_VERSION)
        self.assertFalse(snapshot.rollback_available)
        self.assertNotEqual(snapshot.update_status, "offline_ready")
        with self.assertRaises(store.CatalogError):
            self.catalog_store.import_bundle(self.bundle(3), expected_revision=1)

    def test_catalog_version_changes_topology_snapshot_without_native_write(self):
        topology = {
            "status": "available", "reason": None, "physical_core_count": 1, "logical_processor_count": 1,
            "cores": [{"core_index": 0, "efficiency_class": 0,
                       "logical_processors": [{"group_id": 0, "processor_number": 0}]}],
        }
        base, _ = self.catalog_store.load()
        newer, _ = self.catalog_store.import_bundle(self.bundle(), expected_revision=0)
        old_layout = classify_cpu_architecture(topology, vendor="amd", brand="AMD Model A", catalog=base)
        new_layout = classify_cpu_architecture(topology, vendor="amd", brand="AMD Model A", catalog=newer)
        self.assertEqual(old_layout["model_specification"]["status"], "unknown_model")
        self.assertEqual(new_layout["model_specification"]["status"], "matched_specification")
        self.assertEqual(new_layout["catalog_version"], "signed-1")
        self.assertNotEqual(old_layout["snapshot_id"], new_layout["snapshot_id"])
        self.assertEqual(new_layout["layout_kind"], "uniform")
        self.assertEqual(new_layout["core_type"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
