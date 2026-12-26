"""Read-only processor layout backed by one validated Windows topology snapshot."""

import hashlib
import json
import os
import struct

from core.scheduling import cpu_set_map
from core.scheduling.cpu_model_catalog import CatalogSnapshot, lookup_cpu_model
from core.scheduling.cpu_topology import (
    SOURCE, _MAX_BUFFER, _Unavailable, _processor_numbers, _read_windows_records, get_cpu_topology,
)

_RELATION_CACHE = 2
_RELATION_PACKAGE = 3
_RELATION_DIE = 5
_GROUP_AFFINITY_BYTES = 16
_MIB = 1024 * 1024


def read_cpu_identity():
    """Read Windows CPU vendor and brand; this is not per-core type evidence."""
    vendor = "unknown"
    brand = ""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                raw_vendor, _ = winreg.QueryValueEx(key, "VendorIdentifier")
                raw_brand, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                brand = str(raw_brand or "").strip()
                v = str(raw_vendor or "").strip().lower()
                vendor = {"genuineintel": "intel", "authenticamd": "amd"}.get(
                    v, "other" if v else "unknown",
                )
        except OSError:
            pass
    return vendor, brand


def _affinity_coordinates(data, start, count):
    groups = set()
    coordinates = []
    for i in range(count):
        mask, group_id = struct.unpack_from("<QH", data, start + _GROUP_AFFINITY_BYTES * i)
        if not mask or group_id in groups:
            raise ValueError("Empty or duplicate group affinity.")
        groups.add(group_id)
        coordinates.extend((group_id, number) for number in _processor_numbers(mask))
    return tuple(sorted(coordinates))


def _read_relationships(data):
    """Read optional affinity relationships; malformed kinds never yield partial masks.

    x64 SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX:
    CACHE_RELATIONSHIP affinity array begins at +40, PROCESSOR_RELATIONSHIP
    affinity array at +32 (both include the 8-byte relationship header).
    https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-cache_relationship
    https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-processor_relationship
    """
    relations = {"package": [], "die": [], "l3_cache": []}
    invalid = dict.fromkeys(relations)
    if type(data) is not bytes or not 8 <= len(data) <= _MAX_BUFFER:
        return invalid
    offset = 0
    while offset < len(data):
        if len(data) - offset < 8:
            return invalid
        kind, size = struct.unpack_from("<II", data, offset)
        if not 8 <= size <= len(data) - offset:
            return invalid
        if kind == _RELATION_CACHE:
            name = "l3_cache"
            if size < 9:
                relations[name] = None
            elif data[offset + 8] == 3 and relations[name] is not None:
                if size < 56:
                    relations[name] = None
                else:
                    cache_bytes, cache_type = struct.unpack_from("<II", data, offset + 12)
                    count = struct.unpack_from("<H", data, offset + 38)[0]
                    # The older single GroupMask ABI used these two bytes as
                    # reserved. Accept 0 only for that exact single-mask layout.
                    if count == 0 and size == 56:
                        count = 1
                    if not cache_bytes or cache_type != 0 or size != 40 + _GROUP_AFFINITY_BYTES * count:
                        relations[name] = None
                    else:
                        try:
                            coordinates = _affinity_coordinates(data, offset + 40, count)
                        except ValueError:
                            relations[name] = None
                        else:
                            relations[name].append((coordinates, cache_bytes))
        elif kind in (_RELATION_PACKAGE, _RELATION_DIE):
            name = "package" if kind == _RELATION_PACKAGE else "die"
            if relations[name] is not None:
                count = struct.unpack_from("<H", data, offset + 30)[0] if size >= 32 else 0
                if not count or size != 32 + _GROUP_AFFINITY_BYTES * count:
                    relations[name] = None
                else:
                    try:
                        coordinates = _affinity_coordinates(data, offset + 32, count)
                    except ValueError:
                        relations[name] = None
                    else:
                        relations[name].append((coordinates, None))
        offset += size
    return {name: None if rows is None else sorted(rows) for name, rows in relations.items()}


def parse_l3_cache_domains(data):
    """Return verified record shapes [(group-qualified coordinates, byte count)]."""
    return _read_relationships(data)["l3_cache"] or []


def _coordinate_dicts(coords):
    return [{"group_id": group, "processor_number": number} for group, number in coords]


def _snapshot_cores(topology):
    """Project the existing validated core parser's coordinates without flattening groups."""
    cores = []
    occupied = set()
    indices = set()
    for core in topology["cores"]:
        coords = tuple(sorted((p["group_id"], p["processor_number"]) for p in core["logical_processors"]))
        index = core["core_index"]
        if (not coords or len(set(coords)) != len(coords) or occupied.intersection(coords)
                or index in indices or len({group for group, _ in coords}) != 1):
            raise ValueError("Ambiguous core identity.")
        occupied.update(coords)
        indices.add(index)
        cores.append((coords, index, core["efficiency_class"]))
    if (not cores or len(occupied) != topology["logical_processor_count"]
            or len(cores) != topology["physical_core_count"]):
        raise ValueError("Core coverage does not match reported logical inventory.")
    return sorted(cores), occupied


