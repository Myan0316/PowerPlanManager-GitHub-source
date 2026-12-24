"""Private fixed-local image proof for explicitly selected rule executables.

No process launch, write access, path scanning or renderer-supplied proof.
The file identity describes the currently pinned local executable, not
authenticity, loaded bytes or a process's DLLs.
"""
from contextlib import contextmanager
import ctypes as C
import ntpath
from threading import Event

from core.platform.local_executable_identity import fingerprint
from desktop.rules import rule_profile_win_interactive as interactive
from desktop.rules import rule_profile_win_token as token
from desktop.scheduling import local_initial_affinity_image as image
from desktop.scheduling import local_initial_affinity_token as admission

_CLEANUP_UNKNOWN = Event()
_FAILURE = (image._Rejected, AttributeError, OSError, RuntimeError, TypeError, ValueError, C.ArgumentError)


def ordinary_caller(apis):
    try:
        caller = admission._observe_ordinary(apis)
        session = interactive.read_interactive_session()
        state = session._observation
        if (caller is not None and session.status is interactive.InteractiveReadStatus.OBSERVED
                and state is not None and state.process_session == caller.session
                and state.active_session and state.visible_station and state.input_desktop):
            return caller
    except (_FAILURE + (token._Rejected,)):
        pass
    return None


class PinnedLocalExecutable:
    def __init__(self, kernel, path):
        self.kernel = kernel
        self._selected = None
        if _CLEANUP_UNKNOWN.is_set():
            raise OSError("Local rule identity cleanup is unconfirmed.")
        image._bind_readonly_kernel(kernel)
        system = kernel.GetSystemWindowsDirectoryW
        system.argtypes, system.restype = [C.c_wchar_p, C.c_uint32], C.c_uint32
        root = C.create_unicode_buffer(1024)
        size = system(root, len(root))
        image._require(3 < size < len(root) and root[size] == "\0")
        normalized = ntpath.normcase(path)
        image._require(not normalized.startswith(ntpath.normcase(root[:size]) + "\\")
                       and not ntpath.basename(normalized).startswith("powerplanmanager"))
        try:
            self._selected = image._open_image(kernel, path, require_close=True)
        except image._CleanupUnconfirmed:
            _CLEANUP_UNKNOWN.set()
            raise
        try:
            self.path = self._selected.proof.dos
            self.fingerprint = fingerprint(kernel, self._selected)
            image._require(self.verify())
        except BaseException:
            if not self.close():
                raise OSError("Local rule image cleanup is unconfirmed.") from None
            raise

    def verify(self):
        if self._selected is None or _CLEANUP_UNKNOWN.is_set():
            return False
        try:
            image._unchanged(self.kernel, self._selected)
            return fingerprint(self.kernel, self._selected) == self.fingerprint
        except _FAILURE:
            return False

    def matches_process(self, process):
        if not self.verify():
            return False
        path, size = C.create_unicode_buffer(512), C.c_uint32(512)
        return bool(self.kernel.QueryFullProcessImageNameW(process, 1, path, C.byref(size)) == 1
                    and 0 < size.value < len(path) and path[size.value] == "\0"
                    and path[:size.value] == self._selected.proof.native_path)

    def close(self):
        selected, self._selected = self._selected, None
        if selected is not None and not image._close(self.kernel, selected.handles):
            _CLEANUP_UNKNOWN.set()
            return False
        return not _CLEANUP_UNKNOWN.is_set()


@contextmanager
def hold_picked_executable(path):
    apis = token._windows_apis()
    caller = ordinary_caller(apis)
    if caller is None:
        raise ValueError("当前 Windows 用户会话无法核对。")
    selected = PinnedLocalExecutable(apis.kernel, path)
    try:
        if ordinary_caller(apis) != caller or not selected.verify():
            raise ValueError("本机程序身份变化。")
        yield selected, lambda: ordinary_caller(apis) == caller and selected.verify()
    finally:
        if not selected.close():
            raise OSError("本机程序绑定读取清理未确认。")
