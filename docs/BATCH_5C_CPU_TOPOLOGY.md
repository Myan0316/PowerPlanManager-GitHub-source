# 5C A2：只读 CPU 拓扑首步

共享入口为 `core.cpu_topology.get_cpu_topology()`。它只调用 Windows
`GetLogicalProcessorInformationEx(RelationAll)`，从同一批可变长度记录交叉核对
每个活动核心的逻辑处理器归属和各处理器组的活动掩码。不查询进程、不调整
亲和性或优先级、不提权，不依赖 `os.cpu_count()` 或核数/编号猜测。

- `physical_core_count` 是 Windows 当前上报的活动核心关系数量；在虚拟机内是
  客户机可见拓扑，不是对宿主物理硬件的独立证明。
- 逻辑处理器以 `(group_id, processor_number)` 为标识，超过 64 个也不压平编号。
  `core_index` 只用于展示本次快照，不作为跨机器或跨启动的选择标记。
- `smt_active` 依据原生 SMT 标志及同一核心的活动线程数量；不代表硬件
  出厂是否具备 SMT 能力。`efficiency_class` 是 Windows 上报的原始等级，
  不推断 P/E。CCD 和 P/E 类型无独立证据时分别保持未知。处理器 die、NUMA
  和缓存关系不是 AMD CCD 或 Intel P/E 的替代证据。
- 非 Windows、32 位调用者、查询失败和不一致记录明确返回不可用，数量为
  null，不交付不完整拓扑。Windows 文档明确记录了 WOW64 掩码折叠的问题。
- 本批不接入桌面、CLI/MCP 或任何调度功能。

可执行门禁：`python -m unittest discover -s tests/python -p test_cpu_topology.py`。
便携测试含 80 个逻辑处理器、最高位和重复/缺失归属、SMT 异构记录、缓冲区
变化及故障。64 位 Windows 原生测试用独立的组数量和各组活动处理器计数接口
交叉核对；其他系统跳过。多组、混合架构及 AMD CCD 的实体硬件验收仍需分别记录，
不要把合成测试或普通 Windows 虚拟机结果写成实机支持结论。

官方契约：[读取拓扑](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-getlogicalprocessorinformationex)、
[核心关系](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-processor_relationship)、
[组关系](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-group_relationship)、
[组信息布局](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-processor_group_info)、
[处理器组编号](https://learn.microsoft.com/en-us/windows/win32/procthread/processor-groups)。
# 桌面只读入口

进入「专业模式 → 工具 → CPU 拓扑」。打开时读一次，需要时手动重新读取；读取失败不显示旧数据。入口不依赖 Agent 授权，不启动硬件监控、不提权、不修改优先级或亲和性。硬件类型和 CCD 缺证据时保持未知，核心序号只适用于当前快照。
