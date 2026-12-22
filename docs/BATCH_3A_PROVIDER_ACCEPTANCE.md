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
