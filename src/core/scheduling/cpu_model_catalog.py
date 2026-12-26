"""Small offline CPU specification catalog; it contains no logical CPU masks."""

from dataclasses import dataclass
import re
import unicodedata

CATALOG_VERSION = "builtin-2026-12-27.1"
_MIB = 1024 * 1024
_RENOIR_SLIDES = (
    "https://hc32.hotchips.org/assets/program/conference/day1/"
    "HotChips2020_Mobile_Processors_AMD_Renoir.pdf#page=6"
)
_AMD_DESKTOP = "https://www.amd.com/en/products/processors/desktops/ryzen/9000-series/"
_INTEL_SKU = "https://www.intel.com/content/www/us/en/products/sku/"
_ZEN5_CCD = "https://docs.amd.com/api/khub/documents/UIqhAbjRhgnzgzzdVU4pUw/content#page=8"
_ZEN5_X3D = (
    "https://www.amd.com/en/newsroom/press-releases/"
    "2024-10-31-the-gaming-legend-continues--amd-introduces-next-.html"
)


@dataclass(frozen=True)
class _Model:
    vendor: str
    sku: str
    aliases: tuple
    cores: int
    threads: int
    sources: tuple
    architecture: str
    core_types: tuple = ()
    l3_mib: int | None = None
    expected_partition: str | None = None
    partition_cache_mib: tuple = ()
    has_3d_vcache: bool = False
    instruction_set: str = "x86-64"
    spec_checked_on: str = "2026-12-27"


_MODELS = (
    _Model(
        "amd", "Ryzen 7 4800H",
        ("amd ryzen 7 4800h", "amd ryzen 7 4800h with radeon graphics",
         "amd ryzen 7 4800h 8-core processor"),
        8, 16,
        ("https://www.amd.com/en/support/downloads/drivers.html/processors/ryzen/"
         "ryzen-4000-series/amd-ryzen-7-4800h.html", _RENOIR_SLIDES),
        "Zen 2 (Renoir)", l3_mib=8, expected_partition="ccx", partition_cache_mib=(4, 4),
    ),
    _Model(
        "amd", "Ryzen 9 9950X",
        ("amd ryzen 9 9950x", "amd ryzen 9 9950x 16-core processor"),
        16, 32, (_AMD_DESKTOP + "amd-ryzen-9-9950x.html", _ZEN5_CCD),
        "Zen 5 (Granite Ridge)", l3_mib=64, expected_partition="ccd", partition_cache_mib=(32, 32),
    ),
    _Model(
        "amd", "Ryzen 9 9950X3D",
        ("amd ryzen 9 9950x3d", "amd ryzen 9 9950x3d 16-core processor"),
        16, 32, (_AMD_DESKTOP + "amd-ryzen-9-9950x3d.html", _ZEN5_CCD, _ZEN5_X3D),
        "Zen 5 (Granite Ridge)", l3_mib=128, expected_partition="ccd", partition_cache_mib=(32, 96), has_3d_vcache=True,
    ),
    _Model(
        "intel", "Core i7-12700H",
        ("intel core i7-12700h", "12th gen intel core i7-12700h"),
        14, 20,
        (_INTEL_SKU + "132228/intel-core-i712700h-processor-24m-cache-up-to-4-70-ghz/specifications.html",),
        "Alder Lake", core_types=(("p", 6), ("e", 8)), l3_mib=24,
    ),
    _Model(
        "intel", "Core Ultra 7 155H",
        ("intel core ultra 7 155h", "intel core ultra 7 processor 155h"),
        16, 22,
        (_INTEL_SKU + "236847/intel-core-ultra-7-processor-155h-24m-cache-up-to-4-80-ghz/specifications.html",),
        "Meteor Lake", core_types=(("p", 6), ("e", 8), ("lp_e", 2)), l3_mib=24,
    ),
    _Model(
        "intel", "Core Ultra 7 258V",
        ("intel core ultra 7 258v", "intel core ultra 7 processor 258v"),
        8, 8,
        (_INTEL_SKU + "240957/intel-core-ultra-7-processor-258v-12m-cache-up-to-4-80-ghz/specifications.html",),
        "Lunar Lake", core_types=(("p", 4), ("lp_e", 4)), l3_mib=12,
    ),
)
@dataclass(frozen=True)
class CatalogSnapshot:
    version: str = CATALOG_VERSION
    models: tuple = _MODELS
    update_status: str = "update_source_not_configured"
    rollback_available: bool = False


def normalize_brand(brand):
    normalized = unicodedata.normalize("NFKC", brand.replace("™", " ").replace("®", " ")).casefold()
    return " ".join(re.sub(r"\((?:r|tm)\)", " ", normalized).split())


def lookup_cpu_model(vendor, brand, *, catalog=None):
    """Return model specifications only on a full vendor + brand alias match."""
    if vendor not in ("intel", "amd"):
        return {"status": "outside_scope" if vendor == "other" else "unknown_vendor"}
    normalized = normalize_brand(brand)
    models = (catalog or CatalogSnapshot()).models
    model = next((m for m in models if m.vendor == vendor and normalized in m.aliases), None)
    if model is None:
        return {"status": "unknown_model" if normalized else "identity_unavailable"}
    return {
        "status": "matched_specification",
        "sku": model.sku,
        "architecture": model.architecture,
        "source_urls": list(model.sources),
        "spec_checked_on": model.spec_checked_on,
        "instruction_set": model.instruction_set,
        "physical_core_count": model.cores,
        "logical_processor_count": model.threads,
        "core_types": dict(model.core_types),
        "l3_cache_bytes": model.l3_mib * _MIB,
        "expected_partition": model.expected_partition,
        # Expected capacities are a multiset (not a mapping or a CPU mask).
        "expected_partition_cache_bytes": [size * _MIB for size in model.partition_cache_mib],
        "has_3d_vcache": model.has_3d_vcache,
    }
