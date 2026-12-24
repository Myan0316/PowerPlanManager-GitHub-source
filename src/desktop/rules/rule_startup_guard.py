"""Read-only startup tripwire for experimental rule write history.

The released legacy-only installation creates neither file. A future arming
path must persist a separate ever-armed marker before the first native write,
outside the settings/reset lifecycle. This startup guard does not create,
repair, or clear either file. Removal of both files by another actor is not
detectable here and must not be treated as recovery in a future arming path.
"""
import stat

from core.common.paths import data_directory
from core.rules.rule_write_journal import FILENAME, RuleWriteJournal

# Presence alone is enough to prevent ordinary startup from treating missing
# write history as a clean installation. There is no arming writer in this app.
PROVENANCE_FILENAME = "rule-write-ever-armed.json"
CLEAR = "no_rule_write_artifacts"

BLOCKED_MESSAGE = (
    "多规则写入记录需要在本机单独核对。已暂停自动切换和本应用的电源写入；"
    "普通刷新或重启不会解除保护。"
)


def _entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def read_startup_status():
    """Allow legacy when neither artifact exists; otherwise fail closed."""
    try:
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
            return CLEAR
        return result.status
    except (OSError, RuntimeError, ValueError):
        return "unreadable_rule_write_directory"
