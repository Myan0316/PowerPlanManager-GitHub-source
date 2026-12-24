"""Read-only desktop startup interlock for multi-rule write history.

Legacy journals remain fenced by their original files. A v2-enabled desktop
checks the independent owner key even when both files are absent. This guard
never enrolls, repairs, replays, or releases any power writer.
"""
import stat

from core.common.paths import data_directory
from core.rules.rule_write_journal import FILENAME, RuleWriteJournal

# Presence alone is enough to prevent ordinary startup from treating missing
# write history as a clean installation. There is no arming writer in this app.
PROVENANCE_FILENAME = "rule-write-ever-armed.json"
CLEAR = "no_rule_write_artifacts"
OWNED_REVIEW = "v2_owned_write_history_review_required"
OWNER_UNVERIFIED = "v2_rule_ownership_unverified"

BLOCKED_MESSAGE = (
    "多规则写入记录需要在本机单独核对。已暂停自动切换和本应用的电源写入；"
    "普通刷新或重启不会解除保护。"
)


def _entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None



def _independent_owner():
    # A production role cannot be accepted merely from a named file. The
    # closed v2 release does not alter existing startup behavior.
    from desktop.rules.rule_owner_enrollment import release_admitted
    if not release_admitted():
        return None
    from desktop.rules.rule_native_anchor_write import NativeRuleStartupAnchor
    from desktop.rules.rule_owner_anchor import AnchorStatus, read_anchor
    result = read_anchor(NativeRuleStartupAnchor())
    if result.status is AnchorStatus.PRESENT:
        return OWNED_REVIEW
    if result.status is AnchorStatus.MISSING:
        return None
    return OWNER_UNVERIFIED

def read_startup_status():
    """Allow legacy when neither artifact exists; otherwise fail closed."""
    try:
        independent = _independent_owner()
        if independent is not None:
            return independent
        root = data_directory()
        parent = _entry(root)
        if parent is not None and (not stat.S_ISDIR(parent.st_mode)
                                   or getattr(parent, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return "unreadable_rule_write_directory"
        marker = root / PROVENANCE_FILENAME
        before = _entry(marker)
        result = RuleWriteJournal(root / FILENAME).startup(known_active=before is not None)
        after = _entry(marker)
        if (before is None) != (after is None):
            return "rule_write_provenance_changed"
        if result.status == "uninitialized":
            # Bracket absence, including first creation during the file read.
            return _independent_owner() or CLEAR
        return result.status
    except (OSError, RuntimeError, ValueError):
        return "unreadable_rule_write_directory"
