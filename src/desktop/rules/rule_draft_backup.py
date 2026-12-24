"""Local native save flow for a reviewed, no-overwrite rule draft backup."""
import ctypes
from ctypes import wintypes
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import stat
import tempfile
from threading import Lock
from time import monotonic
from uuid import uuid4

from core.rules.rule_book import DraftRuleStore
from core.rules.rule_draft_backup import PreparedBackup, prepare_backup


SCRATCH_PREFIX = ".ppm-rule-backup-"


class _PublishRefused(RuntimeError):
    """No publication was attempted after the final approval check failed."""


class _CleanupUnconfirmed(OSError):
    """A possibly sensitive scratch name could not be safely cleaned up."""


@dataclass(frozen=True)
class _Receipt:
    token: str = field(repr=False)
    source: Path = field(repr=False)
    raw: bytes = field(repr=False)
    backup: PreparedBackup = field(repr=False)
    visible_epoch: int
    expires: float


def _local_disk(path):
    check = ctypes.WinDLL("kernel32.dll", winmode=0x800).GetDriveTypeW
    check.argtypes = [wintypes.LPCWSTR]
    check.restype = wintypes.UINT
    return check(path.anchor) in (2, 3)  # Removable or fixed local disk.


def _destination(paths, app_root):
    if type(paths) not in (list, tuple) or len(paths) != 1 or type(paths[0]) is not str:
        raise ValueError("invalid native file selection")
    path = Path(paths[0])
    if not path.is_absolute() or path.drive.startswith("\\") or path.name.endswith((" ", ".")):
        raise ValueError("non-local or ambiguous destination")
    if not path.suffix:
        path = path.with_suffix(".json")
    if path.suffix.lower() != ".json" or path.is_reserved() or ":" in path.name:
        raise ValueError("not an ordinary JSON name")
    parent = path.parent.resolve(strict=True)
    if (parent.drive.startswith("\\") or not _local_disk(parent)
            or parent.is_relative_to(app_root.resolve(strict=True))):
        raise ValueError("choose a local path outside app data")
    if not parent.is_dir():
        raise ValueError("destination parent must exist")
    return parent / path.name


