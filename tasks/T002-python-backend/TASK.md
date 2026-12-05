# T002：Python 后端业务迁移

- 版本：1；状态：PASS（迁移阶段验收通过）
- 规划与验收：Codex；实现：dsh
- 工作目录：C:\Users\陈彦铮\Documents\GitHub\PowerPlanManager-GitHub-source
- 基线：ed3871b7339a8b18757f18fd325a3fee9cc33883 加当前未提交工作区；baseline-hashes.json 记录本次派发前 src/tests 文件。
- 原有修改：T001 的 src/web 全部修改、tests/web，以及已有 docs/tasks。不得覆盖。
- 会话：session-ea4e0261-3e9d-463a-ad66-f674ff1aea09；两轮均正常退出，返工已通过 Codex 复验；见 REVIEW.md。

## 目标

落实 docs/REQUIREMENTS_VNEXT.md 的 R01–R04：新版业务不再启动 PowerShell 或调用旧业务脚本，全部由 Python 实现。Python 可以调用系统 powercfg.exe 和 Windows 原生 API。维持现有前端与 PlanApi 契约，迁移后前端无需修改。

这是业务迁移阶段，不实现按需提权、不打包 EXE、不重做界面。旧 PS1 保留作对照和旧版入口，但新版运行不依赖它们。用户明确优先继续后端迁移，T001 未完成的原生 WebView2/DPI 验收不阻塞本任务。

## 实现清单与结构

1. core：独立的系统命令/参数解析、计划管理与备份、设置解析/校验/保存、显示属性及恢复、外观偏好模块。模块数量按实际需要确定，使用标准库，不新增依赖。保留现有 core.power_plans.list_plans/activate 和 timeouts 的行为/调用兼容。
2. desktop.operations.execute：替换旧 PowerShell 子进程桥接，路由到 Python 业务，保留 {value: ..., backup: ...} 返回值；backup 必须属于本次调用，无前次残留。
3. desktop.api：仅为对接或参数校验作必要修改；操作白名单、窗口关闭锁、文件对话框/覆盖确认保持。
4. tests/python：少量标准库 unittest 测试，mock 系统命令、注册表和原生写入，使用临时目录；覆盖下方关键失败分支。参考旧测试中的 fixture 和故障案例，不把旧测试结果冒充新版证据，不自造大型测试框架。
5. README：准确更新 Python 迁移状态与测试命令，去掉新版 PyInstaller 示例中已不需要的 PS1 资源；不宣称完成打包或真机写入验收。

允许修改：src/core/、src/desktop/operations.py、src/desktop/api.py，必要时 src/main.py；新增 tests/python/；README.md；本任务 IMPLEMENTATION.md。
禁止修改：src/web、tests/web、旧 PS1/C#、构建发布脚本、依赖配置、需求与 TASK/REVIEW。需要超范围时报告原因。

## 现有语义与对照入口

- src/PowerPlan.Core.ps1 为主要迁移对照：命令超时、严格 GUID/uint32/名称校验、/query 和 /qh 中文英文解析、备份文件、计划 CRUD、参数写入及回滚。
- src/PowerPlan.UI.ps1：仅迁移 Read-Appearance/Save-Appearance（约 63–82 行）及 Get-VisibilityEntries（约 588–602 行），不迁移 WinForms。
- src/desktop/operations.ps1 明确 action 与返回结构。不能漏掉 copy/rename/delete/export/import/snapshot/save/visibility/reveal/restoreVisibility/appearance/setAppearance。
- 路径保持 LOCALAPPDATA/PowerPlanManager 下 Backups、VisibilityBackups、appearance.json，兼容旧 JSON 与 .pow；测试必须可定向临时目录，不污染实际用户配置。
- 计划业务返回 Id/Name/IsActive，前端列表 list_plans 继续使用 id/name/active/timeouts。
- snapshot 返回 PlanId/RawOutput/Settings/SettingsError，Settings 中 GroupId/GroupName/SettingId/Name/Unit/Min/Max/Increment/AcValue/DcValue/Choices/MetadataError/ReadOnlyReason 保持；数组在空或单项时仍为数组。
- visibility 返回 entries/records/invalid；entry 的 Kind 为“整个分类”或“单个设置”，Snapshot 属性含 GroupId/SettingId/Exists/Kind/Value/Hidden；Key 为 group/setting，分类入口的 setting 为空。
- registry 属性单独读分类与设置节点，不能把合并后的 mask 当成原属性。无分组 GUID fea3413e-7e05-4911-9a71-700331f1c294 按旧实现处理。

