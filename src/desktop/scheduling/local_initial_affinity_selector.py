"""Small native logical-processor picker for the standalone launcher."""

import ctypes as C
from struct import pack

from desktop.scheduling import local_initial_affinity_image as image
from desktop.scheduling.local_initial_affinity_win import _bind

_P, _U32, _I32, _W = C.c_void_p, C.c_uint32, C.c_int32, C.c_wchar_p
_WORD, _LONG_PTR = C.c_size_t, C.c_ssize_t
_COMBO, _CANCEL, _FAILURE, _FIRST_ROW = 110, 1, 2, 1000
_CMD_OK, _CMD_CANCEL = 1, 2
_WM_CLOSE, _WM_INITDIALOG, _WM_COMMAND = 0x10, 0x110, 0x111
_CB_ADDSTRING, _CB_GETCURSEL = 0x143, 0x147


def _text(value):
    return value.encode("utf-16-le") + b"\0\0"


def _dialog_template():
    # Standard (not extended) DLGTEMPLATE; controls start at DWORD boundaries.
    # Popup, caption, system menu, modal frame, font and centered placement.
    result = bytearray(pack("<IIHhhhh", 0x80C808C0, 0, 4, 0, 0, 244, 79))
    result.extend(b"\0" * 4)  # no menu or custom window class
    result.extend(_text("PowerPlanManager · 选择初始逻辑处理器"))
    result.extend(pack("<H", 9) + _text("Segoe UI"))

    def control(style, x, y, w, h, identifier, window_class, title):
        result.extend(b"\0" * (-len(result) % 4))
        result.extend(pack("<IIhhhhHHH", 0x50000000 | style, 0, x, y, w, h, identifier, 0xFFFF, window_class))
        result.extend(_text(title))
        result.extend(b"\0\0")  # no creation data

    control(0, 10, 9, 224, 17, 0xFFFF, 0x82, "选择一个逻辑处理器。只影响本次启动。")
    control(0x00210003, 10, 30, 224, 120, _COMBO, 0x85, "")  # vscroll, tab, dropdown list
    control(0x00010001, 114, 54, 57, 16, _CMD_OK, 0x80, "下一步")
    control(0x00010000, 177, 54, 57, 16, _CMD_CANCEL, 0x80, "取消")
    return bytes(result)


def _check_choices(choices):
    image._require(type(choices) is tuple and 1 <= len(choices) <= 64
                   and all(type(n) is int and 0 <= n < 64 for n in choices)
                   and choices == tuple(sorted(set(choices))))


def _contents(choices, send_item, end, enable_next):
    """Build one modal dialog procedure and a receipt verifier."""
    initialized, failed, recorded = False, False, None

    def finish(hwnd, code):
        nonlocal failed, recorded
        if recorded is None:
            recorded = code
        else:
            failed = True
        try:
            if end(hwnd, code) != 1:
                failed = True
        except Exception:
            failed = True
        return 1

    def dispatch(hwnd, msg, wparam, unused):
        nonlocal initialized, failed
        try:
            if msg == _WM_INITDIALOG and not initialized:
                for row, number in enumerate(choices):
                    label = C.create_unicode_buffer(f"逻辑处理器 {number}")
                    image._require(send_item(hwnd, _COMBO, _CB_ADDSTRING, 0, C.addressof(label)) == row)
                image._require(enable_next(hwnd, False))
                initialized = True
                return 1
            if msg == _WM_CLOSE or (msg == _WM_COMMAND and (wparam & 0xFFFF) == _CMD_CANCEL):
                return finish(hwnd, _CANCEL)
            if msg == _WM_COMMAND and initialized and (wparam & 0xFFFF) == _COMBO and wparam >> 16 == 1:
                row = send_item(hwnd, _COMBO, _CB_GETCURSEL, 0, 0)
                image._require(enable_next(hwnd, 0 <= row < len(choices)))
                return 1
            if msg == _WM_COMMAND and initialized and (wparam & 0xFFFF) == _CMD_OK:
                row = send_item(hwnd, _COMBO, _CB_GETCURSEL, 0, 0)
                if 0 <= row < len(choices):
                    return finish(hwnd, _FIRST_ROW + row)
                return 1
        except Exception:
            # Don't let ctypes swallow an exception and accidentally accept
            # an earlier/equivalent modal return value.
            failed = True
            finish(hwnd, _FAILURE)
            return 1
        return 0

    def result(raw):
        image._require(initialized and not failed and recorded is not None and raw == recorded)
        if raw == _CANCEL:
            return None
        image._require(_FIRST_ROW <= raw < _FIRST_ROW + len(choices))
        return choices[raw - _FIRST_ROW]

    return dispatch, result


def choose_processor(choices):
    _check_choices(choices)
    k = C.WinDLL("kernel32.dll", winmode=0x800)
    u = C.WinDLL("user32.dll", winmode=0x800)
    instance = _bind(k, "GetModuleHandleW", _P, _W)(None)
    image._require(image._owned(instance))
    proc = C.WINFUNCTYPE(_LONG_PTR, _P, _U32, _WORD, _LONG_PTR)
    dialog = _bind(u, "DialogBoxIndirectParamW", _LONG_PTR, _P, _P, _P, proc, _LONG_PTR)
    send = _bind(u, "SendDlgItemMessageW", _LONG_PTR, _P, _I32, _U32, _WORD, _LONG_PTR)
    end = _bind(u, "EndDialog", _I32, _P, _LONG_PTR)
    get_item = _bind(u, "GetDlgItem", _P, _P, _I32)
    enable = _bind(u, "EnableWindow", _I32, _P, _I32)
    is_enabled = _bind(u, "IsWindowEnabled", _I32, _P)

    def enable_next(hwnd, value):
        handle = get_item(hwnd, _CMD_OK)
        if not image._owned(handle):
            return False
        enable(handle, value)
        return is_enabled(handle) == int(value)

    dispatch, result = _contents(choices, send, end, enable_next)
    raw = _dialog_template()
    aligned = (_U32 * ((len(raw) + 3) // 4))()
    C.memmove(aligned, raw, len(raw))
    retain = proc(dispatch)
    return result(dialog(instance, aligned, None, retain, 0))
