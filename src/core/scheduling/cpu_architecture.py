"""Detect CPU vendor, brand, Intel hybrid P/E cores, and AMD L3 CCD topology."""

import os
import struct

from core.scheduling.cpu_topology import get_cpu_topology, _read_windows_records, _processor_numbers

_RELATION_CACHE = 2


def read_cpu_identity():
    """Read vendor identifier and processor brand string from Windows Registry."""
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
                if "intel" in v:
                    vendor = "intel"
                elif "amd" in v:
                    vendor = "amd"
        except OSError:
            pass
    return vendor, brand


def parse_l3_cache_domains(data):
    """Parse L3 cache processor masks & sizes from GetLogicalProcessorInformationEx(RelationAll).

    64-bit Windows CACHE_RELATIONSHIP layout inside SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX:
      +0  DWORD Relationship (2 = RelationCache)
      +4  DWORD Size (>= 56)
      +8  BYTE  Level (3 = L3)
      +9  BYTE  Associativity
      +10 WORD  LineSize
      +12 DWORD CacheSize (bytes)
      +16 DWORD Type
      +20 BYTE[18] Reserved
      +38 WORD  GroupCount
      +40 GROUP_AFFINITY[GroupCount] (Mask QWORD @ +40, Group WORD @ +48, Reserved[3] @ +50)

    Returns a sorted list of (group_id, tuple_of_processor_numbers, cache_bytes).
    """
    if type(data) is not bytes or len(data) < 8:
        return []
    offset = 0
    domains = []
    seen = set()
    while offset + 8 <= len(data):
        relationship, size = struct.unpack_from("<II", data, offset)
        if not 8 <= size <= len(data) - offset:
            break
        if relationship == _RELATION_CACHE and size >= 56:
            level = data[offset + 8]
            if level == 3:
                cache_bytes = struct.unpack_from("<I", data, offset + 12)[0]
                mask, group_id = struct.unpack_from("<QH", data, offset + 40)
                if mask:
                    nums = tuple(_processor_numbers(mask))
                    key = (group_id, nums)
                    if key not in seen:
                        seen.add(key)
                        domains.append((group_id, nums, int(cache_bytes)))
        offset += size
    domains.sort(key=lambda item: (item[0], item[1][0] if item[1] else 0))
    return domains


