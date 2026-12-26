"""A redacted hardware-view PNG, never a desktop capture or renderer image upload."""
import base64
from contextlib import contextmanager
import ctypes as C
from datetime import datetime, timezone
from math import isfinite
import struct
import re
from threading import Lock
from time import monotonic, time_ns
from uuid import uuid4
import zlib

from core.monitoring.monitor_metrics import MAX_SAMPLE_AGE_MS
from core.power.personal_preset_store import PersonalPresetError

_WIDTH = 920
_MAX_LINES = 32
_MAX_PNG = 1024 * 1024
_TTL = 60
_CATEGORIES = {"system":"系统", "cpu":"处理器", "board":"主板", "bios":"BIOS",
               "memory":"内存", "disks":"存储", "adapters":"显卡", "monitors":"显示器"}
# Free-form provider strings (including model/slot labels) do not enter the
# image by default; model/serial-like values cannot safely be distinguished.
_FIELDS = {"physical_cores":("物理核心","count"), "logical_processors":("逻辑处理器","count"),
           "reported_installed_capacity":("已安装内存","bytes"), "reported_module_count":("内存条数","count"),
           "reported_slots":("插槽数","count"), "capacity":("容量","bytes"),
           "configured_clock_reported":("配置时钟（系统报告）","MHz")}
_METRICS = {("cpu.total","utilization","%","windows.system_times"): "CPU 利用率",
            ("cpu.total","mean_frequency","GHz","windows.processor_frequency"): "CPU 平均频率",
            ("cpu.total","peak_frequency","GHz","windows.processor_frequency"): "CPU 峰值频率",
            ("battery","charge","%","windows.power_status"): "电池电量",
            ("system.thermal_zone","temperature","°C","windows.thermal_zone"): "系统热区温度（非 CPU 封装）"}
_GPU_METRICS = {("kernel_utilization","%","nvidia.nvml"): "核心利用率",
                ("busiest_engine_utilization","%","windows.pdh_gpu_engine"): "最忙引擎利用率",
                ("temperature","°C","nvidia.nvml"): "温度",
                ("graphics_clock","MHz","nvidia.nvml"): "频率",
                ("power","W","nvidia.nvml"): "功耗"}
_FAILURE = (AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError, C.ArgumentError)


def _number(value):
    return type(value) in (int, float) and isfinite(value) and 0 <= value <= 2**53-1


def _stamp(value):
    if type(value) is not int or not 0 <= value <= 253402300799999:
        return "时间未核实"
    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _facts(fields):
    parts = []
    if type(fields) is not dict:
        return parts
    for key, (label, unit) in _FIELDS.items():
        row = fields.get(key)
        if (type(row) is not dict or row.get("status") != "available"
                or row.get("unit") != unit or not _number(row.get("value"))):
            continue
        value = row["value"]
        if unit == "bytes":
            shown = f"{value / 1024**3:.2f} GiB"
        elif unit == "count":
            shown = str(int(value))
        else:
            shown = f"{value:g} {unit}"
        parts.append(f"{label} {shown}")
    battery = fields.get("battery_present")
    if type(battery) is dict and battery.get("status") == "available" and type(battery.get("value")) is bool:
        parts.append("有电池" if battery["value"] else "无电池")
    power = fields.get("power_source")
    if type(power) is dict and power.get("status") == "available":
        if power.get("value") in ("ac", "battery"):
            parts.append("接通电源" if power["value"] == "ac" else "使用电池")
    return parts