## 验收标准

- AC01：所有 action 已连接 Python 实现；新版 Python 代码无启动 powershell.exe/pwsh 或引用旧业务脚本的执行路径，未知 action 与非法参数拒绝执行。保留公开接口及前端数据结构。
- AC02：系统 powercfg 使用 SystemRoot/System32 下绝对路径、参数列表、无 shell 拼接，隐藏窗口，超时和非零退出给出清楚错误；GUID 拒绝零值/非法格式，名称拒绝空值、超长及控制字符；不因中文/空格/引号路径而拆错参数。
- AC03：复制生成新 GUID 且不自动启用；重命名/删除在备份前后检查目标与预期名称，禁止删除活动或最后计划；删除后重新核对。复制/导入部分完成时提示生成的 GUID，不自动删除未知状态的计划。
- AC04：导入只创建新计划，恢复沿用导入为新计划语义；导出/备份保留 .pow 扩展、16B–64MiB 大小、目录/ADS/NUL、覆盖确认及临时文件原子发布保护。备份失败不继续业务写入，操作结果含本次备份路径。
- AC05：按旧版支持中文和英文 /query /qh 输出，范围、枚举及 AC/DC 可正确读取，解析失败给 SettingsError；未知/不完整/重复/歧义元数据保持只读或拒绝，不能默认填零。重复设置 GUID 拒绝；校验整数范围、步长与枚举。
- AC06：save 不信任前端提供的可写范围；重新读取实际元数据与基线，检查冲突→校验→备份→写入前再次核对→逐侧写入和读回。失败只恢复本次尝试且仍等于本次目标值的字段，跳过外部改动/未知状态；核对恢复结果并报告备份路径。刷新活动计划仅在它当前仍为目标时执行，不能重新启用已被外部切走的计划。
- AC07：隐藏项显示仅清 bit0，保留其他属性位；按旧版跨进程命名 mutex 串行化，Prepared 备份先落盘再写；恢复校验路径、大小、Schema、Machine、GUID、uint32、Before/After 和 Phase，拒绝跨机器/外部冲突/重复恢复；读回确认后更新 Applied/Restored。异常保留可恢复记录，不能误报成功。
- AC08：appearance 兼容原 Mode/Accent 白名单，损坏或过大偏好回退默认，保存采用临时文件和原子替换，不因配置损坏阻止打开。
- AC09：必要模拟测试覆盖正常调用与至少：非法参数、备份失败阻止写入、备份期间冲突、部分写入失败后恢复、外部改动不被回滚、隐藏位保留/恢复冲突、偏好损坏、未知 action。已有前端测试保持通过；只读实机核对计划列表/snapshot/visibility（若环境允许），不执行真实写入。

## 验证与交付

可用 Python 3.11、Node；无需 pywebview 也应可测试业务模块。新增 unittest 后命令：python -m unittest discover -s tests/python -p "test_*.py"。已有回归：node tests/web/t001-ui-flow.test.mjs；git diff --check。使用系统读操作仅限列举/查询及注册表读取，禁止真实修改计划或属性、弹授权、写实际外观配置。

实施后以少量有效测试验证关键流程；通过后不要重复相同检查或扩展无关测试。报告实际命令/退出码、AC 对应实现、最终文件哈希、未验证项与剩余缺陷。状态“待 Codex 验收”，写入 IMPLEMENTATION.md 后停止修改。不创建额外执行者，不提交/推送/发布，不读取凭据或输出环境变量。
