"""Offline Intel package-temperature candidate check for LHM v0.9.6.

This deliberately does not import LHM, access HTTP/shared memory, or publish
a temperature. Stock data.json contains a mutable label, a sensor ID and a
cached value; it does not prove per-sensor acquisition time or validity.
Run this only with a caller-selected, already-captured local JSON file.
"""

import argparse
import json
from pathlib import Path
import re
import sys


LHM_VERSION = "0.9.6"
MAX_BYTES = 2 * 1024 * 1024
MAX_NODES = 4096
MAX_DEPTH = 32
PACKAGE_LABEL = "CPU Package"
_CPU_ID = re.compile(r"/intelcpu/(?:0|[1-9][0-9]{0,3})")
_TEMP_ID = re.compile(r"/intelcpu/(?:0|[1-9][0-9]{0,3})/temperature/(?:0|[1-9][0-9]{0,3})")


def _base(reason):
    return {"target": "cpu.package", "metric": "temperature", "unit": "°C",
            "value": None, "observed_at_ms": None, "status": "unavailable", "reason": reason,
            "captured_layout": "lhm-data-json", "expected_provider_version": LHM_VERSION,
            "candidate_sensor_ids": []}


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON field")
        obj[key] = value
    return obj


def _non_json_number(_):
    raise ValueError("non-JSON constant")


def _collect(raw, hardware_id):
    root = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields,
                      parse_constant=_non_json_number)
    stack = [(root, None, 0)]
    count = target_hardware_count = 0
    seen_sensors = set()
    candidates = {}
    while stack:
        node, parent_hardware, depth = stack.pop()
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH or type(node) is not dict:
            raise ValueError("unbounded or invalid sensor tree")
        children = node.get("Children")
        if type(children) is not list or count + len(stack) + len(children) > MAX_NODES:
            raise ValueError("unbounded or invalid children")
        if "HardwareId" in node:
            parent_hardware = node["HardwareId"]
            if type(parent_hardware) is not str or "SensorId" in node:
                raise ValueError("invalid hardware node")
            if parent_hardware == hardware_id:
                target_hardware_count += 1
        if "SensorId" in node:
            sensor_id = node["SensorId"]
            if (type(sensor_id) is not str or sensor_id in seen_sensors or children
                    or type(node.get("Type")) is not str or type(node.get("Text")) is not str):
                raise ValueError("invalid or duplicate sensor node")
            seen_sensors.add(sensor_id)
            # v0.9.6 also labels a package POWER sensor 'CPU Package'.
            # The exact temperature type, Intel namespace, socket ancestry,
            # and sensor path are all needed even to list a candidate.
            if (parent_hardware == hardware_id and _TEMP_ID.fullmatch(sensor_id)
                    and sensor_id.startswith(hardware_id + "/temperature/")
                    and node["Type"] == "Temperature" and node["Text"] == PACKAGE_LABEL):
                raw_value = node.get("RawValue")
                if type(raw_value) is not str:
                    raise ValueError("invalid v0.9.6 sensor payload")
                # v0.9.6 emits a formatted string (empty on null in the
                # stock layout), not a timestamped measurement.
                candidates[sensor_id] = bool(raw_value.strip())
        stack.extend((child, parent_hardware, depth + 1) for child in children)
    if target_hardware_count > 1:
        raise ValueError("duplicate selected hardware node")
    return target_hardware_count, candidates


def inspect_capture(raw, *, expected_version, hardware_id, sensor_pin=None):
    """Check captured shape without certifying the executable or data.

    The operator must obtain the version and Intel hardware ID independently;
    the stock JSON cannot establish them as trusted provenance. `sensor_pin`
    is an exact candidate ID from a reviewed capture on that host, not an
    authorization to publish a number. A renamed node or duplicate label
    remains unavailable instead of selecting by index or guessing.
    """
    if expected_version != LHM_VERSION:
        return _base("provider_version_not_reviewed")
    if type(hardware_id) is not str or not _CPU_ID.fullmatch(hardware_id):
        return _base("unsupported_or_unpinned_intel_package")
    if sensor_pin is not None and (type(sensor_pin) is not str or not _TEMP_ID.fullmatch(sensor_pin)
                                 or not sensor_pin.startswith(hardware_id + "/temperature/")):
        return _base("sensor_pin_outside_selected_package")
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        return _base("capture_missing_or_over_limit")
    try:
        count, candidates = _collect(raw, hardware_id)
    except (ValueError, RecursionError):
        return _base("invalid_capture")
    candidate_ids = sorted(candidates)
    if not count:
        reason = "selected_intel_package_missing"
    elif not candidate_ids:
        reason = "package_temperature_candidate_missing"
    elif len(candidate_ids) != 1:
        reason = "package_temperature_candidates_ambiguous"
    elif sensor_pin is None:
        reason = "package_temperature_candidate_needs_pin"
    elif sensor_pin != candidate_ids[0]:
        reason = "pinned_package_sensor_changed"
    elif not candidates[sensor_pin]:
        reason = "pinned_sensor_value_missing"
    else:
        reason = "no_per_sensor_acquisition_evidence"
    return {**_base(reason), "candidate_sensor_ids": candidate_ids}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capture", type=Path, help="Previously captured local JSON file")
    parser.add_argument("--version", required=True, help="Independently checked LHM version")
    parser.add_argument("--hardware-id", required=True, help="Exact Intel package HardwareId")
    parser.add_argument("--sensor-pin", help="Exact package-temperature candidate ID, not a guessed index")
    args = parser.parse_args(argv)
    try:
        if not args.capture.is_file():
            raise OSError("Not a regular capture file")
        with args.capture.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
    except OSError:
        print(json.dumps(_base("capture_file_unavailable"), ensure_ascii=True))
        return 2
    result = inspect_capture(raw, expected_version=args.version, hardware_id=args.hardware_id,
                             sensor_pin=args.sensor_pin)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["candidate_sensor_ids"] else 2


if __name__ == "__main__":
    sys.exit(main())
