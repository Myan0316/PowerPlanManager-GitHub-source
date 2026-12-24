"""Recheck a desktop selection against one fresh view of active coordinates."""

from core.scheduling.cpu_topology import get_cpu_topology


def _same_view(fresh, shown):
    # Walk only the trusted fresh snapshot's known shape; do not coerce
    # booleans, strings or floating-point numbers into native coordinates.
    if type(fresh) is not type(shown):
        return False
    if type(fresh) is dict:
        return fresh.keys() == shown.keys() and all(_same_view(value, shown[key]) for key, value in fresh.items())
    if type(fresh) is list:
        return len(fresh) == len(shown) and all(_same_view(a, b) for a, b in zip(fresh, shown))
    return fresh == shown


def preview_cpu_coordinates(shown, selected, *, read=get_cpu_topology):
    """A comparison only: no write authority, affinity or execution claim."""
    invalid = {"status": "unverified", "reason": "invalid_selection"}
    if (type(shown) is not dict or shown.get("status") != "available"
            or type(selected) is not list or not 1 <= len(selected) <= 4096):
        return invalid
    coordinates = set()
    for pair in selected:
        if (type(pair) is not list or len(pair) != 2 or type(pair[0]) is not int
                or type(pair[1]) is not int or not 0 <= pair[0] <= 0xffff or not 0 <= pair[1] < 64):
            return invalid
        coordinate = tuple(pair)
        if coordinate in coordinates:
            return invalid
        coordinates.add(coordinate)
    fresh = read()
    if fresh.get("status") != "available":
        return {"status": "unverified", "reason": "topology_unavailable"}
    if not _same_view(fresh, shown):
        return {"status": "unverified", "reason": "topology_changed"}
    active = {(p["group_id"], p["processor_number"]) for core in fresh["cores"] for p in core["logical_processors"]}
    if not coordinates <= active:
        return invalid
    return {"status": "verified", "reason": None, "count": len(coordinates)}
