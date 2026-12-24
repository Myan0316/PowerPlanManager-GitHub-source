"""Read-only presentation of local rule journal evidence, never authority."""

from pathlib import Path
import stat

from core.common.paths import data_directory
from core.rules.rule_write_journal import FILENAME, MAX_BYTES, PlanObservation, RuleWriteJournal
from desktop.rules.rule_startup_guard import PROVENANCE_FILENAME


def _entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _ordinary(entry, *, directory=False):
    if entry is None or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(entry.st_mode)
    return stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and 0 < entry.st_size <= MAX_BYTES


def _identity(entry, *, directory=False):
    if entry is None:
        return None
    result = (entry.st_dev, entry.st_ino, entry.st_mode,
              getattr(entry, "st_file_attributes", 0))
    if not directory:
        result += (entry.st_nlink, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)
    return result


def _current(observation):
    # Only the desktop caller may supply a PlanObservation. Do not accept a
    # dictionary, renderer-provided plans or partial rows from a failed read.
    if type(observation) is not PlanObservation:
        return None
    try:
        rows = [{"id": identifier, "name": name, "active": identifier == observation.active}
                for identifier, name in observation.inventory]
        checked = PlanObservation.from_plans(rows, observation.generation)
        if checked != observation:
            return None
        return {"id": checked.active, "name": dict(checked.inventory)[checked.active]}
    except (TypeError, ValueError, KeyError):
        return None


def _comparison(current, record):
    if current is None:
        return "unavailable"
    if record.expected is None and record.target is None:
        return "no_attempt"
    if current["id"] == record.expected:
        return "matches_expected"
    if current["id"] == record.target:
        return "matches_target"
    return "differs"


def review_rule_recovery(observation=None, *, root=None):
    """Project bounded journal evidence and a trusted caller's plan snapshot.

    The desktop caller supplies a complete independently checked
    PlanObservation or None. The optional root is trusted local injection,
    never exposed to the renderer. Neither artifact is created or modified;
    the projection must not call the journal's locking review or reconcile.
    """
    current = _current(observation)
    view = {
        "status": "history_unavailable",
        "read_only": True,
        "acknowledgement_available": False,
        "activation_available": False,
        "provenance": "unknown",
        "current_plan": current,
        "history": None,
        "comparison": "unavailable",
        "historical_outcome": None,
    }
    try:
        location = Path(root) if root is not None else data_directory()
        parent = _entry(location)
        if parent is not None and not _ordinary(parent, directory=True):
            return view
        marker_path = location / PROVENANCE_FILENAME
        journal_path = location / FILENAME
        marker, journal = _entry(marker_path), _entry(journal_path)
        if marker is not None and not _ordinary(marker):
            return {**view, "status": "invalid_provenance", "provenance": "invalid"}
        provenance = "unverified" if marker is not None else "missing"
        if journal is not None and not _ordinary(journal):
            return {**view, "status": "invalid_journal", "provenance": provenance}

        # Presence is used only to distinguish missing journal from no
        # artifacts. No shipped producer binds this marker to a v1 record.
        result = RuleWriteJournal(journal_path).startup(known_active=marker is not None)
        if any(_identity(before, directory=directory) != _identity(_entry(path), directory=directory)
               for path, before, directory in ((location, parent, True),
                                               (marker_path, marker, False),
                                               (journal_path, journal, False))):
            return {**view, "status": "history_changed"}
        if result.status == "uninitialized":
            return {**view, "status": "no_history", "provenance": "not_present"}
        if result.status == "missing_active_journal":
            return {**view, "status": "missing_journal", "provenance": provenance}
        if result.status != "reconciliation_required" or result.record is None:
            return {**view, "status": "invalid_journal", "provenance": provenance}
    except (OSError, RuntimeError, TypeError, ValueError):
        return view

    record = result.record
    return {
        **view, "status": "unverified_history", "provenance": provenance,
        "history": {"state": record.state, "expected_plan_id": record.expected,
                    "target_plan_id": record.target, "recorded_observed_plan_id": record.observed},
        "comparison": _comparison(current, record),
        # Matching the live GUID is just an observation, not replay evidence.
        "historical_outcome": "unverified",
    }
