"""Read-only active display-path inventory.

QueryDisplayConfig supplies the path/model indices, DisplayConfigGetDeviceInfo
supplies the identity evidence. Never return a device path, adapter LUID,
EDID serial, or target ID. No EDID size/rate guessing from model names.
"""

import ctypes as C
import os


MAX_PATHS = 128
MAX_MODES = 512
_MAX_ATTEMPTS = 3
_ACTIVE = 2  # QDC_ONLY_ACTIVE_PATHS (legacy full mode index)
_INSUFFICIENT_BUFFER = 122
_INVALID_MODE_INDEX = 0xFFFFFFFF
_U32 = C.c_uint32
_I32 = C.c_int32
_U16 = C.c_uint16


class Luid(C.Structure):
    _fields_ = [("low", _U32), ("high", _I32)]


class Rational(C.Structure):
    _fields_ = [("numerator", _U32), ("denominator", _U32)]


class Region(C.Structure):
    _fields_ = [("width", _U32), ("height", _U32)]


class Point(C.Structure):
    _fields_ = [("x", _I32), ("y", _I32)]


class Rect(C.Structure):
    _fields_ = [("left", _I32), ("top", _I32), ("right", _I32), ("bottom", _I32)]


class SourceMode(C.Structure):
    _fields_ = [("width", _U32), ("height", _U32), ("pixel_format", _U32), ("position", Point)]


class SignalInfo(C.Structure):
    _fields_ = [("pixel_rate", C.c_uint64), ("h_sync", Rational), ("v_sync", Rational),
                ("active", Region), ("total", Region), ("standard", _U32), ("scanline", _U32)]


class TargetMode(C.Structure):
    _fields_ = [("signal", SignalInfo)]


class DesktopImage(C.Structure):
    _fields_ = [("source", Point), ("region", Rect), ("clip", Rect)]


class Modes(C.Union):
    _fields_ = [("source", SourceMode), ("target", TargetMode), ("desktop", DesktopImage)]


class Mode(C.Structure):
    _fields_ = [("kind", _U32), ("id", _U32), ("adapter", Luid), ("data", Modes)]


class SourcePath(C.Structure):
    _fields_ = [("adapter", Luid), ("id", _U32), ("mode_index", _U32), ("status", _U32)]


class TargetPath(C.Structure):
    _fields_ = [("adapter", Luid), ("id", _U32), ("mode_index", _U32), ("technology", _U32),
                ("rotation", _U32), ("scaling", _U32), ("refresh", Rational), ("scanline", _U32),
                ("available", _I32), ("status", _U32)]


class PathInfo(C.Structure):
    _fields_ = [("source", SourcePath), ("target", TargetPath), ("flags", _U32)]


class DeviceHeader(C.Structure):
    _fields_ = [("kind", _U32), ("size", _U32), ("adapter", Luid), ("id", _U32)]


class TargetName(C.Structure):
    # WCHAR is UTF-16, not host-platform ctypes.c_wchar.
    _fields_ = [("header", DeviceHeader), ("flags", _U32), ("technology", _U32),
                ("edid_manufacturer", _U16), ("edid_product", _U16), ("connector", _U32),
                ("friendly", _U16 * 64), ("device_path", _U16 * 128)]


class DisplayUnavailable(RuntimeError):
    pass


def _key(endpoint):
    return (endpoint.adapter.high, endpoint.adapter.low, endpoint.id)


def _utf16(array):
    try:
        return bytes(array).decode("utf-16-le").split("\x00", 1)[0]
    except UnicodeError:
        return ""


def _dimension(width, height):
    return f"{width} × {height}" if 0 < width <= 100000 and 0 < height <= 100000 else None


def _rate(value):
    if value.numerator and value.denominator:
        hz = value.numerator / value.denominator
        if 0 < hz <= 10000:
            return hz
    return None


def _mode(endpoint, modes, kind):
    idx = endpoint.mode_index
    if idx == _INVALID_MODE_INDEX or idx >= len(modes):
        return None
    mode = modes[idx]
    return mode if mode.kind == kind and _key(mode) == _key(endpoint) else None


def _name_evidence(name, target):
    if name is None or name.header.kind != 2 or name.header.size != C.sizeof(TargetName):
        return None
    if _key(name.header) != _key(target) or name.technology != target.technology:
        return None
    path = _utf16(name.device_path)
    # Windows' monitor device interface is an internal correlation key only.
    # Non-monitor paths/devices cannot prove EDID association.
    if not path.casefold().startswith("\\\\?\\display#") or not path:
        return None
    edid = bool(name.flags & 4) and bool(name.edid_manufacturer) and bool(name.edid_product)
    friendly = _utf16(name.friendly).strip() if edid and name.flags & 1 and not name.flags & 2 else ""
    return (path.casefold(), edid, friendly or None)


