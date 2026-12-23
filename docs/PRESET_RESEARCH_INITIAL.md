# 预设研究：首轮公开样本 · 2026-12-23

从 6 条互异的公开文本观察可提取 3 条电源参数、2 条调度案例及 1 条切换规则反例。采样单位为有明确参数/行为的文本案，不等于完整配置，尚未按完整配置内容去重。另见一个归档中 59 个 .pow 文件名，只作未核线索，不加进 6 条。原始 .pow 下载、解析、项目实测和官方推荐：均为 0。未执行任何第三方脚本。

| 样本 / 来源 | 可读设置或规则 | 上下文与许可、验证缺项 |
|---|---|---|
| [PP-01 Gaming Power v1.2.0](https://github.com/moneks1106-code/gaming-power-plan/releases/tag/v1.2.0) 与[技术参数](https://github.com/moneks1106-code/gaming-power-plan#technical-profile) | AC 最低处理器状态 100%、EPP 0、最少未停放核心 100%；两个 NVMe 空闲计时器 AC/DC 皆为 0 ms | 作者主参考 Win11 x64 / 9800X3D；项目 MIT，作者发布哈希未独立复算。不能等同禁用 C-state；不能默认推荐续航或跨 CCD |
| [PP-02 电池设置](https://github.com/aymenjaz/PowerShell/blob/main/1%20-%20Microsoft%20365/Intune/Optimize%20laptop%20battery%20autonomy.ps1) | 仅 DC：节能阈值 100%、最大处理器状态 99%、最小 5%；散热模式原始枚举 1 暂不释义 | 未核到资产再分发许可、CPU 或 Windows 构建号。最大状态 99% 不当作跨硬件关闭 Boost 的证据 |
| [PP-03 ArtReeX Optimized](https://github.com/ArtReeX/optimized-power-scheme/blob/main/Optimize%20Power%20Scheme.cmd#L3326-L3424) | USB 选择性挂起 AC/DC 枚举 0/1，USB 3 链路策略 0/3 | 项目 MIT；作者机型系列、游戏有提及，无可复查的同负载对照。没有导入配置 |
| [PS-01 TheRealBix](https://community.bitsum.com/forum/index.php?topic=10965.0) | 游戏与后台分别限制在两组核心，桌面恢复全范围 | 7950X3D 作者单机案例。重新映射实际拓扑；不移植处理器编号或采纳反作弊绕行 |
| [PS-02 Garouga](https://community.bitsum.com/forum/index.php?topic=10965.0) | 只把游戏限制到缓存 CCD，其他进程仍可使用全部核心 | 7950X3D 同题另一策略，不同作者。本文不采用 BIOS/驱动调整，未核配置许可或完整对照 |
| [SW-01 AnonPH009](https://www.reddit.com/r/Amd/comments/hine0i/) | 每 5 秒以可用内存 12,500,000 KB 的固定阈值选择均衡/节能 | 动态切换逻辑，不是电源预设或锁核配置。缺迟滞，保留为反例，不导入 |

单列线索：[59 个归档文件名](https://github.com/IDIVASM/POWERPLAN-WINDOWS-10-)（源文件作者和许可未逐一核对）、[ertuil](https://github.com/ertuil/windows-powerplan)（README 示例不代替原计划参数）、[AutoPowerSwitch](https://github.com/iamsae/AutoPowerSwitch)（触发逻辑与计划标签，不计电源设置样本）、[1usmus Ryzen 3000 / Zen 2 原发布页](https://www.techpowerup.com/download/1usmus-custom-power-plan-ryzen-3000-zen-2/)（未解析、不外推到现代 Ryzen）。

下一轮先核对 [微软的 NVMe 参数及毫秒单位](https://learn.microsoft.com/en-us/windows-hardware/design/component-guidelines/power-management-for-storage-hardware-devices-nvme#power-configuration-settings) 和 [CPU Sets 与硬亲和性规则](https://learn.microsoft.com/en-us/windows/win32/procthread/cpu-sets)。同机分别验证续航单一变更和游戏/后台核心隔离，以 Windows 默认作控制；不同时改两类设置。不把未测配置写入官方预设或自动执行清单。
