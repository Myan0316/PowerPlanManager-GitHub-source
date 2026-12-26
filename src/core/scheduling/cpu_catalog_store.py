"""Local CPU specification catalog verification and atomic switch foundation.

No production source URL or trusted key has been configured. The default
object never reads or mutates persisted state. Signed bundles add model
specifications only; no received data grants native scheduling authority.
"""
from dataclasses import dataclass
from datetime import date
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from urllib.parse import urlsplit

from core.common.version import VERSION
from core.scheduling.cpu_model_catalog import CatalogSnapshot, _Model, _MODELS, normalize_brand

_MAX_PAYLOAD = 256 * 1024
_MAX_BUNDLE = 6 * _MAX_PAYLOAD + 4096  # JSON escapes of the embedded UTF-8 payload
_MAX_STATE = 2 * _MAX_BUNDLE + 4096
_MAX_MODELS = 128
_SCHEMA = 1
_MAX_SEQUENCE = 2**31 - 1
_DOMAIN = b"PowerPlanManager CPU specification catalog v1\x00"


class CatalogError(ValueError):
    """Stable non-sensitive failure code."""


@dataclass(frozen=True)
class CatalogTrust:
    """Trusted deployment configuration, never supplied from an imported bundle."""

    public_key: bytes

    def __post_init__(self):
        if type(self.public_key) is not bytes or len(self.public_key) != 32:
            raise CatalogError("invalid_trusted_key")


@dataclass(frozen=True)
class _VerifiedBundle:
    sequence: int
    models: tuple
    raw: dict


def _fail(reason):
    raise CatalogError(reason)


def _exact(value, keys):
    if type(value) is not dict or value.keys() != set(keys):
        _fail("invalid_schema")
    return value


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        _fail("invalid_schema")
    return value


def _text(value, maximum):
    if (type(value) is not str or not 1 <= len(value) <= maximum
            or any(ord(c) < 0x20 or 0x7f <= ord(c) < 0xa0 for c in value)
            or value != value.strip()):
        _fail("invalid_schema")
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate_json_key")
        result[key] = value
    return result