def _lines(summary, reading, now):
    lines = ["PowerPlanManager · 脱敏硬件视图", f"生成时间：{_stamp(now)}",
             "仅本机硬件摘要与新鲜传感器值；不含设备标识、自由文本或桌面画面。"]
    facts = 0
    if (type(summary) is dict and summary.get("schema_version") == 1
            and summary.get("status") in ("available", "partial")
            and type(summary.get("categories")) is list):
        rows = {row.get("category"): row for row in summary["categories"][:32]
                if type(row) is dict and row.get("category") in _CATEGORIES}
        for category, label in _CATEGORIES.items():
            row = rows.get(category)
            if row is None or row.get("status") not in ("available", "partial"):
                lines.append(label + "：未读取"); continue
            devices = row.get("devices")
            count = len(devices) if type(devices) is list and len(devices) <= 64 else None
            parts = _facts(row.get("summary"))
            if count is not None:
                parts.append(f"系统报告 {count} 个设备")
            lines.append(label + "：" + (" · ".join(parts) if parts else "部分信息未纳入脱敏图"))
            facts += bool(parts)
            if type(devices) is list and category in ("memory", "disks"):
                for index, device in enumerate(devices[:3], 1):
                    fields = _facts(device)
                    if fields:
                        lines.append(f"  设备 {index}：" + " · ".join(fields))
                        facts += 1
                if len(devices) > 3:
                    lines.append("  其余设备细节不在此摘要图中。")
            lines.append("  数据时间：" + _stamp(row.get("completed_at_ms")))
    if len(lines) > 22:
        lines = lines[:21] + ["其余设备明细请在硬件信息页查看。"]
    sensor = reading.get("sensorSnapshot") if type(reading) is dict else None
    lines.append("实时读数（生成时）")
    if type(sensor) is dict and sensor.get("status") == "available" and type(sensor.get("metrics")) is list:
        for row in sensor["metrics"][:64]:
            if type(row) is not dict or row.get("status") != "available":
                continue
            key = tuple(row.get(k) for k in ("target","metric","unit","source"))
            label = _METRICS.get(key) if all(type(x) is str for x in key) else None
            gpu = re.fullmatch(r"gpu\.observation\.([1-9]|[12][0-9]|3[0-2])",key[0]) if type(key[0]) is str else None
            if gpu and all(type(x) is str for x in key[1:]) and key[1:] in _GPU_METRICS:
                label = "GPU 观测 " + gpu.group(1) + " · " + _GPU_METRICS[key[1:]]
            at, value = row.get("observed_at_ms"), row.get("value")
            if (label and type(at) is int and 0 <= now - at <= MAX_SAMPLE_AGE_MS
                    and type(value) in (int, float) and isfinite(value) and abs(value) <= 100000):
                lines.append(f"{label}：{value:g} {row['unit']} · {_stamp(at)}")
                facts += 1
    lines.append("CPU 封装温度：此图未包含。")
    return tuple(lines[:_MAX_LINES - 1] + (["其余明细请在硬件信息页查看。"] if len(lines) >= _MAX_LINES else [])) if facts else ()


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind+data))


def _png(rgb, width, height):
    if width != _WIDTH or not 64 <= height <= 1500 or len(rgb) != width*height*3:
        raise ValueError("invalid raster")
    stride = width*3
    rows = b"".join(b"\0" + rgb[i:i+stride] for i in range(0,len(rgb),stride))
    result = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0))
              + _chunk(b"IDAT",zlib.compress(rows)) + _chunk(b"IEND",b""))
    if len(result) > _MAX_PNG:
        raise ValueError("image oversized")
    return result


def _validate_png(raw, width, height):
    if (type(raw) is not bytes or not 57 <= len(raw) <= _MAX_PNG or width != _WIDTH
            or type(height) is not int or not 64 <= height <= 1500
            or raw[:8] != b"\x89PNG\r\n\x1a\n"):
        return False
    offset, expected, payload = 8, [b"IHDR", b"IDAT", b"IEND"], None
    for kind in expected:
        if offset + 12 > len(raw): return False
        size = struct.unpack_from(">I",raw,offset)[0]
        end = offset + 12 + size
        if end > len(raw) or raw[offset+4:offset+8] != kind: return False
        data = raw[offset+8:end-4]
        if zlib.crc32(kind+data) != struct.unpack_from(">I",raw,end-4)[0]: return False
        if kind == b"IHDR" and data != struct.pack(">IIBBBBB",width,height,8,2,0,0,0): return False
        if kind == b"IDAT": payload = data
        if kind == b"IEND" and data: return False
        offset = end
    if offset != len(raw) or payload is None:
        return False
    try:
        maximum = (width*3+1)*height
        decoder = zlib.decompressobj()
        raster = decoder.decompress(payload, maximum+1)
        return (len(raster) == maximum and decoder.eof and not decoder.unused_data
                and not decoder.unconsumed_tail and all(raster[i] == 0 for i in range(0, maximum, width*3+1)))
    except zlib.error:
        return False