def _verify_partition(records, active, core_by_processor):
    if records is None:
        return "conflict", "invalid_relationship", []
    if not records:
        return "unknown", "not_reported", []
    assigned = set()
    domains = []
    for coords, cache_bytes in records:
        members = set(coords)
        if (not members or len(members) != len(coords) or not members <= active
                or assigned.intersection(members)
                or any(not core_by_processor[coord] <= members for coord in members)):
            return "conflict", "ambiguous_core_membership", []
        assigned.update(members)
        domains.append((tuple(sorted(members)), cache_bytes))
    if assigned != active:
        return "partial", "incomplete_coverage", []
    return "confirmed", None, sorted(domains)


def _crosses_confirmed_parent(children, parents):
    """Only compare complete native inventories; unknown parents imply no boundary."""
    child_status, _, child_domains = children
    parent_status, _, parent_domains = parents
    if child_status != "confirmed" or parent_status != "confirmed":
        return False
    parent_sets = [set(coords) for coords, _ in parent_domains]
    return any(not any(set(coords) <= parent for parent in parent_sets) for coords, _ in child_domains)


def _section_id(kind, coords):
    # A display key, never an actual die number or writable identifier.
    group, number = min(coords)
    return f"{kind}:{group}:{number}"


def _section_memberships(kind, status, reason, domains, *, evidence=None):
    return {
        "status": status,
        "reason": reason,
        "sections": [
            {
                "id": _section_id(kind, coords),
                "partition_kind": kind,
                "logical_processors": _coordinate_dicts(coords),
                "cache_bytes": cache_bytes,
                "evidence": evidence or [SOURCE],
                "status": "confirmed",
            }
            for coords, cache_bytes in domains
        ],
    }


def _confirmed_amd_kind(model, native, cores, active):
    """A model match is necessary, not sufficient, to name CCX or CCD."""
    kind = model.get("expected_partition")
    if (kind is None or len(cores) != model["physical_core_count"]
            or len(active) != model["logical_processor_count"]
            or any(len(coords) != 2 for coords, _, _ in cores)):
        return None
    package_status, _, packages = native["package"]
    die_status, _, dies = native["die"]
    l3_status, _, l3 = native["l3_cache"]
    if (package_status != "confirmed" or len(packages) != 1 or l3_status != "confirmed"
            or len(l3) != 2
            or sorted(size for _, size in l3) != sorted(model["expected_partition_cache_bytes"])):
        return None
    if (kind == "ccx" and all(len(coords) == 8 and size == 4 * _MIB for coords, size in l3)
            and (die_status == "unknown" or (die_status == "confirmed" and len(dies) == 1))):
        # AMD's Renoir evidence ties each 4 MiB L3 to one 4C/8T CCX in a
        # monolithic die. No substitute from other SKUs or cache size alone.
        return "ccx"
    if (kind == "ccd" and die_status == "confirmed" and all(len(coords) == 16 for coords, _ in l3)
            and {coords for coords, _ in dies} == {coords for coords, _ in l3}):
        # For these exact model specs, require the Windows die and L3 sets
        # to coincide. Neither partition ordering nor capacity labels a
        # CCD as a high-frequency or 3D V-Cache target.
        return "ccd"
    return None


def _layout_sections(kind, domains, entries, evidence, vendor):
    sections = []
    for index, (coords, cache_bytes, efficiency) in enumerate(domains):
        members = set(coords)
        matched = [entry for entry in entries if entry["logical_processors"]
                   and (entry["logical_processors"][0]["group_id"],
                        entry["logical_processors"][0]["processor_number"]) in members]
        short_label = {
            "ccx": f"CCX {index}",
            "ccd": f"CCD {index}",
            "l3_cache": f"L3 缓存组 {index}",
            "efficiency_class": f"效率类别 {efficiency}",
            "physical_core": "全部核心",
        }[kind]
        title = ({"amd": "AMD 物理核心", "intel": "Intel 物理核心"}.get(vendor, "物理核心")
                 if kind == "physical_core" else short_label)
        cache_details = f" · {cache_bytes / _MIB:g} MiB" if cache_bytes is not None else ""
        sections.append({
            "id": "all" if kind == "physical_core" else _section_id(kind, coords),
            "partition_kind": kind,
            "status": "confirmed",
            "evidence": evidence,
            "label": f"{title}{cache_details} · {len(matched)} 核 {len(coords)} 线程",
            "short_label": short_label,
            "tone": ("ccd0" if index % 2 == 0 else "ccd1") if kind in ("ccx", "ccd") else "pcore",
            "logical_processors": _coordinate_dicts(coords),
            "cache_bytes": cache_bytes,
            "efficiency_class": efficiency,
            "cores": matched,
        })
    return sections


