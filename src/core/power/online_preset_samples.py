"""Pinned factual excerpts. No downloads, commands or portable preset payloads."""

from dataclasses import dataclass


BATTERY_TIMERS = "battery-simulator-timers"
BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
# Exact Windows VIDEOIDLE and STANDBYIDLE GUIDs: for each, zero disables
# only its own idle timer. Seconds must also be independently observed.
TIMER_ROWS = (
    (("7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e"), 600, 300),
    (("238c9fa8-0aad-41ed-83f4-97be242c8f20", "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"), 0, 240),
)
_BATTERY = "https://github.com/forderud/BatterySimulator/blob/cdbb0cfc1e0faca33f33766b1ab857149b9c04e5/README.md"
_DELL = ("https://github.com/Jonathan-Go4th/Dell-G15-Power-Optimizer-Debloat/blob/"
         "84006df79e1eb715a6f4a65e9c0f75a25853ead1/Power/G15-Power-Optimization.ps1")


@dataclass(frozen=True)
class _Sample:
    id: str
    title: str
    attribution: str
    values: tuple
    limitation: str
    sources: tuple


_SAMPLES = (
    _Sample(BATTERY_TIMERS, "BatterySimulator · 平衡计划空闲计时",
            "forderud · MIT · 固定快照 2026-12-10",
            (f"熄屏：接通电源 {TIMER_ROWS[0][1]} 秒／电池 {TIMER_ROWS[0][2]} 秒。",
             f"睡眠：接通电源 {TIMER_ROWS[1][1]} 秒／电池 {TIMER_ROWS[1][2]} 秒；0 只关闭此空闲睡眠计时。"),
            "作者的电池模拟测试样例，不是系统推荐。仅本机平衡计划和两项原始参数均可核对时提供差异预览。",
            ((_BATTERY + "#L68-L84"),)),
    _Sample("battery-simulator-cpu", "BatterySimulator · 处理器和散热",
            "forderud · MIT · 固定快照 2026-12-10",
            ("处理器最小状态：接通电源／电池均为 5%；最大状态均为 100%。",
             "SYSCOOLPOL 原始索引：接通电源 1／电池 0。"),
            "设备和固件支持情况可能不同，散热索引须以实际 Windows 参数为准。只作参考。",
            ((_BATTERY + "#L123-L135"),)),
    _Sample("dell-g15-5530", "Dell G15 5530 · 处理器电源设置",
            "Jonathan Goforth · MIT · 固定快照 2026-12-23",
            ("PERFEPP：接通电源 60／电池 72。",
             "处理器最小状态：接通电源／电池均为 0%；最大状态均为 99%。"),
            "针对作者的 Windows 11 Dell G15 5530，不推广至其他机器，不承诺睿频、续航或温度变化。只作参考。",
            (_DELL + "#L515-L520", _DELL + "#L77-L78")),
    _Sample("game-core-bind-x3d", "game-core-bind · Cyberpunk2077",
            "tpoechtrager · GPL-3.0 · 固定快照 2026-04-26",
            ("Cyberpunk2077.exe：Mode X3D，SMT=false。",
             "来源工具选择缓存 CCD，跳过同一物理核心的另一逻辑线程；不改 BIOS。"),
            "双 CCD X3D 专用，不适用于普通 9950X；不换算成固定掩码或原生 CPU Sets ID。只作参考。",
            ("https://github.com/tpoechtrager/game-core-bind/blob/"
             "d7c385928156e1c343c0e46547a48f646cdd4c32/games-config.lua#L76",)),
    _Sample("boinc-worker-priority", "BOINC · 后台计算任务优先级",
            "BOINC 官方项目 · 固定文档和实现",
            ("CPU 工作任务默认 process_priority=0；Windows 对应 IDLE_PRIORITY_CLASS。",),
            "只描述 BOINC 工作进程，不是管理器或其他任意软件的设置；不等同 BelowNormal。只作参考。",
            ("https://github.com/BOINC/boinc/wiki/Client-configuration/fe785a66474f9e3eea08cb3b5b8365b3d36af444",
             "https://github.com/BOINC/boinc/blob/941c043098f265dacf9fe89fc33df61ce2d2add8/client/app_start.cpp#L495-L505")),
)


def list_samples():
    """Only display fields; never supply code, a draft body or write data."""
    return [{"id": row.id, "title": row.title, "attribution": row.attribution, "values": list(row.values),
             "limitation": row.limitation, "sources": list(row.sources), "preview": row.id == BATTERY_TIMERS}
            for row in _SAMPLES]