def _remove_owned_scratch(scratch, parent_id, file_id):
    if file_id is None:
        return False
    try:
        parent = scratch.parent.stat(follow_symlinks=False)
        current = scratch.stat(follow_symlinks=False)
        if (getattr(parent, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(parent_id, parent) or not os.path.samestat(file_id, current)):
            return False
        scratch.unlink()
    except OSError:
        return False
    return True


def _publish(path, data, *, authorize):
    """Publish whole data exclusively; never replace any existing entry."""
    before = path.parent.stat(follow_symlinks=False)
    if (not stat.S_ISDIR(before.st_mode)
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("unverified destination directory")
    descriptor, name = tempfile.mkstemp(prefix=SCRATCH_PREFIX, suffix=".tmp", dir=path.parent)
    scratch = Path(name)
    file_id = None
    try:
        with os.fdopen(descriptor, "wb") as stream:
            file_id = os.fstat(stream.fileno())
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        after = path.parent.stat(follow_symlinks=False)
        if (not os.path.samestat(before, after)
                or getattr(after, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(file_id, scratch.stat(follow_symlinks=False))):
            raise OSError("destination directory changed")
        # Flush and identity checks above don't hold the desktop visibility
        # lock. Authorize only now, immediately before the exclusive link.
        with authorize():
            # Same-directory link is an atomic no-replace publication. FAT or
            # a filesystem without safe link support is rejected.
            os.link(scratch, path)
        published = path.stat(follow_symlinks=False)
        if not os.path.samestat(file_id, published) or published.st_size != len(data):
            raise OSError("backup publication could not be confirmed")
    finally:
        # Never delete the chosen public name, even after an uncertain issue.
        # If a name no longer verifies, don't guess where the scratch went.
        if not _remove_owned_scratch(scratch, before, file_id):
            raise _CleanupUnconfirmed("scratch cleanup not confirmed") from None


class DraftBackupSession:
    def __init__(self, *, source, visibility_epoch, without_visibility_change, without_source_writes,
                 clock=monotonic):
        self._source = source
        self._visibility, self._visible_guard = visibility_epoch, without_visibility_change
        self._source_guard = without_source_writes
        self._clock = clock
        self._lock = Lock()
        self._receipt = None
        self._import_review = None
        self._editor_save = None

    @staticmethod
    def _blocked(reason):
        return {"status": "blocked", "reason": reason}

    def review(self, scope):
        if type(scope) is not str or scope not in ("redacted", "complete"):
            raise ValueError("请选择有效的备份范围。")
        if not self._lock.acquire(blocking=False):
            return self._blocked("backup_busy")
        try:
            self._receipt = None
            epoch = self._visibility()
            if epoch is None:
                return self._blocked("visible_local_window_required")
            try:
                source = self._source()
                raw, book = DraftRuleStore(source).read()
                backup = prepare_backup(book, scope)
            except (OSError, RuntimeError, ValueError):
                return self._blocked("drafts_unverified")
            if self._visibility() != epoch:
                return self._blocked("visible_local_window_required")
            if backup.payload is None:
                reason = "no_exportable_rules" if book.rules else "no_saved_drafts"
                return {**self._blocked(reason), **backup.summary()}
            token = uuid4().hex
            self._receipt = _Receipt(token, source, raw, backup, epoch, self._clock() + 120)
            return {"status": "review_ready", "review_id": token, **backup.summary()}
        finally:
            self._lock.release()

    def _fresh(self, receipt):
        if self._visibility() != receipt.visible_epoch:
            return "visible_local_window_required"
        if self._clock() >= receipt.expires:
            return "review_expired"
        try:
            if self._source() != receipt.source or DraftRuleStore(receipt.source).read()[0] != receipt.raw:
                return "drafts_changed"
        except (OSError, RuntimeError, ValueError):
            return "drafts_unverified"
        # A slow source read may itself have crossed the deadline.
        return "review_expired" if self._clock() >= receipt.expires else None

    @contextmanager
    def _authorize_publication(self, receipt):
        # The common desktop lock excludes cooperating draft saves and
        # close. Read the bounded source outside the native visibility lock.
        # There is no filesystem-wide CAS against outside applications.
        with self._source_guard() as owned:
            if owned is not True:
                raise _PublishRefused("backup_busy")
            reason = self._fresh(receipt)
            if reason is not None:
                raise _PublishRefused(reason)
            with self._visible_guard(receipt.visible_epoch) as visible:
                if visible is not True:
                    raise _PublishRefused("visible_local_window_required")
                if self._clock() >= receipt.expires:
                    raise _PublishRefused("review_expired")
                yield

    def export(self, token, *, native_confirm, native_pick):
        if not self._lock.acquire(blocking=False):
            return self._blocked("backup_busy")
        try:
            shown = self._receipt
            if type(token) is not str or shown is None or token != shown.token:
                return self._blocked("review_stale")
            self._receipt = None
            reason = self._fresh(shown)
            if reason is not None:
                return self._blocked(reason)
            try:
                if shown.backup.complete and native_confirm(
                        "导出完整独立规则备份",
                        f"将保存 {shown.backup.rule_count} 条草稿的原名称、应用文件名和计划 GUID，"
                        f"并包含 {shown.backup.full_path_count} 个完整应用路径。应用不会上传，"
                        "但选中的文件夹可能由其他软件同步。继续选择新的本机位置？") is not True:
                    return {"status": "cancelled"}
                if self._visibility() != shown.visible_epoch:
                    return self._blocked("visible_local_window_required")
                paths = native_pick()
            except (OSError, RuntimeError, AttributeError, ValueError, IndexError):
                return self._blocked("native_dialog_unavailable")
            if not paths:
                return {"status": "cancelled"}
            try:
                path = _destination(paths, shown.source.parent)
            except (OSError, RuntimeError, AttributeError, ValueError):
                return self._blocked("invalid_local_destination")
            reason = self._fresh(shown)
            if reason is not None:
                return self._blocked(reason)
            try:
                _publish(path, shown.backup.payload, authorize=lambda: self._authorize_publication(shown))
            except _PublishRefused as error:
                return self._blocked(error.args[0])
            except _CleanupUnconfirmed:
                return {**self._blocked("backup_cleanup_unconfirmed"), "scratch_prefix": SCRATCH_PREFIX}
            except FileExistsError:
                return self._blocked("destination_exists")
            except (OSError, RuntimeError, ValueError):
                # Publication may have happened. Don't retry or delete.
                return self._blocked("export_unconfirmed")
            return {"status": "exported", **shown.backup.summary()}
        finally:
            self._lock.release()

    def preview_import(self, *, native_pick, read_inventory, inventory_allowed):
        from desktop.rules.rule_draft_backup_import import preview_local_import

        # Only one native backup picker/operation may run at a time.
        if not self._lock.acquire(blocking=False):
            return self._blocked("backup_busy")
        try:
            self._import_review = None

            def retain(offer):
                token = uuid4().hex
                self._import_review = (token, offer, self._clock() + 120)
                return token

            return preview_local_import(native_pick=native_pick, visible_epoch=self._visibility,
                                        draft_source=self._source, read_inventory=read_inventory,
                                        inventory_allowed=inventory_allowed, retain=retain)
        finally:
            self._lock.release()

    def load_import(self, token, order, *, read_inventory, inventory_allowed, choices=None):
        from desktop.rules.rule_draft_backup_import import blocked, load_editor_draft

        if not self._lock.acquire(blocking=False):
            return blocked("backup_busy")
        try:
            shown = self._import_review
            if type(token) is not str or shown is None or token != shown[0]:
                return blocked("review_stale")
            self._import_review = None
            _, offer, expiry = shown
            with self._source_guard() as owned:
                if owned is not True:
                    return blocked("backup_busy")
                loaded = load_editor_draft(offer, order, visible_epoch=self._visibility,
                                           draft_source=self._source, read_inventory=read_inventory,
                                           inventory_allowed=inventory_allowed, fresh_time=lambda: self._clock() < expiry,
                                           choices=choices)
                if loaded["status"] == "draft_ready":
                    save_id = uuid4().hex
                    if choices is None:
                        self._editor_save = (save_id, offer, order, self._clock() + 120, True, None)
                    else:
                        # Copy the entire projected stop-only draft for this
                        # one-use authorization, not caller-controlled data.
                        draft = loaded["draft"]
                        fixed = {"draft_name": loaded["draft_name"],
                                 "draft": {**draft, "Processes": list(draft["Processes"])}}
                        with self._visible_guard(offer.epoch) as visible:
                            if visible is not True:
                                return blocked("visible_local_window_required")
                            if inventory_allowed() is not True:
                                return blocked("inventory_unverified")
                            if self._clock() >= expiry:
                                return blocked("review_expired")
                            self._editor_save = (save_id, offer, order, expiry, False, fixed)
                    return {**loaded, "save_id": save_id}
                return loaded
        finally:
            self._lock.release()

    def save_import(self, token, name, draft, *, read_inventory, inventory_allowed):
        from core.rules.rule_book import MigrationAppendError
        from desktop.rules.rule_draft_backup_import import append_editor_draft, blocked

        if not self._lock.acquire(blocking=False):
            return blocked("backup_busy")
        try:
            shown = self._editor_save
            if type(token) is not str or shown is None or token != shown[0]:
                return blocked("review_stale")
            self._editor_save = None
            _, offer, order, expiry, may_correct, mapped_payload = shown

            fresh_time = lambda: self._clock() < expiry
            visible_publication = lambda: self._import_publication(offer, fresh_time, inventory_allowed)

            with self._source_guard() as owned:
                if owned is not True:
                    return blocked("backup_busy")
                result = append_editor_draft(offer, order, name, draft, visible_epoch=self._visibility,
                                             draft_source=self._source, read_inventory=read_inventory,
                                             inventory_allowed=inventory_allowed, fresh_time=fresh_time,
                                             publish_guard=visible_publication, mapped_payload=mapped_payload)
                if may_correct and result["status"] == "blocked" and result["reason"] == "draft_name_conflict":
                    # That specific result verifies unchanged evidence and
                    # zero publication under the writer lock. The replacement
                    # is one use, for manual correction, with the same deadline.
                    try:
                        with visible_publication():
                            retry_id = uuid4().hex
                            self._editor_save = (retry_id, offer, order, expiry, False, None)
                    except MigrationAppendError as error:
                        return blocked(error.args[0])
                    return {**result, "retry_save_id": retry_id}
                return result
        finally:
            self._lock.release()

    @contextmanager
    def _import_publication(self, offer, fresh_time, inventory_allowed):
        from core.rules.rule_book import MigrationAppendError

        with self._visible_guard(offer.epoch) as visible:
            if visible is not True:
                raise MigrationAppendError("visible_local_window_required")
            if inventory_allowed() is not True:
                raise MigrationAppendError("inventory_unverified")
            if not fresh_time():
                raise MigrationAppendError("review_expired")
            yield

    def save_import_batch(self, token, orders, *, native_confirm, read_inventory, inventory_allowed,
                          conditional=False, full_path=False, choices=None):
        from desktop.rules.rule_draft_backup_import import append_backup_batch, blocked

        if not self._lock.acquire(blocking=False):
            return blocked("backup_busy")
        try:
            shown = self._import_review
            if type(token) is not str or shown is None or token != shown[0]:
                return blocked("review_stale")
            self._import_review = None
            _, offer, expiry = shown
            fresh_time = lambda: self._clock() < expiry
            with self._source_guard() as owned:
                if owned is not True:
                    return blocked("backup_busy")
                return append_backup_batch(
                    offer, orders, visible_epoch=self._visibility, draft_source=self._source,
                    read_inventory=read_inventory, inventory_allowed=inventory_allowed, native_confirm=native_confirm,
                    fresh_time=fresh_time, conditional=conditional, full_path=full_path, choices=choices,
                    publish_guard=lambda: self._import_publication(offer, fresh_time, inventory_allowed))
        finally:
            self._lock.release()