def classify_cpu_architecture(topology, *, vendor="unknown", brand="", l3_domains=None):
    """Build UI-friendly CPU architecture layout distinguishing Intel Hybrid, AMD CCD/X3D, and Uniform CPUs."""
    if not topology or topology.get("status") != "available":
        return {
            "status": "unavailable",
            "vendor": vendor,
            "brand": brand,
            "is_x3d": False,
            "layout_kind": "unknown",
            "logical_count": 0,
            "physical_count": 0,
            "smt_active": False,
            "sections": [],
        }

    cores = topology.get("cores") or []
    logical_count = int(topology.get("logical_processor_count") or 0)
    physical_count = int(topology.get("physical_core_count") or len(cores))
    smt_active = bool(topology.get("smt_active"))
    is_x3d = vendor == "amd" and "x3d" in brand.lower()

    # Keep only group 0 for single-group affinity compatibility (or all if multi-group)
    group0_cores = [
        c for c in cores
        if c.get("logical_processors") and c["logical_processors"][0]["group_id"] == 0
    ] or cores

    def core_entry(c):
        lps = [int(lp["processor_number"]) for lp in c.get("logical_processors", [])]
        return {
            "core_index": int(c["core_index"]),
            "smt": bool(c.get("smt")),
            "efficiency_class": int(c.get("efficiency_class", 0)),
            "processors": lps,
        }

    entries = [core_entry(c) for c in group0_cores]
    eff_classes = sorted({e["efficiency_class"] for e in entries}, reverse=True)

    # 1. Intel Hybrid (multiple efficiency classes: highest = P-Core, lower = E-Core)
    if len(eff_classes) >= 2 and vendor != "amd":
        top_eff = eff_classes[0]
        p_cores = [e for e in entries if e["efficiency_class"] == top_eff]
        e_cores = [e for e in entries if e["efficiency_class"] != top_eff]
        p_threads = sum(len(c["processors"]) for c in p_cores)
        e_threads = sum(len(c["processors"]) for c in e_cores)
        return {
            "status": "available",
            "vendor": vendor if vendor != "unknown" else "intel",
            "brand": brand,
            "is_x3d": False,
            "layout_kind": "intel_hybrid",
            "logical_count": logical_count,
            "physical_count": physical_count,
            "smt_active": smt_active,
            "sections": [
                {
                    "id": "pcore",
                    "label": f"性能核 P-Core · {len(p_cores)} 核 {p_threads} 线程",
                    "short_label": "P 核",
                    "tone": "pcore",
                    "cores": p_cores,
                },
                {
                    "id": "ecore",
                    "label": f"能效核 E-Core · {len(e_cores)} 核 {e_threads} 线程",
                    "short_label": "E 核",
                    "tone": "ecore",
                    "cores": e_cores,
                },
            ],
        }

    # 2. AMD Multi-CCD (2+ L3 cache domains in group 0)
    g0_l3 = []
    for item in (l3_domains or []):
        if len(item) == 3:
            gid, nums, cbytes = item
        else:
            gid, nums, cbytes = item[0], item[1], 0
        if gid == 0:
            g0_l3.append((nums, cbytes))
    if vendor == "amd" and len(g0_l3) >= 2:
        max_cache = max(cbytes for _, cbytes in g0_l3)
        min_cache = min(cbytes for _, cbytes in g0_l3)
        asymmetric_vcache = max_cache > min_cache and max_cache >= 64 * 1024 * 1024
        if asymmetric_vcache:
            is_x3d = True
        sections = []
        for idx, (domain_nums, cbytes) in enumerate(g0_l3):
            domain_set = set(domain_nums)
            ccd_cores = [
                e for e in entries
                if e["processors"] and e["processors"][0] in domain_set
            ]
            if not ccd_cores:
                continue
            threads = sum(len(c["processors"]) for c in ccd_cores)
            cache_mb = round(cbytes / (1024 * 1024)) if cbytes else 0
            cache_tag = f" · {cache_mb}MB L3" if cache_mb else ""
            is_vcache_ccd = (asymmetric_vcache and cbytes == max_cache) or (is_x3d and not asymmetric_vcache and idx == 0)
            if is_vcache_ccd:
                title = f"CCD {idx}（3D V-Cache{cache_tag}）· {len(ccd_cores)} 核 {threads} 线程"
                short = f"CCD {idx} (3D)"
                tone = "ccd0"
            elif is_x3d:
                title = f"CCD {idx}（高频核心{cache_tag}）· {len(ccd_cores)} 核 {threads} 线程"
                short = f"CCD {idx}"
                tone = "ccd1"
            else:
                title = f"CCD {idx}{cache_tag} · {len(ccd_cores)} 核 {threads} 线程"
                short = f"CCD {idx}"
                tone = "ccd0" if idx == 0 else "ccd1"
            sections.append({
                "id": f"ccd{idx}",
                "label": title,
                "short_label": short,
                "tone": tone,
                "cores": ccd_cores,
            })
        if len(sections) >= 2:
            return {
                "status": "available",
                "vendor": "amd",
                "brand": brand,
                "is_x3d": is_x3d,
                "layout_kind": "amd_multi_ccd",
                "logical_count": logical_count,
                "physical_count": physical_count,
                "smt_active": smt_active,
                "sections": sections,
            }

    # 3. Uniform architecture (Single-CCD AMD, non-hybrid Intel, or generic)
    threads = sum(len(c["processors"]) for c in entries)
    if vendor == "amd":
        base_label = "AMD Zen 核心（3D V-Cache）" if is_x3d else "AMD Zen 核心"
        tone = "ccd0"
    elif vendor == "intel":
        base_label = "Intel 物理核心"
        tone = "pcore"
    else:
        base_label = "物理核心"
        tone = "pcore"
    return {
        "status": "available",
        "vendor": vendor,
        "brand": brand,
        "is_x3d": is_x3d,
        "layout_kind": "uniform",
        "logical_count": logical_count,
        "physical_count": physical_count,
        "smt_active": smt_active,
        "sections": [
            {
                "id": "all",
                "label": f"{base_label} · {len(entries)} 核 {threads} 线程",
                "short_label": "全部核心",
                "tone": tone,
                "cores": entries,
            }
        ],
    }


def get_cpu_architecture():
    """Query live Windows CPU topology, vendor, brand, and L3 CCD domains."""
    vendor, brand = read_cpu_identity()
    raw = None
    try:
        raw = _read_windows_records()
    except Exception:
        raw = None
    topology = get_cpu_topology(read_records=(lambda: raw) if raw is not None else None)
    l3_domains = parse_l3_cache_domains(raw) if raw is not None else []
    return classify_cpu_architecture(topology, vendor=vendor, brand=brand, l3_domains=l3_domains)
