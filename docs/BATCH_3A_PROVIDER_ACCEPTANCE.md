# 3A 增强温度来源验收

基础监控保留 Windows 指标和已存在的显卡接口。没有核对过的提供者时，CPU 封装温度保持不可用；不能改用热区、CCD、核心或 GPU。此批未增加驱动、服务、硬件写入或默认采样。

## 先证明样本，再接入提供者

可选适配器只读取用户明确选择且已经运行的本机来源。接入前锁定提供者版本、读取权限、许可、测量对象和更新时间。适配器需要识别服务进程的一次运行、同一传感器及源观测时间，不能把应用收到数据的时间当成采样时间。

`PackageChannel` 为后续适配器提供隔离校验：固定来源、传感器和摄氏单位；同值但观测时间正常前进时可用；时间冻结到期、读失败、权限不足或续读未更新时去掉旧值；时间回退、同一标记却出现不同值或对象变化时拒绝。更换来源或传感器要开始新的对照。此校验目前未连接真实提供者，不代表已支持任何第三方。

## 候选与证据限制

- [LibreHardwareMonitor 官方 WMI 说明](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/issues/2143)：0.9.5 已移除 WMI，不用旧教程做默认路径。[HTTP 源码](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/master/LibreHardwareMonitor.Windows.Forms/Utilities/HttpServer.cs) 的树形 JSON 有传感器身份和原值，但不含节点观测时间；不要因 HTTP 成功就当读数仍新鲜。
- 同一份源码中的历史指标可以包含观测时间，但 [Sensor.cs](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/master/LibreHardwareMonitorLib/Hardware/Sensor.cs) 的历史数据按多次观测聚合。若验证采用该接口，须清楚区分历史窗口与瞬时值。只读适配器不得开启服务、访问网络地址、发送更改请求或自动扩大访问权限。
- [Intel 温度代码](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/master/LibreHardwareMonitorLib/Hardware/Cpu/IntelCpu.cs) 的 CPU Package 与 [AMD 温度代码](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/master/LibreHardwareMonitorLib/Hardware/Cpu/Amd17Cpu.cs) 的 Tctl/Tdie、CCD 标签各有含义。不凭字符串相似或最大温度推定测量对象。

实机验收最少记录：型号、来源和版本、对象及单位、窗口和更新间隔。测试恒定读数、接口暂停但仍应答、拒绝、进程退出、重启、来源切换；同时证明没有新增后台轮询、写入或授权弹窗。未覆盖设备保留“不可用”，不基于模拟数据承诺通用兼容。

## 首个封装温度候选：Intel + LibreHardwareMonitor v0.9.6

- [固定版本的 Intel 温度实现](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/v0.9.6/LibreHardwareMonitorLib/Hardware/Cpu/IntelCpu.cs#L398-L413) 将封装 DTS 单独标为 `CPU Package` 温度；只在识别架构且处理器宣告支持封装 DTS 时创建。[实际读取分支](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/v0.9.6/LibreHardwareMonitorLib/Hardware/Cpu/IntelCpu.cs#L604-L618) 校验封装寄存器的读回和有效位，失败则清空。不能用同名的功耗、核心最大/平均、AMD Tctl/Tdie、CCD 或 Windows 热区来替代。
- [v0.9.6 的 data.json 输出](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/v0.9.6/LibreHardwareMonitor/Utilities/HttpServer.cs#L784-L831) 提供 ID、类型和当前缓存的格式化读数，名称可改，但没有逐项的成功观测时间。历史时间也不是瞬时值：[传感器实现](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/blob/v0.9.6/LibreHardwareMonitorLib/Hardware/Sensor.cs#L117-L135) 把四次读数做均值。HTTP 应答、文件时间、标签和数组下标均不能证明当前封装温度有效。
- 可在源码环境下用 `python -m core.lhm_package_capture <已抓取JSON> --version 0.9.6 --hardware-id /intelcpu/<实机记录的编号>` 核对候选 ID（需要将 `src` 加入模块路径）；独立核对后可传 `--sensor-pin <已核对ID>`。版本须另核对，来源 JSON 本身不证明版本；退出码 0 仅指找到结构候选，结果始终是不可用，不会打印抓取到的温度、复制机器名称、联网或启动提供者。该探针未接入 GUI/MCP。

**下一关：** 在任一已获准的、暴露 Intel 封装 DTS 的 Windows 实体测试机上，用已经批准且在运行的提供者。要求提供者在上述**实际封装寄存器有效的分支**生成封装专属成功序列号及源观测时间，并与同一次数值原子发布；失败发布无值及原因。另核对提供者程序版本、进程和启动标记、CPU 组、确切传感器 ID 与默认温度校准参数。对照同机空闲和载荷读数，再验证恒定值仍有新成功序列、服务还应答但单项采样失败/冻结不会沿用旧值、进程退出及重启不会重新采用旧序列。只有出现这一实际证据才进入界面和 MCP 的联调；当前未取得。这里不默认安装、加载或启动驱动/监控软件，测试机与任何额外权限需要单独批准。

### 封装温度时序证据离线验收

在源码 `src` 目录下用 `python -B -m core.package_capture_acceptance < trace.json`（例如 Windows 命令提示符）从标准输入回放已准备的 UTF-8 JSON。入口不打开路径、不连接提供者，也不使用上面 stock LHM 的 `data.json`。输入最多 64 KiB，顶层字段为 `schema_version: 1`、`source`、`sensor`、`freshness_ms` 和 `events`。每项有 `phase`、`receipt_time_ms`、`measurement`；采样对象字段是 `source`、`sensor`、`session`、`session_started_at_ms`、`observed_at_ms`、`target: "cpu.package"`、`unit: "°C"`、`value`。收取/源观测时间必须由合格适配器放在同一可比较时钟域，保留独立源观测时间，不能用接收时间代填。

按顺序提供八项：`initial`（初读）、`same_value_advance`（同会话同值而源标记前进）、`responsive_but_frozen`（仍应答但重报上一样本，直到超出有效期）、`permission_denied`、`provider_exit`（这两项的 `measurement` 为 `null`）、`new_session`（启动时间须严格晚于上一项的退出证据收取时间）、`retired_session_replay`（再提交冻结时的原样本）、`new_session_advances`。标准输出仅给出验收状态和失败阶段，不输出温度、来源或会话标识。退出码 0 仅表示文件符合时序契约（`trace_contract_passed_provenance_unverified`）；文件可伪造，不能证明真实来源、实机部署、实际进程退出或读数可用。只有另行取得上文的实机和来源证据才能接入。
