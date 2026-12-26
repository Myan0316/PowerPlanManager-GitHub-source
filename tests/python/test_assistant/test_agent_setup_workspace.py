"""The optional picker only resolves the selected conventional local layout."""

from contextlib import contextmanager
import ctypes
import os
import stat
from pathlib import Path, PureWindowsPath
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401
from desktop.assistant import agent_setup_workspace as agent
from desktop.app.api import PlanApi


def create_layout(root):
    for name in ("src/core", "src/desktop", ".venv/Scripts"):
        (root / name).mkdir(parents=True, exist_ok=True)
    for name in ("requirements-agent.txt", "src/query_cli.py", "src/query_mcp.py", ".venv/pyvenv.cfg",
                 ".venv/Scripts/python.exe"):
        (root / name).write_bytes(b"metadata only; never run or import these fixture bytes")
    return root / ".venv/Scripts/python.exe", root / "src/query_mcp.py"


@contextmanager
def observed_native(root, physical, *, blocked_path=None, attributes=0, report_named=True,
                    fail_index=None, close_raises=False, search_failure=None):
    """Emulate the native packet with exact paths, backed by an owned fixture."""
    opened, metadata, resolved, closed, ids = [], [], [], [], {}
    searched, find_closed = [], []

    def values(path):
        if path in root.parents:
            return 0x10, 0, 1
        fixture = physical.joinpath(*path.relative_to(root).parts)
        info = fixture.lstat()
        attrs = (0x10 if stat.S_ISDIR(info.st_mode) else 0x400 if stat.S_ISLNK(info.st_mode) else 0)
        return attrs, info.st_size, info.st_nlink

    def find_one(name, output):
        if "*" in name or "?" in name:
            raise AssertionError("must not scan a wildcard")
        path = PureWindowsPath(name)
        attrs, _, _ = values(path)
        handle = 500 + len(searched)
        searched.append((handle, path))
        data = ctypes.cast(output, ctypes.POINTER(agent.W.WIN32_FIND_DATAW)).contents
        data.cFileName = path.name
        data.dwFileAttributes = attrs | (attributes if report_named and path == blocked_path else 0)
        return handle

    def close_search(handle):
        if handle in find_closed:
            raise AssertionError("search handle closed twice")
        find_closed.append(handle)
        return int(search_failure is None or handle != 500 + search_failure)

    def open_one(path, access, sharing, flags):
        if not path.is_absolute() or access != 0x80 or sharing != 3 or flags & 0x00300000 != 0x00300000:
            raise AssertionError("path selection may only open no-recall metadata")
        if not searched or searched[-1][1] != path or searched[-1][0] not in find_closed:
            raise AssertionError("named metadata must already be checked and its search closed")
        entry = values(path)
        handle = 100 + len(opened)
        opened.append((handle, path, flags))
        ids[handle] = path, entry
        return handle

    def get_info(handle, path):
        actual, (attrs, size, links) = ids[handle]
        if path != actual:
            raise AssertionError("metadata handle mismatch")
        metadata.append(path)
        return SimpleNamespace(dwFileAttributes=attrs | (attributes if path == blocked_path else 0),
                               nFileSizeHigh=0, nFileSizeLow=size, nNumberOfLinks=links)

    def final_name(handle, path):
        if ids[handle][0] != path:
            raise AssertionError("name handle mismatch")
        resolved.append(path)
        return str(path)

    def close(handle):
        if handle in closed:
            raise AssertionError("numeric handle closed twice")
        closed.append(handle)
        if fail_index is not None and handle == 100 + fail_index:
            if close_raises:
                raise OSError("declined native close")
            return 0
        return 1

    kernel = SimpleNamespace(GetDriveTypeW=Mock(return_value=3), CloseHandle=Mock(side_effect=close),
                             FindFirstFileW=Mock(side_effect=find_one), FindClose=Mock(side_effect=close_search))
    with patch.object(agent, "os", SimpleNamespace(name="nt", path=os.path)), \
         patch.object(agent.startup, "_kernel", return_value=kernel), patch.object(agent, "_open", side_effect=open_one), \
         patch.object(agent.startup, "_handle_info", side_effect=get_info), \
         patch.object(agent.startup, "_final_path", side_effect=final_name), \
         patch.object(agent, "_ntfs", return_value=True), patch.object(agent, "_CLEANUP_UNCONFIRMED", threading.Event()):
        yield opened, metadata, resolved, closed, searched, find_closed