def _json(data, limit):
    if type(data) is not bytes or not 0 < len(data) <= limit:
        _fail("invalid_size")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=lambda _: _fail("invalid_schema"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise CatalogError("invalid_json") from error
    except ValueError as error:
        if isinstance(error, CatalogError):
            raise
        raise CatalogError("invalid_json") from error


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def _app_version(value):
    # Exact project version format, including its documented rc releases.
    if type(value) is not str or len(value) > 40:
        _fail("invalid_app_version")
    matched = re.fullmatch(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-rc([1-9][0-9]{0,5}))?", value)
    if not matched:
        _fail("invalid_app_version")
    a, b, c, rc = matched.groups()
    return int(a), int(b), int(c), 0 if rc else 1, int(rc or 0)


def _verifier(trust):
    if trust is None:
        _fail("update_source_not_configured")
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as error:
        raise CatalogError("verifier_unavailable") from error
    try:
        return Ed25519PublicKey.from_public_bytes(trust.public_key), InvalidSignature, UnsupportedAlgorithm
    except (ValueError, UnsupportedAlgorithm) as error:
        raise CatalogError("verifier_unavailable") from error


def _verify_signature(trust, signature, manifest):
    key, InvalidSignature, UnsupportedAlgorithm = _verifier(trust)
    try:
        key.verify(signature, _DOMAIN + _canonical(manifest))
    except InvalidSignature as error:
        raise CatalogError("signature_invalid") from error
    except (ValueError, UnsupportedAlgorithm) as error:
        raise CatalogError("verifier_unavailable") from error


def _source_url(value, vendor):
    value = _text(value, 512)
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if (parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or not parsed.path):
            _fail("invalid_source")
    except ValueError as error:
        raise CatalogError("invalid_source") from error
    official = vendor + ".com"
    if host != official and not host.endswith("." + official):
        _fail("invalid_source")
    return value


def _models(payload):
    root = _exact(payload, ("models",))
    rows = root["models"]
    if type(rows) is not list or not 1 <= len(rows) <= _MAX_MODELS:
        _fail("invalid_model_count")
    known_skus = {(m.vendor, normalize_brand(m.sku)) for m in _MODELS}
    aliases = {(m.vendor, alias) for m in _MODELS for alias in m.aliases}
    models = []
    for raw in rows:
        row = _exact(raw, ("vendor", "sku", "aliases", "instruction_set", "architecture",
                           "physical_core_count", "logical_processor_count", "core_types",
                           "l3_mib", "spec_checked_on", "source_urls"))
        vendor, instruction_set = row["vendor"], row["instruction_set"]
        if vendor not in ("amd", "intel") or instruction_set not in ("x86", "x86-64"):
            _fail("unsupported_model_scope")
        sku = _text(row["sku"], 80)
        architecture = _text(row["architecture"], 64)
        if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .+()/\-]{0,79}", item)
                   for item in (sku, architecture)):
            _fail("invalid_schema")
        sku_key = (vendor, normalize_brand(sku))
        if sku_key in known_skus:
            _fail("conflicting_model")
        known_skus.add(sku_key)
        names = row["aliases"]
        if type(names) is not list or not 1 <= len(names) <= 8:
            _fail("invalid_model_aliases")
        normalized = []
        for name in names:
            name = normalize_brand(_text(name, 128))
            if not re.fullmatch(r"[a-z0-9][a-z0-9 .+()/\-]{1,127}", name):
                _fail("invalid_model_aliases")
            key = vendor, name
            if key in aliases:
                _fail("conflicting_model")
            aliases.add(key)
            normalized.append(name)
        cores = _int(row["physical_core_count"], 1, 512)
        threads = _int(row["logical_processor_count"], cores, cores * 2)
        types = row["core_types"]
        if type(types) is not dict or not set(types) <= {"p", "e", "lp_e"} or (vendor == "amd" and types):
            _fail("invalid_core_types")
        if types and sum(_int(n, 1, cores) for n in types.values()) != cores:
            _fail("invalid_core_types")
        size = _int(row["l3_mib"], 0, 4096)
        when = _text(row["spec_checked_on"], 10)
        try:
            if date.fromisoformat(when).isoformat() != when:
                _fail("invalid_spec_date")
        except ValueError as error:
            raise CatalogError("invalid_spec_date") from error
        sources = row["source_urls"]
        if type(sources) is not list or not 1 <= len(sources) <= 4:
            _fail("invalid_source")
        urls = tuple(_source_url(url, vendor) for url in sources)
        if len(set(urls)) != len(urls):
            _fail("invalid_source")
        # External specifications intentionally cannot supply partitions, CPU
        # coordinates, mappings, scripts or executable data. Actual CPUID
        # evidence must be available before expanding the built-in rules.
        models.append(_Model(vendor, sku, tuple(normalized), cores, threads, urls,
                             architecture, core_types=tuple(sorted(types.items())),
                             l3_mib=size, instruction_set=instruction_set, spec_checked_on=when))
    return tuple(models)


def _verify_bundle(raw, trust, app_version):
    if trust is None:
        _fail("update_source_not_configured")
    bundle = _exact(raw, ("manifest", "payload", "signature"))
    manifest = _exact(bundle["manifest"], ("schema_version", "release_sequence", "min_app_version",
                                          "payload_bytes", "payload_sha256"))
    _int(manifest["schema_version"], _SCHEMA, _SCHEMA)
    sequence = _int(manifest["release_sequence"], 1, _MAX_SEQUENCE)
    if _app_version(app_version) < _app_version(manifest["min_app_version"]):
        _fail("app_version_incompatible")
    expected_length = _int(manifest["payload_bytes"], 1, _MAX_PAYLOAD)
    digest = manifest["payload_sha256"]
    if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
        _fail("invalid_digest")
    try:
        payload = bundle["payload"].encode("utf-8") if type(bundle["payload"]) is str else b""
    except UnicodeError as error:
        raise CatalogError("invalid_payload") from error
    if len(payload) != expected_length or hashlib.sha256(payload).hexdigest() != digest:
        _fail("digest_mismatch")
    encoded = bundle["signature"]
    if type(encoded) is not str or len(encoded) != 88:
        _fail("signature_invalid")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise CatalogError("signature_invalid") from error
    if len(signature) != 64:
        _fail("signature_invalid")
    _verify_signature(trust, signature, manifest)
    models = _models(_json(payload, _MAX_PAYLOAD))
    return _VerifiedBundle(sequence, models, bundle)


def _read_bounded(path):
    with path.open("rb") as stream:
        return _json(stream.read(_MAX_STATE + 1), _MAX_STATE)


