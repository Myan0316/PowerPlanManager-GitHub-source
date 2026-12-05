# T001：界面结构与分类交互

- 版本：1
- 状态：R04 已修复；真实 Chromium 与原生 WebView2 布局/交互通过；Windows 实际 125%/150% 系统 DPI 矩阵未验收，详见 REVIEW.md。
- 当前实施与验收：Codex；2026-12-04 用户明确停止使用 dsh。历史派发记录保留。
- 工作目录：C:\Users\陈彦铮\Documents\GitHub\PowerPlanManager-GitHub-source
- 基线提交：ed3871b（实施前再次核对 HEAD 和差异）
- 原有修改：src/web/editor.js、src/web/index.html；未跟踪的 docs/REQUIREMENTS_PYTHON_HANDOFF.md；本轮新增需求和任务文件。均需保留。
- dsh 会话：session-2470085e-cf9d-452b-86d5-c41ec5a55898；run-02 退出码 1，服务端认证拒绝。run-01 记录保留。

## 目标与边界

落实 docs/REQUIREMENTS_VNEXT.md 的 R07–R12 与主页结构；先完成界面交互，不迁移 Python 业务，不引入框架或新运行时依赖，不做真实电源写入。保留逐项保存，明确保存当前项及其他待保存草稿；不在本阶段增加批量保存事务。

## 现有入口与接口

- src/web/index.html、styles.css：主页、弹层模板和外观。
- app.js：计划列表、切换、刷新与 pywebview 连接。
- editor.js：snapshot/save、分类草稿、visibility/reveal/restoreVisibility。
- management.js：操作状态、面板、未保存提示及计划管理入口。
- 保持现有 window.pywebview.api 契约；snapshot 返回 value.Settings，按 GroupId/SettingId 标识设置，AcValue/DcValue 为基线，Choices/Min/Max/Increment/ReadOnlyReason 决定编辑能力。save 继续传 id、setting 基线、ac、dc。
- visibility 的 value.entries 与 records 保持兼容，Key 标识显示属性对象；分类入口和单项操作不能混淆。

## 工作分类及范围

1. 界面：计划主页和低频入口整理；高级设置及隐藏项改成分类导航、设置列表、详情编辑。
2. 状态：保留草稿、当前选择、搜索筛选及返回路径；显示待保存数量；错误恢复与重复操作保护。
3. 验证：以模拟桥接数据覆盖关键交互，补少量可重复执行的测试，不新增庞大工具链。

允许修改 src/web/；必要的前端测试可新增于 tests/web/。允许编写本任务 IMPLEMENTATION.md。不修改 Python、旧 PowerShell 业务、构建与依赖配置、需求及验收标准。需超出范围先报告。

## 验收标准

- AC01：主页区分启用与选中计划；常用编辑、启用、计划管理、备份恢复、外观及技术详情均可到达，无丢失入口。
- AC02：高级设置按实际分类导航和列表展示，不使用全量设置长下拉框；未知分类有名称或 GUID 回退。
- AC03：隐藏项有一致的分类浏览；明确全局影响及分类入口/单项区别；显示、恢复按钮只对有效目标可用。
- AC04：名称/分类/GUID 搜索与分类联动；无结果时清空过期编辑目标，禁用保存、显示和恢复。
- AC05：修改多个设置后切换分类/搜索/隐藏项并返回，草稿仍对应原计划及参数；取消关闭保留草稿。
- AC06：显示真正变更项数量；保存当前项后其他草稿保留，成功才清除此项草稿；取消预览或后端拒绝时不丢数据。
- AC07：AC/DC 对应正确；只读原因可见；正在处理时不能重复写入；异常后控件恢复，提示不误报成功。
- AC08：键盘可达，焦点可见；1000×700 和窄窗口以及 125%/150% 缩放下主要动作可见或可滚动到达。

## 验证方法

在项目根目录运行现有 JS 语法检查：

```powershell
node --check src/web/app.js
node --check src/web/editor.js
node --check src/web/management.js
git diff --check
```

语法检查不代表交互通过。用模拟 bridge 提供至少两个分类、多项参数、只读项及隐藏属性记录，复现 AC02–AC07，并记录实际测试命令、步骤与结果。检查键盘和窗口尺寸；不能执行桌面交互时明确记录未验证。不得以 file 模式仅支持计划列表的演示数据代替编辑器验证。旧 scripts/test.ps1 不能代表本阶段前端验收。

## 交付

实现后写 tasks/T001-ui-flow/IMPLEMENTATION.md，逐项列出 AC 对应实现、修改文件、执行命令及退出码、截图或测试证据位置、未验证项及限制，状态为待 Codex 验收。完成后停止修改，由 Codex 独立检查并生成 REVIEW.md。

变更记录：v1，2026-12-03，首阶段准备。