class WorkspaceMetadataTests(unittest.TestCase):
    def test_picker_takes_exactly_one_absolute_plain_folder(self):
        window = SimpleNamespace(create_file_dialog=Mock())
        with patch.object(agent, "os", SimpleNamespace(name="nt")), patch.object(agent, "Path", PureWindowsPath), \
             patch.object(agent, "webview", SimpleNamespace(FileDialog=SimpleNamespace(FOLDER="folder"))):
            for value in (None, [], ()):
                window.create_file_dialog.return_value = value
                self.assertIsNone(agent.choose_directory(window))
            for untrusted in (
                r"C:\repo", (r"C:repo",), (r"\\server\repo",), (r"C:\repo\..\sub",), (r"C:\NUL\repo",),
                (r"C:\repo:stream",), ("C:\\x\u202ey",), (r"C:\repo", r"C:\another"),
            ):
                window.create_file_dialog.return_value = untrusted
                with self.assertRaisesRegex(agent.WorkspaceError, "unsupported_path"):
                    agent.choose_directory(window)
            window.create_file_dialog.return_value = ("C:\\本机\\PowerPlanManager",)
            self.assertEqual(agent.choose_directory(window), PureWindowsPath("C:\\本机\\PowerPlanManager"))
            window.create_file_dialog.assert_called_with("folder", allow_multiple=False)

    def test_checks_fixed_paths_and_does_not_search_nested_or_venv_alternatives(self):
        root = PureWindowsPath(r"C:\Local\PowerPlanManager")
        with tempfile.TemporaryDirectory() as temp:
            physical = Path(temp)
            create_layout(physical / "nested")
            with observed_native(root, physical):
                with self.assertRaisesRegex(agent.WorkspaceError, "layout_not_found"):
                    agent._fixed_files(root)
            create_layout(physical)
            with observed_native(root, physical) as (opened, _, _, closed, searches, starts_closed):
                self.assertEqual(agent._fixed_files(root), (root / ".venv/Scripts/python.exe", root / "src/query_mcp.py"))
                self.assertEqual(closed, list(reversed([handle for handle, _, _ in opened])))
                self.assertEqual(starts_closed, [handle for handle, _ in searches])
            command = physical / ".venv/Scripts/python.exe"
            command.rename(command.with_name("other-python.exe"))
            with observed_native(root, physical):
                with self.assertRaisesRegex(agent.WorkspaceError, "layout_not_found"):
                    agent._fixed_files(root)

    @unittest.skipIf(os.name == "nt", "creating symlinks may require Windows privilege")
    def test_link_is_not_followed_or_accepted(self):
        root = PureWindowsPath(r"C:\Local\PowerPlanManager")
        with tempfile.TemporaryDirectory() as temp:
            physical = Path(temp)
            command, script = create_layout(physical)
            script.unlink()
            script.symlink_to(command)
            with observed_native(root, physical) as (opened, _, resolved, closed, searches, find_closed):
                with self.assertRaisesRegex(agent.WorkspaceError, "unsupported_path"):
                    agent._fixed_files(root)
                self.assertNotIn(root / "src/query_mcp.py", resolved)
                self.assertNotIn(root / "src/query_mcp.py", [path for _, path, _ in opened])
                self.assertEqual(closed, list(reversed([handle for handle, _, _ in opened])))
                self.assertEqual(find_closed, [handle for handle, _ in searches])

    def test_offline_recall_or_reparse_directories_stop_before_resolution_descendants_or_files(self):
        root = PureWindowsPath(r"C:\Local\PowerPlanManager")
        denied = (root.parent, root, root / "src", root / ".venv", root / ".venv/Scripts",
                  root / "src/core", root / "src/desktop")
        with tempfile.TemporaryDirectory() as temp:
            physical = Path(temp)
            create_layout(physical)
            for blocked in denied:
                for flag in (0x1000, 0x40000, 0x400000, 0x400):
                    for report_named in (True, False):
                        with self.subTest(blocked=blocked, flag=flag, in_lookup=report_named), observed_native(
                                root, physical, blocked_path=blocked, attributes=flag, report_named=report_named
                                ) as (opened, attrs, resolved, closed, searches, find_closed):
                            with self.assertRaisesRegex(agent.WorkspaceError, "unsupported_path"):
                                agent.check_workspace(root)
                            self.assertEqual(searches[-1][1], blocked)
                            self.assertEqual(find_closed, [handle for handle, _ in searches])
                            self.assertEqual(attrs, [path for _, path, _ in opened])
                            if report_named:
                                self.assertNotIn(blocked, attrs, "never even open a known placeholder")
                            else:
                                self.assertEqual(attrs[-1], blocked, "late metadata is rechecked at the handle")
                            self.assertNotIn(blocked, resolved)
                            self.assertTrue(all(flags == 0x02300000 for _, _, flags in opened))
                            self.assertEqual(closed, list(reversed([handle for handle, _, _ in opened])))

    def test_close_failure_never_returns_paths_keeps_draining_and_blocks_new_picker(self):
        root = PureWindowsPath(r"C:\Local\PowerPlanManager")
        with tempfile.TemporaryDirectory() as temp:
            physical = Path(temp)
            create_layout(physical)
            for fail_index, close_raises in ((0, False), (3, True), (11, False)):
                with self.subTest(fail_index=fail_index, close_raises=close_raises), observed_native(
                        root, physical, fail_index=fail_index, close_raises=close_raises) as (opened, _, _, closed, searches, find_closed):
                    with self.assertRaisesRegex(agent.WorkspaceError, "cleanup_unconfirmed"):
                        agent.check_workspace(root)
                    handles = [handle for handle, _, _ in opened]
                    self.assertIn(100 + fail_index, handles)
                    self.assertEqual(closed, list(reversed(handles)))
                    self.assertEqual(find_closed, [handle for handle, _ in searches])
                    window = SimpleNamespace(create_file_dialog=Mock())
                    with self.assertRaisesRegex(agent.WorkspaceError, "cleanup_unconfirmed"):
                        agent.choose_directory(window)
                    window.create_file_dialog.assert_not_called()

    def test_find_close_failure_stops_before_opening_that_name_and_releases_prior_handles(self):
        root = PureWindowsPath(r"C:\Local\PowerPlanManager")
        with tempfile.TemporaryDirectory() as temp:
            physical = Path(temp)
            create_layout(physical)
            with observed_native(root, physical, search_failure=3) as (opened, _, _, closed, searches, find_closed):
                with self.assertRaisesRegex(agent.WorkspaceError, "cleanup_unconfirmed"):
                    agent.check_workspace(root)
                self.assertEqual(len(searches), 4)
                self.assertEqual(find_closed, [handle for handle, _ in searches])
                self.assertEqual(len(opened), 3)
                self.assertEqual(closed, list(reversed([handle for handle, _, _ in opened])))
                self.assertNotIn(searches[-1][1], [path for _, path, _ in opened])

    @unittest.skipUnless(os.name == "nt", "actual fixed NTFS folder metadata")
    def test_native_metadata_only_fixture(self):
        with tempfile.TemporaryDirectory(prefix="ppm-agent-setup-") as temp:
            root = Path(temp).resolve()
            command, script = create_layout(root)
            self.assertEqual(agent.check_workspace(root), {
                "status": "paths_found", "connection": "not_checked", "command": str(command), "script": str(script)
            })


