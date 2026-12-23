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

## 第二轮：混合架构与 Windows 推理

新增 3 条公开观察，累计 9 条。不是 9 个可导入预设。没有新增项目实测或可默认应用的配置。

| 样本 / 来源 | 可读结论与限制 |
|---|---|
| [PS-03 ThreadPilot，固定提交](https://github.com/PrimeBuild-pc/ThreadPilot/blob/9a406481de99a90df880a9e2fa17dacd6eb4a1c4/docs/validation/intel-hybrid-12900k.md#L15-L62) | 作者报告 i9-12900K 与 Windows 11 Pro 上读回游戏和指定后台分配到不同核心类型。Arma 短测三种配置均约 122 FPS，未测出收益。不移植编号，不复制 AGPL-3.0 实现。 |
| [PS-04 Strata，固定提交](https://github.com/Niko1221/Strata/blob/715c2c3b1d19d4b87b1a930e20a3286d25765d11/docs/DETAILS.md#L1747-L1750) | 作者 i7-13700K 和 Windows 11 单次推理呈现 148 对 188–191 tok/s，但同时改变了 worker 数和核心类型，另一次全核更快。不是系统进程亲和性或游戏并跑测试。项目 MIT；本文不分发实现。 |
| [PS-05 llama-inference，固定提交](https://github.com/bhat-sahab/llama-inference/blob/71369b0ffe33ad7ffe7d6afaadf5feb4a0d34e2d/knowledge-base/04-parameters.md#L70-L81) | 作者 i9-14900K 与 Windows ROCm 对照 8/24 线程为 38.6/37.4 tok/s；固定 8 线程再显式限制时未见明显收益。后文 Linux 结果不作为 Windows 证据；许可和完整原始对照未核。 |

未见有对照耗时且硬件、系统齐全的 Windows 编译锁核记录，也无控制充分的 AI 和游戏并跑记录。BIOS 禁用 E 核与运行编译后基准不计入编译亲和性效果。后续以固定 CPU 受限的游戏回放和推理任务，交错比较 Windows 默认、只降后台优先级、按实际拓扑的 CPU Sets；固定电源、线程数、显存配置和温度，记录 P99 帧时间、首 token 时间、吞吐及读回。GPU 已饱和时，不能把吞吐或帧率差异归于锁核。