_P, _I, _U = C.c_void_p, C.c_int32, C.c_uint32


def _bind(lib, name, result, *args):
    fn = getattr(lib,name)
    fn.argtypes, fn.restype = args,result
    return fn


class _Rect(C.Structure):
    _fields_ = [(n,_I) for n in ("left","top","right","bottom")]


def render_hardware_image(lines):
    """Render the authoritative safe text onto a private memory DIB, not a screen DC."""
    if not 1 <= len(lines) <= _MAX_LINES or any(type(line) is not str or len(line)>300 for line in lines):
        raise ValueError("image text unavailable")
    width, height = _WIDTH, 40+36*len(lines)
    gdi = C.WinDLL("gdi32.dll",winmode=0x800)
    user = C.WinDLL("user32.dll",winmode=0x800)
    create_dc = _bind(gdi,"CreateCompatibleDC",_P,_P)
    delete_dc = _bind(gdi,"DeleteDC",_I,_P)
    create_dib = _bind(gdi,"CreateDIBSection",_P,_P,_P,_U,C.POINTER(_P),_P,_U)
    select = _bind(gdi,"SelectObject",_P,_P,_P)
    delete = _bind(gdi,"DeleteObject",_I,_P)
    flush = _bind(gdi,"GdiFlush",_I)
    font_fn = _bind(gdi,"CreateFontW",_P,*([_I]*5),*([_U]*8),C.c_wchar_p)
    mode = _bind(gdi,"SetBkMode",_I,_P,_I)
    color = _bind(gdi,"SetTextColor",_U,_P,_U)
    draw = _bind(user,"DrawTextW",_I,_P,C.c_wchar_p,_I,C.POINTER(_Rect),_U)
    dc = create_dc(None)
    if not dc: raise OSError("image DC unavailable")
    bitmap = font = old_bitmap = old_font = None
    bits = _P()
    try:
        info = C.create_string_buffer(struct.pack("<IiiHHIIiiII",40,width,-height,1,32,0,0,0,0,0,0))
        bitmap = create_dib(dc,info,0,C.byref(bits),None,0)
        if not bitmap or not bits.value: raise OSError("image bitmap unavailable")
        old_bitmap = select(dc,bitmap)
        font = font_fn(-21,0,0,0,400,0,0,0,1,0,0,0,0,"Microsoft YaHei UI")
        if not font: raise OSError("image font unavailable")
        old_font = select(dc,font)
        if (not old_bitmap or old_bitmap == _P(-1).value or not old_font or old_font == _P(-1).value
                or not mode(dc,1) or color(dc,0x372C20) == 0xFFFFFFFF):
            raise OSError("image font selection unavailable")
        C.memset(bits,250,width*height*4)
        for i,line in enumerate(lines):
            rect = _Rect(20,16+i*36,width-20,52+i*36)
            if not draw(dc,line,len(line),C.byref(rect),0x20|0x4|0x800|0x8000):
                raise OSError("image draw unavailable")
        if flush() != 1: raise OSError("image flush unavailable")
        bgra = C.string_at(bits,width*height*4)
        rgb = bytearray(width*height*3)
        rgb[0::3],rgb[1::3],rgb[2::3] = bgra[2::4],bgra[1::4],bgra[0::4]
        return _png(rgb,width,height),width,height
    finally:
        clean = True
        for fn,args in ((select,(dc,old_font)) if old_font and old_font != _P(-1).value else (None,()),
                        (select,(dc,old_bitmap)) if old_bitmap and old_bitmap != _P(-1).value else (None,()),
                        (delete,(font,)) if font else (None,()), (delete,(bitmap,)) if bitmap else (None,()),
                        (delete_dc,(dc,))):
            if fn:
                try:
                    result = fn(*args)
                    clean = bool(result and result != _P(-1).value) and clean
                except Exception:
                    clean = False
        if not clean: raise PersonalPresetError("cleanup_unknown")