def _atomic_write(path, data):
    encoded = _canonical(data)
    if len(encoded) > _MAX_STATE:
        _fail("invalid_size")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".cpu-catalog-", suffix=".tmp", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class CpuCatalogStore:
    """A single writer's local verified state, with compare-and-update revision.

    Production may only configure trust from code/release configuration.
    Nothing imports automatically, contacts a URL, or installs dependencies.
    The local high-water mark is cooperative; it isn't tamper-proof storage.
    """

    def __init__(self, path=None, *, trust=None, app_version=VERSION):
        if trust is not None and (not isinstance(trust, CatalogTrust) or path is None):
            _fail("invalid_trust_configuration")
        self.path = Path(path) if path is not None else None
        self.trust = trust
        self.app_version = app_version
        self._lock = threading.RLock()

    def _state(self):
        try:
            raw = _read_bounded(self.path)
        except FileNotFoundError:
            return None, None, False, 0, 0
        row = _exact(raw, ("schema_version", "active", "previous", "has_previous", "highest_sequence", "revision"))
        _int(row["schema_version"], _SCHEMA, _SCHEMA)
        highest = _int(row["highest_sequence"], 0, _MAX_SEQUENCE)
        revision = _int(row["revision"], 1, _MAX_SEQUENCE)
        if type(row["has_previous"]) is not bool or (not row["has_previous"] and row["previous"] is not None):
            _fail("invalid_store_state")
        active = _verify_bundle(row["active"], self.trust, self.app_version) if row["active"] is not None else None
        previous = _verify_bundle(row["previous"], self.trust, self.app_version) if row["previous"] is not None else None
        if (any(item.sequence > highest for item in (active, previous) if item is not None)
                or (row["has_previous"] and (active is None or (previous and previous.sequence >= active.sequence)))):
            _fail("invalid_store_state")
        return active, previous, row["has_previous"], highest, revision

    @staticmethod
    def _snapshot(active, rollback):
        return CatalogSnapshot(
            version=f"signed-{active.sequence}" if active else CatalogSnapshot().version,
            models=_MODELS + active.models if active else _MODELS,
            update_status="offline_ready",
            rollback_available=rollback,
        )

    @staticmethod
    def _state_document(active, previous, has_previous, highest, revision):
        return {"schema_version": _SCHEMA, "active": active.raw if active else None,
                "previous": previous.raw if previous else None, "has_previous": has_previous,
                "highest_sequence": highest, "revision": revision}

    def load(self):
        """Return a usable catalog and revision even if trusted state cannot load."""
        if self.trust is None:
            return CatalogSnapshot(), None
        with self._lock:
            try:
                _verifier(self.trust)
                active, _, rollback, _, revision = self._state()
                return self._snapshot(active, rollback), revision
            except CatalogError as error:
                return CatalogSnapshot(update_status=str(error)), None
            except OSError:
                return CatalogSnapshot(update_status="catalog_store_unavailable"), None

    def import_bundle(self, data, *, expected_revision):
        if self.trust is None:
            _fail("update_source_not_configured")
        candidate = _verify_bundle(_json(data, _MAX_BUNDLE), self.trust, self.app_version)
        with self._lock:
            active, _, _, highest, revision = self._state()
            if type(expected_revision) is not int or expected_revision != revision:
                _fail("stale_catalog_revision")
            if candidate.sequence <= highest:
                _fail("non_increasing_version")
            next_revision = _int(revision + 1, 1, _MAX_SEQUENCE)
            try:
                _atomic_write(self.path, self._state_document(candidate, active, True, candidate.sequence, next_revision))
            except OSError as error:
                raise CatalogError("catalog_store_write_failed") from error
            return self._snapshot(candidate, True), next_revision

    def rollback(self, *, expected_revision):
        if self.trust is None:
            _fail("update_source_not_configured")
        with self._lock:
            _, previous, has_previous, highest, revision = self._state()
            if type(expected_revision) is not int or expected_revision != revision:
                _fail("stale_catalog_revision")
            if not has_previous:
                _fail("no_verified_previous_version")
            next_revision = _int(revision + 1, 1, _MAX_SEQUENCE)
            try:
                _atomic_write(self.path, self._state_document(previous, None, False, highest, next_revision))
            except OSError as error:
                raise CatalogError("catalog_store_write_failed") from error
            return self._snapshot(previous, False), next_revision
