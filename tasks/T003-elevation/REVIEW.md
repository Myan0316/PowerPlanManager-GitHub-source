# T003 当前验收记录

日期：2026-12-04。Codex 直接实施与验收，不使用 dsh。结论：实现与本机验收通过；交互式取消和跨账户的实机矩阵未覆盖。

## 本轮修复

1. 请求计时器现在同时覆盖发送和等待响应；超时传播未确认状态，刷新核对前阻止新写入。
2. powercfg 超时沿结构化错误传播；已知失败仍保留定向回滚。
3. 进程令牌错误分支只关闭一次句柄。
4. windowed EXE 无 stderr 时，非法 helper 参数直接返回 2，避免异常对话框挂起。
5. helper 管道显式使用 Medium 完整性标签和当前用户专属 DACL，使普通 GUI 可以连接管理员 helper，同时排除 Low 写入。原生双向传输测试改用真实生产 DACL。
6. 实测导出备份返回 0x522。增加 export 会话，仅绑定一个 GUID，不接受路径；管理员在仅 SYSTEM/Administrators 可写且 High 完整性的随机目录导出，压缩后通过有界管道返回，普通进程写用户目标路径。压缩数据最多 40 KiB，解压最多 64 MiB，超限停止并提示；取消不覆盖原文件。只在明确权限拒绝时请求授权，策略拒绝/未知结果不重试。此项修正原 TASK 中“export 不提权”的假设。

## 证据

- 121 项 Python 测试及 6 组 T001、3 组 T003 JS 测试通过；包括取消、超时、策略拒绝、身份校验、未知状态、备份失败和冲突保护。
- `evidence/uac-success.json`：真实 runas + 管道连接成功；非法命令被拒绝，计划不变。
- 最终 frozen helper 的拒绝路径与备份导出见 T004 `evidence/frozen-helper.json`、`frozen-export.json`。
- T004 `evidence/live/live-plan-flow.json`：复制、备份改名、独立 AC/DC 写入读回、导出导入、备份删除通过；测试计划全部清理，原有四个计划及其全部设置和活动状态一致。

本机 EnableLUA=1、ConsentPromptBehaviorAdmin=0、PromptOnSecureDesktop=0，管理员请求自动提升；没有交互式 UAC 提示，未更改该策略，也未自动点击授权。1223 取消和跨账户拒绝有模拟覆盖，不宣称实机取消/跨账户验证通过。

复验：使用普通完整性、安装 requirements-build.txt 的独立 Python 环境运行 `tests/windows/elevation_probe.py --expect success --output <json>`；增加 `--exe <解压后的EXE>` 可核对打包入口，增加 `--verify-export` 可只读导出验证。真实电源写入仅通过 T004 显式测试开关执行。历史 IMPLEMENTATION.md 为原交付快照，以本记录为当前状态。
