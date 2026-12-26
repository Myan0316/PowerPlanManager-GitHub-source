"""Personal draft file exchange is scoped, versioned and read-only on import."""

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path, PureWindowsPath
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.power.personal_draft_file import MAX_BYTES, SUFFIX, encode_file, parse_file
from core.power.personal_preset_store import PersonalPresetError, PersonalPresetStore
from desktop.power import personal_preset_delete_win as native, personal_preset_file_win as files
from desktop.power import personal_preset_rebase as migration
from desktop.app.api import PlanApi
from test_power import test_personal_preset_store as fixture


class DraftFileTests(unittest.TestCase):
    def setUp(self):
        self.draft = fixture.draft(fixture.item(fixture.DISPLAY, 180))
        self.record = {"name": "办公 · 电池", "draft": self.draft}
        self.encoded = encode_file(self.record)

    def test_readable_round_trip_with_strict_envelope_and_draft(self):
        self.assertIn("办公", self.encoded.decode("utf-8"))
        self.assertEqual(json.loads(self.encoded)["file_version"], 1)
        self.assertEqual(parse_file(self.encoded), self.record)
        envelope = json.loads(self.encoded)
        modified = (
            dict(envelope, destination="x"), dict(envelope, file_version=True),
            dict(envelope, file_version=2), dict(envelope, name="test\nname"),
            dict(envelope, draft=dict(self.draft, supply="both")), dict(envelope, draft=dict(self.draft, cmd="x")),
            dict(envelope, draft=dict(self.draft, changes=[dict(self.draft["changes"][0], unit="%")])),
        )
        for payload in modified:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_file(json.dumps(payload).encode())
        for malformed in (b"{", b"\xFF", b"x" * (MAX_BYTES + 1), json.dumps(self.draft).encode(),
                          self.encoded.replace(b'"file_version": 1', b'"file_version": 2, "file_version": 1')):
            with self.assertRaises(ValueError):
                parse_file(malformed)

    def test_native_picker_allows_only_explicit_single_draft_target(self):
        dialog = Mock()
        window = SimpleNamespace(create_file_dialog=dialog)
        with patch.object(files, "Path", PureWindowsPath), patch.object(files, "os", SimpleNamespace(name="nt")), \
                patch.object(files, "webview", SimpleNamespace(FileDialog=SimpleNamespace(OPEN=1, SAVE=2))):
            for invalid in (
                (r"C:\Temp\a.pow",), (r"C:\Temp\some.json",), (r"Z:\Temp\NUL.ppm-draft.json",),
                (r"C:\Temp\a.ppm-draft.json:secret",), (r"\\server\share\a.ppm-draft.json",),
                (r"C:\..\a.ppm-draft.json",), (r"C:\Temp\a.ppm-draft.json", r"C:\Temp\b.ppm-draft.json"),
            ):
                dialog.return_value = invalid
                with self.assertRaisesRegex(PersonalPresetError, "invalid_selection"):
                    files.choose(window, exporting=False)
            dialog.return_value = (r"C:\Temp\work",)
            self.assertEqual(files.choose(window, exporting=True), PureWindowsPath(r"C:\Temp\work" + SUFFIX))
            self.assertEqual(dialog.call_args.kwargs["allow_multiple"], False)
            dialog.return_value = None
            self.assertIsNone(files.choose(window, exporting=False))

    def test_unsynced_complete_stage_reports_if_native_cleanup_cannot_be_confirmed(self):
        for marking_result, leave_file in ((False, True), (True, True), (True, False)):
            with self.subTest(marking_result=marking_result, leave_file=leave_file), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / ("selected" + SUFFIX)
                staged = []
                def create(raw_path, *_):
                    path = Path(raw_path)
                    self.assertEqual(path.parent, target.parent)
                    path.touch(exist_ok=False)
                    staged.append(path)
                    return 42

                @contextmanager
                def owned(_handle, mode, flags):
                    try:
                        with staged[-1].open(mode) as stream:
                            yield stream
                    finally:
                        if not leave_file:
                            staged[-1].unlink()  # emulator only: when kernel removes the stage on close

                kernel = SimpleNamespace(CreateFileW=Mock(side_effect=create),
                                         SetFileInformationByHandle=Mock(return_value=marking_result))
                with patch.object(files, "_verified_path", side_effect=Path), \
                        patch.object(files, "pin_local_ntfs_directory", side_effect=lambda _: nullcontext()), \
                        patch.object(files.startup, "_kernel", return_value=kernel), \
                        patch.object(files, "_owned_stream", side_effect=owned), \
                        patch.object(files, "_file_info", return_value=object()), \
                        patch.object(files.os, "fsync", side_effect=OSError("simulated sync failure")):
                    if leave_file:
                        with self.assertRaisesRegex(PersonalPresetError, "^cleanup_unknown$"):
                            files.write(target, self.encoded, nullcontext)
                        self.assertEqual(staged[0].read_bytes(), self.encoded)
                    else:
                        with self.assertRaisesRegex(OSError, "simulated sync failure"):
                            files.write(target, self.encoded, nullcontext)
                        self.assertFalse(staged[0].exists())
                self.assertFalse(target.exists())
                self.assertEqual(kernel.SetFileInformationByHandle.call_count, 1)
                self.assertEqual(kernel.SetFileInformationByHandle.call_args.args[1], 4)

    @unittest.skipUnless(os.name == "nt", "real Win32 temporary NTFS fixture")
    def test_native_snapshotted_file_round_trip_and_nonreplace(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / ("out" + SUFFIX)
            self.assertEqual(files.write(path, self.encoded, nullcontext), {"status": "exported"})
            self.assertEqual(parse_file(files.read(path)), self.record)
            self.assertEqual(files.write(path, b"other", nullcontext), {"status": "exists"})
            self.assertEqual(files.read(path), self.encoded)
            with files.open_checked_source(path) as selected:
                self.assertEqual(selected.data, self.encoded)
                with self.assertRaises(PermissionError):
                    path.write_bytes(b"attempt to mutate the held source")
                with self.assertRaises(PermissionError):
                    path.rename(path.with_suffix(".tmp"))
            self.assertEqual(files.read(path), self.encoded)

            self.assertEqual(list(path.parent.glob("*.tmp")), [])

            raced = path.with_name("race" + SUFFIX)
            @contextmanager
            def concurrent_creator():
                raced.write_bytes(b"the other writer wins")
                yield
            try:
                result = files.write(raced, self.encoded, concurrent_creator)
            except PersonalPresetError as error:
                self.assertEqual(str(error), "outcome_unknown")
            else:
                self.assertEqual(result, {"status": "exists"})
            self.assertEqual(raced.read_bytes(), b"the other writer wins")

            stored = PersonalPresetStore(path.parent / "PowerPlanManager" / "PersonalPresets")
            key = stored.save(**self.record)["id"]
            versions = {}
            stored.list(versions=versions)
            preset = stored.directory / (key + ".json")
            original = preset.read_bytes()
            with stored.hold_selected(key, versions[key], open_source=files.open_saved_source):
                with self.assertRaises(PermissionError):
                    preset.write_bytes(b"cannot write the held source")
                with self.assertRaises(PermissionError):
                    preset.rename(preset.with_suffix(".tmp"))
                self.assertEqual(preset.read_bytes(), original)
            self.assertEqual(stored.load(key)["draft"], self.draft)



class DraftFileDesktopTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": temp}))
        self.api = PlanApi.__new__(PlanApi)
        self.api._lock = threading.Lock()
        self.api._desktop_visibility_lock = threading.Lock()
        self.api._desktop_visibility_epoch = 0
        self.api._closing = False
        self.api._desktop_visible = True
        self.api._personal_preset_rebase = migration.RebaseSession(make_timer=Mock())
        self.api._priority_inspector = Mock()
        self.api._grant = self.api._monitor = None
        self.api._monitor_issued_session = 0
        self.api._inventory_issued_session = 0
        self.api._inventory_min_session = 1
        self.api._inventory_active_session = None
        self.api.list_draft_parameters_locally = Mock(return_value=fixture.baseline())
        self.enterContext(patch("desktop.app.api.elevation.is_process_elevated", return_value=False))
        self.enterContext(patch("desktop.app.api.webview.windows", [object()]))
        self.enterContext(patch("desktop.app.api.execute", side_effect=AssertionError("external write forbidden")))
        self.enterContext(patch("desktop.app.api.power_plans.activate", side_effect=AssertionError("plan activation forbidden")))
        self.store = PersonalPresetStore()
        self.enterContext(patch.object(native, "trusted_directory", return_value=self.store.directory))
        self.record = {"name": "工作的个人草案", "draft": fixture.draft(fixture.item(fixture.DISPLAY, 180))}
        self.path = Path(temp) / ("selected" + SUFFIX)
        self.choose = self.enterContext(patch.object(files, "choose", return_value=self.path))
        self.read = self.enterContext(patch.object(files, "open_checked_source", side_effect=self.fixture_source))
        self.inventory = self.enterContext(patch.object(migration, "inventory",
            side_effect=migration.RebaseError("inventory_unverified")))
        self.write = self.enterContext(patch.object(files, "write", side_effect=self.exclusive_fixture_write))
        self.source = self.enterContext(patch.object(files, "open_saved_source",
                                                    side_effect=lambda path: path.open("rb")))

    @staticmethod
    @contextmanager
    def fixture_source(path):
        before = path.stat()
        data = path.read_bytes()
        yield files.DraftFileEvidence((before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size), data)
        after = path.stat()
        if (not os.path.samestat(before, after) or path.read_bytes() != data
                or after.st_mtime_ns != before.st_mtime_ns):
            raise PersonalPresetError("changed")

    @staticmethod
    def exclusive_fixture_write(path, raw, publication):
        try:
            with publication(), path.open("xb") as stream:
                stream.write(raw)
        except FileExistsError:
            return {"status": "exists"}
        return {"status": "exported"}

    def display_round(self):
        self.api._display_changed(False)
        self.api._display_changed(True)

    def ticket(self, key, action):
        return next(row[action + "_ticket"] for row in self.api.list_personal_presets_locally()["items"]
                    if row["id"] == key)

    def test_explicit_export_round_trip_no_replace_or_use_of_other_ticket(self):
        key = self.store.save(**self.record)["id"]
        delete = self.ticket(key, "delete")
        self.assertEqual(self.api.export_personal_preset_file_locally(delete), {"status": "changed"})
        self.choose.assert_not_called()
        ticket = self.ticket(key, "export")
        self.assertEqual(self.api.export_personal_preset_file_locally(ticket), {"status": "exported"})
        self.assertEqual(parse_file(self.path.read_bytes()), self.record)
        self.assertEqual(self.api.export_personal_preset_file_locally(ticket), {"status": "changed"})
        self.path.write_bytes(b"already exists")
        self.assertEqual(self.api.export_personal_preset_file_locally(self.ticket(key, "export")), {"status": "exists"})
        self.assertEqual(self.path.read_bytes(), b"already exists")
        self.assertEqual(self.store.load(key)["draft"], self.record["draft"])
        self.api.list_draft_parameters_locally.assert_not_called()

    def test_cancel_hidden_and_changed_source_never_publishes(self):
        key = self.store.save(**self.record)["id"]
        self.choose.return_value = None
        self.assertEqual(self.api.export_personal_preset_file_locally(self.ticket(key, "export")), {"status": "cancelled"})
        def old_dialog(*args, **kwargs):
            self.display_round()
            return self.path
        self.choose.side_effect = old_dialog
        self.assertEqual(self.api.export_personal_preset_file_locally(self.ticket(key, "export")), {"status": "unavailable"})
        def changed_item(*args, **kwargs):
            (self.store.directory / (key + ".json")).write_bytes(b"changed")
            return self.path
        self.choose.side_effect = changed_item
        self.assertEqual(self.api.export_personal_preset_file_locally(self.ticket(key, "export")), {"status": "changed"})
        self.write.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_source_disappears_or_is_replaced_after_staging_never_publishes(self):
        for removed in (True, False):
            with self.subTest(removed=removed):
                key = self.store.save(**self.record)["id"]
                original = self.store.directory / (key + ".json")
                stage = self.path.with_suffix(".tmp")
                self.source.reset_mock()
                def stage_and_change_source(path, raw, publication):
                    stage.write_bytes(raw)
                    if removed:
                        original.unlink()
                    else:
                        replacement = original.with_suffix(".tmp")
                        replacement.write_bytes(original.read_bytes())
                        os.replace(replacement, original)
                    try:
                        return self.exclusive_fixture_write(path, raw, publication)
                    finally:
                        stage.unlink()  # emulator only; actual writer cleans by handle
                self.write.side_effect = stage_and_change_source
                self.assertEqual(self.api.export_personal_preset_file_locally(self.ticket(key, "export")),
                                 {"status": "changed"})
                self.source.assert_called_once_with(original)
                self.assertFalse(self.path.exists())
                self.assertFalse(stage.exists())
                if not removed:
                    self.assertEqual(self.store.load(key)["draft"], self.record["draft"])

    def test_cleanup_unknown_bridge_result_has_no_path_and_ticket_cannot_retry(self):
        ticket = self.ticket(self.store.save(**self.record)["id"], "export")
        self.write.side_effect = PersonalPresetError("cleanup_unknown")
        self.assertEqual(self.api.export_personal_preset_file_locally(ticket), {"status": "cleanup_unknown"})
        self.assertEqual(self.api.export_personal_preset_file_locally(ticket), {"status": "changed"})
        self.write.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_import_reads_one_selection_then_existing_plan_and_returns_draft_only(self):
        self.path.write_bytes(encode_file(self.record))
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "draft_only", **self.record})
        self.choose.assert_called_once_with(unittest.mock.ANY, exporting=False)
        self.read.assert_called_once_with(self.path)
        self.api.list_draft_parameters_locally.assert_called_once_with(self.record["draft"]["plan_id"])
        self.write.assert_not_called()
        self.assertFalse(self.store.directory.exists())
        self.assertTrue(self.path.exists())

    def test_import_bad_schema_missing_guid_or_wrong_domain_never_saves(self):
        self.path.write_bytes(b"corrupted")
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "invalid_file"})
        self.api.list_draft_parameters_locally.assert_not_called()
        self.path.write_bytes(encode_file(self.record))
        self.api.list_draft_parameters_locally.return_value = dict(status="unavailable", reason="plan_not_found",
                                                                    plan_id=None, settings=[])
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "base_missing"})
        self.api.list_draft_parameters_locally.return_value = fixture.baseline()
        wrong_side_value = fixture.draft(fixture.item(fixture.DISPLAY, 702))
        self.path.write_bytes(encode_file(dict(self.record, draft=wrong_side_value)))
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "parameters_unavailable"})
        self.assertFalse(self.store.directory.exists())

    def test_original_base_import_does_not_publish_after_native_file_scope_hides_and_returns(self):
        self.path.write_bytes(encode_file(self.record))

        @contextmanager
        def late_close(path):
            with self.fixture_source(path) as evidence:
                yield evidence
                self.display_round()

        self.read.side_effect = late_close
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "unavailable"})
        self.write.assert_not_called()

    def test_import_old_dialog_cannot_read_or_fill_the_new_window_round(self):
        def old_picker(*args, **kwargs):
            self.display_round()
            return self.path
        self.choose.side_effect = old_picker
        self.assertEqual(self.api.import_personal_preset_file_locally(), {"status": "unavailable"})
        self.read.assert_not_called()
        self.api.list_draft_parameters_locally.assert_not_called()
