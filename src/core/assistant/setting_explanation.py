"""Static explanations of selected Windows power settings; never reads Windows."""

from core.power.read_power_settings import CATALOG
from core.common.validation import resolve_guid


class UnsupportedSettingError(ValueError):
    """The supplied GUID pair is valid but has no public explanation."""


_MICROSOFT = "https://learn.microsoft.com/en-us/windows-hardware/"
_LIMITATION = "这是通用说明，不代表本机支持此项，也不能用来判断本机允许的范围、步长或实际效果。"
_EPP = ("54533251-82be-4824-96c1-47b60b740d00", "36687f9e-e3a5-4dbf-b1dc-15eb381c6863")
# EPP is explanation-only; CATALOG also controls which parameters can be changed in drafts.
_EXPLANATION_CATALOG = {
    **CATALOG,
    _EPP: ("处理器能效偏好 (EPP)",
           "Windows 计划策略值为 0–100%；0% 偏向性能，100% 偏向节能。不是硬件寄存器的 0–255 数值。",
           "%", None),
}
# Trade-off, conservative guidance, and the Windows documentation for each setting.
_DETAILS = {
    _EPP[1]: (
        "插电（AC）和使用电池（DC）可有不同的计划值，Windows 电源模式也可能覆盖计划。"
        "微软所述的寄存器映射仅适用于启用自主模式的 CPPC v2 系统。",
        "分别核对两种供电下的计划值；读不到就是未知。不要用 EPP 推断实际频率、温度或游戏帧率。",
        "customize/power-settings/options-for-perf-state-engine-perfenergypreference",
    ),
    "893dee8e-2bef-41e0-89c6-b55d0929964c": (
        "提高下限可能增加轻负载时的功耗和风扇噪声，但不保证响应更快。这里的百分比是性能状态，不是 CPU 使用率。",
        "没有明确的响应问题时可保留原值。比较时在同一供电侧小幅调整，并核对下限不高于上限。",
        "customize/power-settings/options-for-perf-state-engine-minperformance",
    ),
    "bc5038f7-23e0-4960-96da-33abaf5935ec": (
        "降低上限可能减少重负载时的功耗，也可能拖慢编译或渲染。百分比不是固定频率，效果取决于硬件和驱动。",
        "优先保留原值；若要尝试限制，可小幅试调并比较同一任务的耗时。不要用固定百分比断言睿频是否开启。",
        "customize/power-settings/options-for-perf-state-engine-maxperformance",
    ),
    "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e": (
        "时间较短可少亮屏，但阅读或暂时离开时可能更早熄屏。熄屏本身不等于系统睡眠。",
        "如果只想空闲时关屏，先调熄屏时间，不必同时改睡眠。0 不会阻止通过其他方式关闭显示器。",
        "customize/power-settings/display-settings-display-idle-timeout",
    ),
    "29f6c1db-86da-48c5-9fdb-f2b67b1f44da": (
        "时间较短可能降低空闲耗电，但进入睡眠可能打断下载、远程连接或其他后台任务。",
        "延长前先区分插电和电池。0 只关闭这项空闲睡眠计时，不会阻止合盖或设备策略触发睡眠。",
        "customize/power-settings/sleep-settings-sleep-idle-timeout",
    ),
    "48e6b7a6-50f5-4782-a5d4-53bb8f07e226": (
        "启用后系统可让支持的空闲 USB 设备进入低功耗。禁用可能增加耗电，不保证解决断连或唤醒问题。",
        "通常保留原设置，不把禁用当作通用优化。若有稳定复现的问题，先排查具体设备、连接和驱动。",
        "drivers/usbcon/usb-selective-suspend",
    ),
}


def explain_setting(group_id: str, setting_id: str) -> dict:
    """Return JSON-safe catalog guidance, not live values or a write domain.

    Malformed identifiers raise ValueError; unknown GUID pairs raise
    UnsupportedSettingError. The nominal domain describes the standard, not
    the locally verified range, choices or step used by a write preview.
    """
    try:
        pair = (resolve_guid(group_id), resolve_guid(setting_id))
    except ValueError:
        raise ValueError("参数 GUID 无效。") from None
    if pair not in _EXPLANATION_CATALOG or pair[1] not in _DETAILS:
        raise UnsupportedSettingError("此参数不在可解释的白名单内。")

    name, meaning, unit, choices = _EXPLANATION_CATALOG[pair]
    tradeoff, guidance, source = _DETAILS[pair[1]]
    if choices is not None:
        domain = {"kind": "enum", "choices": [{"value": value, "label": label}
                                             for value, label in sorted(choices.items())]}
    else:
        domain = {"kind": "integer_range", "minimum": 0,
                  "maximum": 100 if unit == "%" else None}
    return {"group_id": pair[0], "setting_id": pair[1], "name": name, "meaning": meaning, "unit": unit,
            "nominal_domain": domain, "tradeoff": tradeoff, "guidance": guidance,
            "limitation": _LIMITATION, "source_url": _MICROSOFT + source}



def list_setting_explanations():
    """Return the shared guidance in catalog display order."""
    return [explain_setting(*pair) for pair in _EXPLANATION_CATALOG]
