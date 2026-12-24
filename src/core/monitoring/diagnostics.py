"""Read-only powercfg reports. Keep original output for unrecognised locales."""

import re

from core.platform import privileged, system


def sleep_states(raw):
    labels = {"S0": "S0 现代待机", "S3": "S3 传统睡眠",
              "hibernate": "休眠", "hybrid": "混合睡眠"}
    states = {}
    available = current = None
    for line in raw.splitlines():
        text = line.strip().lower()
        if not text:
            continue
        if re.search(r"没有以下睡眠状态|以下睡眠状态.*不可用|sleep states are not available", text):
            available, current = False, None
        elif re.search(r"上有以下睡眠状态|以下睡眠状态.*可用|sleep states are available", text):
            available, current = True, None
        elif available is not None:
            mode = re.match(r"(?:待机|standby)\s*[(（](s\d)", text)
            if mode:
                current = mode[1].upper()
            elif text in ("休眠", "hibernate", "hibernation"):
                current = "hibernate"
            elif text in ("混合睡眠", "hybrid sleep"):
                current = "hybrid"
            elif text in ("快速启动", "fast startup"):
                current = None
            elif current in states and not available:
                states[current] += " " + line.strip()
                continue
            else:
                continue
            if current in labels:
                states[current] = "可用" if available else "不可用"
    if not states:
        return []
    return [f"{label} · {states.get(key, '未识别')}" for key, label in labels.items()]


def last_wake(raw):
    if re.search(r"(?:wake (?:history|source) count|唤醒(?:历史记录|源)计数)\s*[-:：]\s*0\b", raw, re.I):
        return ["未发现记录 · 系统未记录具体唤醒源"]
    sources = []
    for block in re.split(r"(?:wake source|唤醒源)\s*\[\d+\]", raw, flags=re.I):
        fields = {}
        for line in block.splitlines():
            pair = re.split("[:：]", line.strip(), maxsplit=1)
            if len(pair) == 2 and pair[1].strip():
                fields[pair[0].lower()] = pair[1].strip()
        for key in ("友好名称", "friendly name", "易记名称", "描述", "description",
                    "所有者提供的原因", "owner supplied reason", "所有者", "owner",
                    "实例路径", "instance path", "类型", "type"):
            if key in fields:
                source = fields[key]
                sources.append("唤醒源 · " + {"power button": "电源按钮", "wake timer": "唤醒定时器",
                                           "device": "设备"}.get(source.lower(), source))
                break
    return sources


def timers(raw):
    if re.search(r"no active wake timers|没有活动的唤醒定时器|没有活动的唤醒计时器", raw, re.I):
        return ["未发现记录 · 当前没有活动的唤醒定时器"]
    tasks = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if tasks and re.match(r"(?:reason|原因)\s*[:：]", text, re.I):
            tasks[-1] += " · " + text
        else:
            tasks.append(text)
    return tasks


def requests(raw):
    group = ""
    lines = []
    for line in raw.splitlines():
        text = line.strip()
        if text.endswith((":", "：")):
            group = text[:-1]
        elif text and text.lower().rstrip(".。") not in ("none", "无"):
            label = {"DISPLAY": "阻止息屏", "SYSTEM": "阻止睡眠"}.get(group, group)
            lines.append(f"{label} · {text}" if label else text)
    return lines or (["未发现记录 · 没有活动请求"] if group else [])


REPORTS = {"a": sleep_states, "lastwake": last_wake, "waketimers": timers, "requests": requests}


def query(command, authorize=False):
    if command not in REPORTS or (authorize and command not in ("requests", "waketimers")):
        raise ValueError("未知诊断项目。")
    try:
        if authorize:
            with privileged.open_session("diagnostics") as session:
                raw = session.request(command, {})["Output"]
        else:
            raw = system.powercfg("/" + command)
    except system.PowerCfgError as error:
        needs_admin = error.access_denied and command in ("requests", "waketimers")
        return {"raw": str(error), "admin": needs_admin,
                "lines": ["需要权限 · 此项需管理员权限读取" if needs_admin else "查询失败 · " + str(error)]}
    if not raw.strip():
        return {"raw": raw, "lines": ["系统未提供相关信息。"]}
    return {"raw": raw, "lines": REPORTS[command](raw) or ["未识别结果，请查看原始输出。"]}
