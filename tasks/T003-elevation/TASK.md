# T003：按需 Windows 授权

- 版本：1；状态：自动回归、真实授权通道与临时计划流程通过；交互式 UAC 取消仍仅模拟覆盖；日期：2026-12-04。
- 当前由 Codex 直接实施和验收，不再使用 dsh；历史实现记录保留。
- 基线：当前 HEAD 加现有 T001/T002 未提交工作；见 baseline-hashes.json。不要覆盖已有修改。
- 目标：落实 REQUIREMENTS_VNEXT.md R05，并保持 R01–R04。不是打包阶段；T001 文字重叠/DPI 不在本任务修复。

## 现状与设计边界

src/desktop/api.py 的 activate/operation/plan_file 目前直接调用 Python 业务。core.system.powercfg 遇到权限报错要求整程序管理员启动；visibility.write_attribute_value 通过 PowerWriteSettingAttributes。新方案默认普通权限浏览，仅在确定需要额外权限的用户写动作中通过 ShellExecuteExW runas 启动短时 Python helper，绝不自动提权整个 GUI。

业务备份、校验、冲突、读回和回滚必须保留。避免把“任何异常”当权限不足；不能在部分成功后重新执行整个业务造成双重复制/重复导入。优先明确的权限预检查或已知未执行的原语权限失败；使用结构化错误，不根据模糊中文字符串触发 UAC。组策略拒绝（1260）不提权绕过。

推荐保留普通进程负责用户文件I/O与业务流程，通过受限、按本次操作绑定的原生 IPC 让 helper 执行必要系统写原语；也可采用可证明同等安全的高层方案。不能让 helper 成为任意管理员文件读写入口。appearance/普通读操作不提权。2026-12-04 实机发现 powercfg /export 需要 SeBackupPrivilege：仅在明确权限拒绝时允许绑定计划的受限导出 helper；管理员侧不接受文件路径，普通进程负责目标文件写入。import 若确需提权，普通用户先读取/验证文件，helper 仅在其受控临时目录暂存；不信任前端/请求提供的任意文件路径。备份和恢复记录仍在原用户上下文，不跟随不同管理员账户。

IPC 使用标准库+ctypes。不得用 pickle、任意 eval/exec、通用 shell、开放 HTTP 或仅凭可猜 token 的无保护文件。推荐本地命名管道：受限 DACL、拒绝远程、唯一实例、长度有界 JSON、协议版本、一次性ID、过期时间、验证双方PID及同一用户SID/会话；验证失败拒绝执行。helper 入口先处理，不能导入 GUI 再显示窗口。拒绝跨账户 UAC；helper 独立白名单/类型/数值/GUID及当前状态校验，不盲信前端范围。调用系统程序和DLL使用绝对系统路径。

权限申请取消（1223）必须保留草稿且清楚提示；失败/超时区分结果未确认，不误报未写入/成功。一次操作串行，不重复点击排队造成后续隐式写入；未知状态阻止冲突写操作，连接/进程/句柄有界清理。不要强杀正在写入的 helper 后宣称没有变化。源码运行与未来 frozen 模式均应有明确 helper 启动分支，但本次不打包。

## 允许范围

src/desktop/、src/core/ 必要权限/错误传播接入、src/main.py、src/web/ 仅权限提示和草稿/忙碌状态相关修改、tests/python/ 与必要 tests/web/、README.md、IMPLEMENTATION.md。不改旧PS1/C#、构建依赖、不修T001布局、不提交/推送。需新增第三方依赖先报告，不擅自安装。禁止真实电源或注册表写入、禁止自动点击UAC、禁止改显示缩放与安全设置。只允许mock/只读检查；真实授权由Codex后续单独安排。

## 验收

- AC01：普通启动/列表/snapshot/visibility/appearance/export不触发UAC。只有明确需要额外权限的已确认写动作触发，已管理员运行不递归提权。
- AC02：activate、copy、rename、delete、import、save、reveal、restoreVisibility 的权限路径均有明确处理，不能悄悄漏掉功能。无模糊异常重试或部分写入后整批重放。取消不写；成功仅在业务读回后报告。
- AC03：helper白名单和独立校验；非本用户/会话、PID错误、过期/重放/超长/畸形消息、未知字段或命令拒绝。不接受任意路径/命令/DLL/注册表路径。普通导出与备份不能变成管理员任意写文件。
- AC04：源代码与frozen入口正确；Windows runas成功、取消1223、启动错误、连接超时、执行超时、子进程崩溃有明确中文提示与清理。未知执行结果不误报成功/无改动；不无界后台遗留。
- AC05：原有数据保护保持；跨账户拒绝；组策略拒绝不重试提权；单写锁在授权期间有效，重复提交拒绝而不是排队重放，取消或失败保留草稿。
- AC06：精简有效mock测试覆盖上述关键分支、真实路由接入和草稿保留；原有62后端和6前端回归保持。不能只测mock返回值而绕过实际协议/入口/路由实现。Windows原生接口有只读验证，真实UAC未测必须明确列出。

## 验证与交付

python -X utf8 -m unittest discover -s tests/python -p 'test_*.py'
node tests/web/t001-ui-flow.test.mjs
git diff --check

在 IMPLEMENTATION.md 报告设计、文件、关键接口、AC映射、实际命令/退出码、SHA256、未验证与风险。不为覆盖率扩展大测试体系，不创建其他执行者。使用既有模型profile。不读取认证，不输出环境变量。完成后停止修改，状态待Codex验收。

官方参考：
- https://learn.microsoft.com/en-us/windows/win32/api/powrprof/nf-powrprof-powersettingaccesscheckex （策略/访问检查，不是万能权限预测）
- https://learn.microsoft.com/en-us/windows/win32/ipc/pipe-functions
- https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getnamedpipeserverprocessid

## 执行记录

2026-12-04：dsh run-01 已认证并进入工具执行，session-1b1ee1c4-460d-4df6-b48a-11e0f4bc4736，CLI PID 11276。用户持续授权记录位于 docs/DSH_AUTH_TROUBLESHOOTING.md。隔离依赖环境 .local/venv 中 pywebview 6.2.1 安装成功。