def project_displays(paths, modes, names):
    if len(paths) > MAX_PATHS or len(modes) > MAX_MODES:
        raise DisplayUnavailable("display_path_limit")
    rows = []
    seen = set()
    origin_sources = []
    for path in paths:
        if not path.flags & 1 or path.target.available != 1:
            raise DisplayUnavailable("display_mapping_unconfirmed")
        target_key = _key(path.target)
        if target_key in seen:
            raise DisplayUnavailable("display_mapping_unconfirmed")
        seen.add(target_key)
        source_mode = _mode(path.source, modes, 1)
        target_mode = _mode(path.target, modes, 2)
        source = source_mode.data.source if source_mode is not None else None
        signal = target_mode.data.target.signal if target_mode is not None else None
        identity = _name_evidence(names.get(target_key), path.target)
        if source is not None and source.position.x == source.position.y == 0:
            origin_sources.append(_key(path.source))
        rows.append({
            "_identity": identity[0] if identity else None,
            "_source": _key(path.source),
            "_source_available": source is not None,
            "model": identity[2] if identity else None,
            "edid_identity": True if identity and identity[1] else None,
            "current_resolution": _dimension(source.width, source.height) if source is not None else None,
            "signal_resolution": _dimension(signal.active.width, signal.active.height) if signal is not None else None,
            "current_refresh_rate": _rate(path.target.refresh),
            "signal_refresh_rate": _rate(signal.v_sync) if signal is not None else None,
            "primary": None, "physical_size": None,
        })
    # Clones share a primary source and must not be reported as a specific
    # unique primary physical panel. Duplicate device paths are ambiguous.
    identities = [row["_identity"] for row in rows if row["_identity"] is not None]
    if len(set(identities)) != len(identities):
        raise DisplayUnavailable("display_mapping_unconfirmed")
    if origin_sources and all(row["_source_available"] for row in rows):
        origins = set(origin_sources)
        if len(origins) == 1 and origin_sources.count(origin_sources[0]) == 1:
            for row in rows:
                row["primary"] = row["_source"] in origins
    for row in rows:
        del row["_identity"], row["_source"], row["_source_available"]
    return rows


def _read_graph(user):
    sizes = user.GetDisplayConfigBufferSizes
    sizes.argtypes = [_U32, C.POINTER(_U32), C.POINTER(_U32)]
    sizes.restype = _I32
    query = user.QueryDisplayConfig
    query.argtypes = [_U32, C.POINTER(_U32), C.POINTER(PathInfo),
                      C.POINTER(_U32), C.POINTER(Mode), C.c_void_p]
    query.restype = _I32
    for _ in range(_MAX_ATTEMPTS):
        path_count, mode_count = _U32(), _U32()
        rc = sizes(_ACTIVE, C.byref(path_count), C.byref(mode_count))
        if rc:
            raise DisplayUnavailable("permission_denied" if rc == 5 else "display_provider_failed")
        if path_count.value > MAX_PATHS or mode_count.value > MAX_MODES:
            raise DisplayUnavailable("display_path_limit")
        if not path_count.value:
            return [], []
        paths = (PathInfo * path_count.value)()
        modes = (Mode * mode_count.value)()
        rc = query(_ACTIVE, C.byref(path_count), paths, C.byref(mode_count), modes, None)
        if rc == _INSUFFICIENT_BUFFER:
            continue
        if rc:
            raise DisplayUnavailable("permission_denied" if rc == 5 else "display_provider_failed")
        if path_count.value > len(paths) or mode_count.value > len(modes):
            raise DisplayUnavailable("display_mapping_unconfirmed")
        return list(paths)[:path_count.value], list(modes)[:mode_count.value]
    raise DisplayUnavailable("display_mapping_unconfirmed")


def _read_names(user, paths):
    read = user.DisplayConfigGetDeviceInfo
    read.argtypes = [C.POINTER(DeviceHeader)]
    read.restype = _I32
    result = {}
    for path in paths:
        name = TargetName()
        name.header.kind = 2  # DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
        name.header.size = C.sizeof(TargetName)
        name.header.adapter = path.target.adapter
        name.header.id = path.target.id
        if read(C.cast(C.byref(name), C.POINTER(DeviceHeader))) == 0:
            result[_key(path.target)] = name
    return result


def read_displays():
    if os.name != "nt":
        raise DisplayUnavailable("unsupported_platform")
    try:
        user = C.WinDLL("user32.dll", winmode=0x800)
        paths, modes = _read_graph(user)
        names = _read_names(user, paths)
        # Recheck the graph and the target identity evidence across collection.
        later_paths, later_modes = _read_graph(user)
        later_names = _read_names(user, later_paths)
        if ([bytes(p) for p in paths] != [bytes(p) for p in later_paths]
                or [bytes(m) for m in modes] != [bytes(m) for m in later_modes]
                or {k: bytes(v) for k,v in names.items()} != {k: bytes(v) for k,v in later_names.items()}):
            raise DisplayUnavailable("display_mapping_unconfirmed")
        return project_displays(paths, modes, names)
    except (AttributeError, OSError):
        raise DisplayUnavailable("display_provider_failed") from None