class NativeImageFiles:
    @staticmethod
    def _verify(raw, *, suffix_optional=False):
        from desktop.power.personal_preset_file_win import _verified_preset_path
        return _verified_preset_path(raw,".png",suffix_optional=suffix_optional)

    @classmethod
    def choose(cls):
        import webview
        from desktop.power.personal_preset_file_win import _choose_local_preset_file
        if not webview.windows:
            raise PersonalPresetError("unavailable")
        return _choose_local_preset_file(webview.windows[0],exporting=True,
            filters=("PNG 图片 (*.png)",),default="PowerPlanManager.hardware.png",verify=cls._verify)

    @classmethod
    def write(cls,path,data,publication):
        from desktop.power.personal_preset_file_win import _write_new_local_file
        return _write_new_local_file(path,data,publication,maximum=_MAX_PNG,verify=cls._verify)


class HardwareImagePreview:
    """One immutable backend-generated preview. Save accepts only its opaque ID."""
    def __init__(self, *, render=render_hardware_image, files=NativeImageFiles, clock=monotonic,
                 now=lambda:time_ns()//1_000_000):
        self._render,self._files,self._clock,self._now = render,files,clock,now
        self._lock = Lock()
        self._render_lock = Lock()
        self._current = None
        self._saving = None
        self._generation = object()
        self._uncertain = False

    def clear(self, token=None):
        with self._lock:
            if (token is None or (self._current and token == self._current[0])
                    or self._saving == token):
                self._current = None
                self._generation = object()

    def preview(self,summary,reading,*,scope,allowed):
        if not self._render_lock.acquire(blocking=False):
            return {"status":"busy"}
        try:
            return self._preview(summary,reading,scope=scope,allowed=allowed)
        finally:
            self._render_lock.release()

    def _preview(self,summary,reading,*,scope,allowed):
        with self._lock:
            if self._uncertain or allowed() is not True:
                return {"status":"unavailable"}
            self._current = None
            generation = self._generation = object()
        try:
            lines = _lines(summary(),reading(),self._now())
            if not lines:
                return {"status":"not_ready"}
            raw,width,height = self._render(lines)
            if not _validate_png(raw,width,height):
                return {"status":"unavailable"}
            with self._lock:
                if generation is not self._generation or allowed() is not True:
                    return {"status":"unavailable"}
                token = uuid4().hex
                self._current = (token,scope,self._clock()+_TTL,raw)
                return {"status":"ready","preview_id":token,"width":width,"height":height,
                        "data_uri":"data:image/png;base64,"+base64.b64encode(raw).decode("ascii")}
        except PersonalPresetError as error:
            if str(error) == "cleanup_unknown":
                with self._lock: self._uncertain = True
            return {"status":"unavailable"}
        except _FAILURE:
            return {"status":"unavailable"}

    def save(self,token,*,scope,allowed,native_publication):
        with self._lock:
            current = self._current
            if (self._uncertain or type(token) is not str or current is None or token != current[0]
                    or scope is not current[1] or self._clock() >= current[2] or allowed() is not True):
                return {"status":"expired"}
            if self._saving is not None:
                return {"status":"busy"}
            self._current = None  # one attempt only; retry requires another preview
            self._saving = token
            generation = self._generation
        try:
            path = self._files.choose()
            if path is None:
                return {"status":"cancelled"}
            with self._lock:
                if (self._generation is not generation or self._clock() >= current[2]
                        or allowed() is not True):
                    return {"status":"expired"}

            @contextmanager
            def publication():
                with self._lock:
                    if (self._generation is not generation or self._clock() >= current[2]
                            or allowed() is not True):
                        raise PersonalPresetError("changed")
                    with native_publication():
                        if allowed() is not True: raise PersonalPresetError("changed")
                        yield

            return self._files.write(path,current[3],publication)
        except PersonalPresetError as error:
            reason = str(error)
            if reason in ("outcome_unknown","cleanup_unknown"):
                with self._lock: self._uncertain = True
            return {"status":reason if reason in ("outcome_unknown","cleanup_unknown") else
                    "expired" if reason in ("changed","unavailable") else "unavailable"}
        except _FAILURE:
            return {"status":"unavailable"}
        finally:
            with self._lock:
                if self._saving == token:
                    self._saving = None