def _empty_cpu_sets(reason):
    return {
        "schema_version": 1, "status": "unavailable", "reason": reason,
        "source": cpu_set_map.SOURCE, "scope": "system_home_processor_snapshot",
        "state_scope": "system_no_target", "target_availability": "unknown", "rows": [],
    }


def _stamp_snapshot(result):
    # The structure ID includes the availability of a complete ID mapping and
    # the coordinates/IDs, not ordinary transient parked/allocated readings.
    # State observations keep their own ID, and neither ID grants authority.
    inventory = result["cpu_sets"]
    observation = json.dumps(inventory, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    projection = dict(result)
    projection.pop("snapshot_id", None)
    projection.pop("cpu_set_observation_id", None)
    projection["cpu_sets"] = {
        **inventory,
        "rows": [{key: row[key] for key in ("cpu_set_id", "group_id", "processor_number")}
                 for row in inventory["rows"]],
    }
    canonical = json.dumps(projection, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    result["snapshot_id"] = (hashlib.sha256(canonical.encode("ascii")).hexdigest()
                             if result["status"] == "available" else None)
    result["cpu_set_observation_id"] = (hashlib.sha256(observation.encode("ascii")).hexdigest()
                                       if inventory["status"] == "available" else None)
    return result


def _read_only_selection(result, reason):
    result["selection_scope"] = "read_only"
    result["selection_reason"] = reason
    for section in result["sections"]:
        for core in section["cores"]:
            core["processors"] = []


def classify_cpu_architecture(topology, *, vendor="unknown", brand="", relationships=None, catalog=None):
    """Preserve observed facts independently of the offline model specification.

    Legacy integer processors are exposed only when every logical process
    coordinate belongs to group 0. Neither this projection nor a known model
    grants native write authority.
    """
    catalog = catalog or CatalogSnapshot()
    model = lookup_cpu_model(vendor, brand, catalog=catalog)
    result = {
        "schema_version": 2,
        "status": "unavailable",
        "reason": (topology or {}).get("reason") or "invalid_topology",
        "source": SOURCE,
        "vendor": vendor,
        "brand": brand,
        "is_x3d": bool(model.get("has_3d_vcache")),
        "layout_kind": "unknown",
        "classification_status": "unavailable",
        "catalog_version": catalog.version,
        "catalog_update": {"status": catalog.update_status, "rollback_available": catalog.rollback_available},
        "model_specification": model,
        "logical_count": 0,
        "physical_count": 0,
        "smt_active": False,
        "processor_groups": [],
        "selection_scope": "read_only",
        "selection_reason": "topology_unavailable",
        "relationships": {},
        "core_type": {"status": "unknown", "reason": "per_core_type_not_proven"},
        "cpuid": {"status": "unknown", "reason": "verified_cpuid_source_unavailable"},
        "cpu_sets": _empty_cpu_sets("not_queried"),
        "sections": [],
        "snapshot_id": None,
        "cpu_set_observation_id": None,
    }
    if not topology or topology.get("status") != "available":
        return result
    try:
        cores, active = _snapshot_cores(topology)
    except (KeyError, TypeError, ValueError):
        return result

    group_ids = sorted({group for group, _ in active})
    group0 = group_ids == [0]
    entries = [
        {
            "core_index": index,
            "smt": len(coords) > 1,
            "efficiency_class": efficiency,
            "logical_processors": _coordinate_dicts(coords),
            "processors": [number for _, number in coords] if group0 else [],
        }
        for coords, index, efficiency in cores
    ]
    core_by_processor = {coord: members for coords, _, _ in cores
                         for members in (frozenset(coords),) for coord in coords}
    native = {
        name: _verify_partition((relationships or {}).get(name, []), active, core_by_processor)
        for name in ("package", "die", "l3_cache")
    }
    if _crosses_confirmed_parent(native["die"], native["package"]):
        native["die"] = ("conflict", "die_crosses_packages", [])
    # Do not promote an ambiguous cross-boundary cache grouping to a usable
    # partition. Unknown package/die memberships alone aren't contradictions.
    if _crosses_confirmed_parent(native["l3_cache"], native["package"]):
        native["l3_cache"] = ("conflict", "cache_crosses_packages", [])
    elif _crosses_confirmed_parent(native["l3_cache"], native["die"]):
        native["l3_cache"] = ("conflict", "cache_crosses_dies", [])

    special = _confirmed_amd_kind(model, native, cores, active)
    projected = {name: _section_memberships(name, *relation) for name, relation in native.items()}
    for name in ("ccx", "ccd"):
        promoted = name == special
        projected[name] = _section_memberships(
            name, "confirmed" if promoted else "unknown",
            None if promoted else "partition_not_proven",
            native["l3_cache"][2] if promoted else [],
            evidence=[SOURCE, "builtin_model_specification"],
        )

    kind = special or "physical_core"
    layout_kind = {"ccx": "amd_ccx", "ccd": "amd_multi_ccd"}.get(kind, "uniform")
    groups_by_efficiency = {}
    for coords, _, efficiency in cores:
        groups_by_efficiency.setdefault(efficiency, []).extend(coords)
    evidence = [SOURCE]
    if special:
        domains = [(coords, size, None) for coords, size in native["l3_cache"][2]]
        evidence.append("builtin_model_specification")
    elif len(groups_by_efficiency) > 1 and vendor == "intel":
        # Keep all reported classes, never call them P/E/LP-E based on
        # relative efficiency, the SKU totals, or a logical index.
        kind, layout_kind = "efficiency_class", "efficiency_classes"
        domains = [(coords, None, eff) for eff, coords in sorted(groups_by_efficiency.items(), reverse=True)]
    elif len(native["l3_cache"][2]) > 1:
        kind, layout_kind = "l3_cache", "l3_domains"
        domains = [(coords, size, None) for coords, size in native["l3_cache"][2]]
    else:
        domains = [(sorted(active), None, None)]
    if any(status == "conflict" for status, _, _ in native.values()):
        classification_status = "conflict"
    elif special:
        classification_status = "confirmed"
    elif model["status"] == "unknown_model":
        classification_status = "unknown_model"
    else:
        classification_status = "partial"

    result.update(
        status="available", reason=None, layout_kind=layout_kind,
        classification_status=classification_status,
        logical_count=len(active), physical_count=len(cores),
        smt_active=any(entry["smt"] for entry in entries), processor_groups=group_ids,
        selection_scope="group0" if group0 else "read_only",
        selection_reason=None if group0 else "unsupported_processor_group_scope",
        relationships=projected, sections=_layout_sections(kind, domains, entries, evidence, vendor),
    )
    return _stamp_snapshot(result)


def _observe_native_snapshot(vendor, brand, catalog):
    try:
        raw = _read_windows_records()
    except _Unavailable as error:
        topology = {"status": "unavailable", "reason": str(error)}
        return topology, classify_cpu_architecture(topology, vendor=vendor, brand=brand, catalog=catalog)
    except (OSError, RuntimeError, ValueError):
        topology = {"status": "unavailable", "reason": "native_query_failed"}
        return topology, classify_cpu_architecture(topology, vendor=vendor, brand=brand, catalog=catalog)
    topology = get_cpu_topology(read_records=lambda: raw)
    relationships = _read_relationships(raw) if topology["status"] == "available" else None
    return topology, classify_cpu_architecture(topology, vendor=vendor, brand=brand, relationships=relationships, catalog=catalog)


def _get_cpu_architecture_with_topology(*, catalog_store=None):
    """Bracket a read-only system CPU Set inventory with full topology observations.

    The optional query never changes the machine. If the observed topology
    changed between reads, present the most recent facts read-only and discard
    the entire CPU Set mapping. The bracket isn't an atomic native operation.
    """
    vendor, brand = read_cpu_identity()
    catalog = catalog_store.load()[0] if catalog_store is not None else CatalogSnapshot()
    topology, before = _observe_native_snapshot(vendor, brand, catalog)
    if before["status"] != "available":
        before["cpu_sets"] = _empty_cpu_sets("topology_unavailable")
        return _stamp_snapshot(before), topology

    after = None
    topology_after = None
    supplied_before = False

    def bracket_topology():
        nonlocal after, topology_after, supplied_before
        if not supplied_before:
            supplied_before = True
            return topology
        after_catalog = catalog_store.load()[0] if catalog_store is not None else catalog
        topology_after, after = _observe_native_snapshot(vendor, brand, after_catalog)
        return topology_after

    inventory = cpu_set_map.get_cpu_set_inventory(read_topology=bracket_topology)
    result = before
    if after is not None:
        result = after
        if result["status"] != "available" or result["snapshot_id"] != before["snapshot_id"]:
            inventory = _empty_cpu_sets("topology_changed" if result["status"] == "available" else "topology_unavailable")
    if inventory["reason"] in ("topology_changed", "topology_unavailable", "cpu_set_topology_mismatch"):
        _read_only_selection(result, inventory["reason"])
    result["cpu_sets"] = inventory
    return _stamp_snapshot(result), topology_after if after is not None else topology


def get_cpu_architecture(*, catalog_store=None):
    """Public architecture projection, without exposing internal pairing state."""
    result, _ = _get_cpu_architecture_with_topology(catalog_store=catalog_store)
    return result