class WorkspaceBridgeTests(unittest.TestCase):
    def setUp(self):
        self.api = PlanApi.__new__(PlanApi)
        self.api._lock = threading.Lock()
        self.api._closing = False
        self.api._desktop_visibility_lock = threading.Lock()
        self.api._desktop_visibility_epoch = 0
        self.api._desktop_visible = True
        self.api._priority_inspector = Mock()
        self.api._grant = self.api._monitor = None
        self.api._monitor_issued_session = 0
        self.api._inventory_issued_session = 0
        self.api._inventory_min_session = 1
        self.api._inventory_active_session = None
        self.window = object()
        self.enterContext(patch("desktop.app.api.webview.windows", [self.window]))
        self.choose = self.enterContext(patch.object(agent, "choose_directory", return_value=object()))
        self.found = {"status": "paths_found", "connection": "not_checked",
                      "command": r"C:\chosen\.venv\Scripts\python.exe", "script": r"C:\chosen\src\query_mcp.py"}
        self.check = self.enterContext(patch.object(agent, "check_workspace", return_value=self.found))

    def hidden_round(self):
        self.api._display_changed(False)
        self.api._display_changed(True)

    def test_success_returns_only_requested_paths_after_explicit_picker(self):
        self.check.return_value = dict(self.found, diagnostic="should stay local")
        self.assertEqual(self.api.select_agent_setup_workspace_locally(), self.found)
        self.choose.assert_called_once_with(self.window)
        self.check.assert_called_once_with(self.choose.return_value)
        with self.assertRaises(TypeError):
            self.api.select_agent_setup_workspace_locally(r"C:\untrusted")

    def test_cancel_never_reads_and_return_during_old_ui_epoch_is_suppressed(self):
        self.choose.return_value = None
        self.assertEqual(self.api.select_agent_setup_workspace_locally(),
                         {"status": "cancelled", "connection": "not_checked"})
        self.check.assert_not_called()
        def stale_picker(_):
            self.hidden_round()
            return object()
        self.choose.side_effect = stale_picker
        self.assertEqual(self.api.select_agent_setup_workspace_locally(),
                         {"status": "unavailable", "connection": "not_checked"})
        self.check.assert_not_called()
        self.choose.side_effect = None
        self.choose.return_value = object()
        def stale_metadata(_):
            self.hidden_round()
            return self.found
        self.check.side_effect = stale_metadata
        self.assertEqual(self.api.select_agent_setup_workspace_locally(),
                         {"status": "unavailable", "connection": "not_checked"})

    def test_native_failure_is_redacted(self):
        self.check.side_effect = OSError(r"C:\private\secret")
        self.assertEqual(self.api.select_agent_setup_workspace_locally(),
                         {"status": "unavailable", "connection": "not_checked"})
