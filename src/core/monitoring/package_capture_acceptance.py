"""Replay supplied CPU-package evidence offline; never certify its provenance."""

import json
import sys

from core.monitoring.temperature_channel import PackageChannel, ProviderTemperature


MAX_BYTES = 64 * 1024
PHASES = (
    ("initial", "available", None),
    ("same_value_advance", "available", None),
    ("responsive_but_frozen", "stale", "provider_sample_expired"),
    ("permission_denied", "unavailable", "permission_denied"),
    ("provider_exit", "unavailable", "provider_missing"),
    ("new_session", "available", None),
    ("retired_session_replay", "unavailable", "provider_session_inconsistent"),
    ("new_session_advances", "available", None),
)
_FIELDS = {"schema_version", "source", "sensor", "freshness_ms", "events"}
_EVENT_FIELDS = {"phase", "receipt_time_ms", "measurement"}
_MEASUREMENT_FIELDS = {
    "source", "sensor", "session", "session_started_at_ms", "observed_at_ms", "target", "unit", "value",
}
_PROBLEMS = {"permission_denied": "permission_denied", "provider_exit": "provider_missing"}


def _report(status, reason=None, phase=None):
    return {"status": status, "provenance": "unverified", "live_support": False,
            "reason": reason, "phase": phase}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _non_json_number(_):
    raise ValueError("non-JSON number")


def _tick(value):
    return type(value) is int and 0 <= value < 2**63


def _advances(previous, current):
    return (current.session == previous.session
            and current.session_started_at_ms == previous.session_started_at_ms
            and current.observed_at_ms > previous.observed_at_ms)


def assess_trace(raw):
    """Accept event semantics only, never a live value or a statement of provenance."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        return _report("trace_rejected", "trace_empty_or_over_limit")
    try:
        trace = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_non_json_number)
        if (type(trace) is not dict or set(trace) != _FIELDS
                or type(trace["schema_version"]) is not int or trace["schema_version"] != 1
                or type(trace["events"]) is not list or len(trace["events"]) != len(PHASES)):
            raise ValueError("invalid evidence envelope")
        channel = PackageChannel(source=trace["source"], sensor=trace["sensor"], freshness_ms=trace["freshness_ms"])
    except (ValueError, RecursionError):
        return _report("trace_rejected", "invalid_trace")

    previous_receipt = -1
    first = advanced = restarted = exit_receipt = None
    for event, (phase, status, reason) in zip(trace["events"], PHASES):
        if (type(event) is not dict or set(event) != _EVENT_FIELDS or event["phase"] != phase
                or not _tick(event["receipt_time_ms"]) or event["receipt_time_ms"] <= previous_receipt):
            return _report("trace_rejected", "invalid_event", phase)
        previous_receipt = event["receipt_time_ms"]
        measurement = event["measurement"]
        problem = _PROBLEMS.get(phase)
        if problem is not None:
            if measurement is not None:
                return _report("trace_rejected", "unexpected_measurement", phase)
        else:
            if (type(measurement) is not dict or set(measurement) != _MEASUREMENT_FIELDS
                    or not _tick(measurement["observed_at_ms"])
                    or not _tick(measurement["session_started_at_ms"])):
                return _report("trace_rejected", "invalid_measurement", phase)
            measurement = ProviderTemperature(**measurement)

        projected = channel.poll(measurement, previous_receipt, problem=problem)
        if ((projected["status"], projected["reason"]) != (status, reason)
                or (status == "available") != (projected["value"] is not None)):
            return _report("trace_rejected", "unexpected_channel_verdict", phase)
        if phase == "initial":
            first = measurement
        elif phase == "same_value_advance":
            if not _advances(first, measurement) or first.value != measurement.value:
                return _report("trace_rejected", "not_same_value_with_advanced_marker", phase)
            advanced = measurement
        elif phase == "responsive_but_frozen" and measurement != advanced:
            return _report("trace_rejected", "not_the_frozen_measurement", phase)
        elif phase == "provider_exit":
            exit_receipt = previous_receipt
        elif phase == "new_session":
            if measurement.session == first.session:
                return _report("trace_rejected", "session_did_not_change", phase)
            if measurement.session_started_at_ms <= exit_receipt:
                return _report("trace_rejected", "session_did_not_start_after_exit", phase)
            restarted = measurement
        elif phase == "retired_session_replay" and measurement != advanced:
            return _report("trace_rejected", "not_the_original_retired_measurement", phase)
        elif phase == "new_session_advances" and not _advances(restarted, measurement):
            return _report("trace_rejected", "replacement_marker_did_not_advance", phase)
    return _report("trace_contract_passed_provenance_unverified")


def main(argv=None, *, stream=None, output=None):
    """Read bounded UTF-8 JSON from stdin only; never open a supplied path or URL."""
    if (sys.argv[1:] if argv is None else argv):
        result = _report("trace_rejected", "use_stdin_without_arguments")
    else:
        try:
            stream = sys.stdin.buffer if stream is None else stream
            if stream.isatty():
                result = _report("trace_rejected", "trace_input_required")
            else:
                result = assess_trace(stream.read(MAX_BYTES + 1))
        except (AttributeError, OSError, ValueError):
            result = _report("trace_rejected", "trace_input_unavailable")
    print(json.dumps(result, ensure_ascii=True), file=sys.stdout if output is None else output)
    return 0 if result["status"] == "trace_contract_passed_provenance_unverified" else 2


if __name__ == "__main__":
    sys.exit(main())
