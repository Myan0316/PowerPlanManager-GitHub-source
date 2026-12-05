# T001 实现报告

- 任务：T001 界面结构与分类交互（TASK.md 版本 1）
- 状态：**待 Codex 验收**
- 实现者：dsh
- 规划与验收：Codex

## 1. 基线

- 工作目录：`C:\Users\陈彦铮\Documents\GitHub\PowerPlanManager-GitHub-source`
- 基线提交：`ed3871b7339a8b18757f18fd325a3fee9cc33883`（`ed3871b`）
- 实施前已有未提交内容（均已保留，未回退）：
  - 已修改：`src/web/editor.js`、`src/web/index.html`
  - 未跟踪：`docs/DSH_AUTH_TROUBLESHOOTING.md`、`docs/REQUIREMENTS_PYTHON_HANDOFF.md`、`docs/REQUIREMENTS_VNEXT.md`、`tasks/`
- `tasks/T001-ui-flow/baseline-hashes.json` 记录了实施前文件哈希；其中 `app.js`、`management.js`、`styles.css` 与 HEAD 一致，`editor.js`、`index.html` 包含实施前已有修改。这些修改中已有的“按分类分组、隐藏项分类筛选”意图已保留并扩展到本轮的分类导航、设置列表和详情区域中。
- 未修改 `TASK.md` 验收标准，未修改 `REVIEW.md` 结论，未修改任何 Python、PowerShell 业务、构建/依赖配置或需求文档。
- 未安装新依赖，未改变 `window.pywebview.api` 的 action 与 payload 契约，未执行任何真实电源写入。

## 2. 最终未提交改动文件

本轮修改/新增：

| 状态 | 文件 | 说明 |
| --- | --- | --- |
| M | `src/web/app.js` | 主页区分“当前启用”和“正在查看”；保留全部入口 |
| M | `src/web/editor.js` | 高级设置与隐藏项的分类导航、列表、详情、搜索、草稿和保存状态 |
| M | `src/web/index.html` | 主页当前启用信息；重写编辑器和隐藏项模板为分类/列表/详情结构 |
| M | `src/web/management.js` | 待保存数量、关闭确认、处理中状态和错误恢复 |
| M | `src/web/styles.css` | 三栏编辑布局、响应式窄窗口、焦点、滚动和深色主题适配 |
| ?? | `tests/web/fake-dom.mjs` | 测试用最小 DOM，仅供下方测试脚本使用 |
| ?? | `tests/web/t001-ui-flow.test.mjs` | 模拟 bridge 的 T001 交互测试，无新增运行时依赖 |
| ?? | `tasks/T001-ui-flow/IMPLEMENTATION.md` | 本报告 |

保留但不属于本轮修改的未跟踪内容：`docs/DSH_AUTH_TROUBLESHOOTING.md`、`docs/REQUIREMENTS_PYTHON_HANDOFF.md`、`docs/REQUIREMENTS_VNEXT.md`、`tasks/`（其中包含任务单、启动日志和原有 `REVIEW.md`）。

最终文件 SHA-256（供验收核对）：

```text
0894900E7521B8BDD0856FA7F38C608DDC6D2BBDC04F03E22170B020E00C3C0D  src/web/app.js
9E8794540951E4D11C55FA0B697CF720792D452743F44F089C6DE01C653EF280  src/web/editor.js
E931E094620008C66827E9DE0D0AF1445960A25DFEF5F60A416419EE8015DDE1  src/web/index.html
5F41E5B5E24A0167930020E5B87958417624B310F6CC9C32E6F9D778073EA566  src/web/management.js
930C0B79E128453A13FBCE4BDDE8FEF2FD2A5BCA36016398F7CD94C391A142D2  src/web/styles.css
E5122F3EF6A424775D43104330976E0F22648D92DBBAEEBF694EF17AC8A3E2D0  tests/web/fake-dom.mjs
60CD43D0565B41C5BEC22F4939D6DBD466B8C8DA71B833017A9A2D43658AC9D8  tests/web/t001-ui-flow.test.mjs
```

## 3. 逐项 AC 实现

### AC01 主页区分启用/选中计划并保留入口

- `src/web/app.js` 的 `render()`：
  - 左侧新增“当前启用：<计划名>”（`#active-plan`）。
  - 计划列表使用 `aria-pressed` 表示正在查看，活动计划显示“当前启用”徽标；`#state` 显示“当前启用 · 正在查看”或“未启用 · 正在查看”。
  - 启用按钮在活动计划上显示“当前已启用”并禁用。
- 主页保留 `[data-tool]` 入口：关闭屏幕、进入睡眠、高级设置、备份与恢复、外观、复制、重命名、删除、技术详情。技术详情仍在“计划管理与技术详情”折叠区，避免干扰常用操作。
- 计划管理删除按钮仍受“当前活动计划/最后一个计划”保护（原有 `updateTools` 逻辑未改变）。

### AC02 高级设置分类导航、设置列表与详情

- `src/web/index.html` 的 `editor-template` 改为：
  - 顶部搜索、隐藏项开关、待保存状态。
  - 左侧 `#category-nav` 分类导航；中间 `#setting-list` 设置列表；右侧 `#setting-detail` 详情编辑区。
  - 不再存在装入全部设置的 `#setting` 长下拉框。
- `src/web/editor.js`：
  - `categoryGroups()` 从当前 snapshot 的实际 `GroupId/GroupName` 生成分类。
  - `categoryName()` 在 `GroupName` 为空时回退到 `GroupId`。
  - 全部分类视图通过 `drawSettingList(..., showGroups=true)` 保留分组标题。
  - 分类筛选只展示该分类的设置；设置列表按钮与详情区分离。
  - 详情区显示设置名称、范围/步长/单位、AC/DC 编辑控件及技术 GUID（`#setting-guid`）。

### AC03 隐藏项分类浏览、全局影响和有效目标

- `src/web/index.html` 的 `visibility-template` 与高级设置使用同一套“分类导航 + 设置列表 + 详情”布局。
- 顶部提示明确：显示属性对本机所有计划共用、修改后需重开 Windows 高级电源设置、不会解锁硬件不支持的能力。
- `src/web/editor.js` 的 `openVisibility()`：
  - 分类入口和单项都在列表中，标签以“整个分类 · …”/“单个设置 · …”区分。
  - 详情区分“分类入口：只改变分类显示标记，涉及 N 个参数，参数自身隐藏标记不变”和“单个设置：只改变该项，参数数值和其他属性位保持原样”；所属分类隐藏时额外提示。
  - `reveal` 仅在当前项有快照、无错误、`Hidden=true` 且 `Kind="DWord"` 时可用。
  - `restore-visibility` 仅在当前项存在有效备份记录时可用。
  - 无当前项时两个按钮都禁用。
  - 没有“无差别全量解锁”入口。

### AC04 名称/分类/GUID 搜索、分类联动和空结果

- 高级设置：
  - `matchesSetting()` 搜索 `Name`、`GroupName`、`GroupId`、`SettingId` 和组合 key（GUID 可命中）。
  - 搜索与 `categoryId` 同时过滤；全部分类时保留分组标题。
  - 无结果时 `current/currentKey` 清空，列表显示空状态，详情清空，`save-setting` 禁用。
- 隐藏项：
  - `matchesEntry()` 搜索名称、分类名、分类 GUID 和完整 key。
  - 无结果时 `current` 清空，`reveal`、`restore-visibility` 均禁用，详情显示空状态。

### AC05 草稿保留和取消关闭

- `openEditor()` 的 `drafts` Map 以 `GroupId/SettingId` 为键，记录 `{ac, dc, raw, baseline}`；分类、搜索、隐藏项切换只重绘列表和详情，不重置 Map。
- 重新选择设置时 `drawInputs()` 从草稿恢复 AC/DC/raw；草稿的 baseline 仍保留原计划原设置参数。
- `load()` 刷新 snapshot 后仍保留草稿；当前项消失时只清空选择，不删除草稿。
- `management.js` 的 `allowClose()` 在有草稿时使用带数量的放弃/取消确认；取消时阻止关闭，草稿保留。编辑器的分类/搜索/隐藏项切换不属于关闭，不会触发放弃。

### AC06 真实变更数量、逐项保存和失败保留

- `draftChanged()`/`changedDrafts()` 只统计 AC/DC 数值真正不同于 baseline 的设置；改回原值不计入。
- `#draft-status` 显示“N 项待保存”；无修改显示“无待保存修改”。
- 保存按钮文案为“保存当前项”，`#save-scope` 明确“仅保存当前项；其他 N 项草稿会保留”，没有批量保存语义。
- 保存预览说明计划、设置、AC/DC 旧值→新值、作用范围和备份。
- `saveCurrent()`：
  - 预览取消直接返回，不删除草稿。
  - 后端成功后只删除当前 key 的草稿，其他草稿保留。
  - 后端异常时草稿不删除，错误信息通过 `runAction` 显示；不会显示成功文案。
- 保存成功后刷新主页计划列表以更新常用参数显示。

### AC07 AC/DC、只读、防重复和异常恢复

- AC/DC 字段分别从 `AcValue`/`DcValue`（或草稿对应值）读取；保存 payload 继续传 `id`、`setting` baseline、`ac`、`dc`。
- 只读项在详情中显示后端 `ReadOnlyReason`，AC/DC 控件禁用，保存按钮禁用，列表中显示“只读”标签。
- `management.js` 的 `runAction()` 使用 `working` 同步锁；处理中设置 `panel-body.inert`、`aria-busy`，阻止重复写入；`finally` 中恢复 `inert` 和 `aria-busy`。
- 保存/显示/恢复异常时走 `catch` 显示后端错误，`finally` 恢复控件；不会在异常后显示成功提示。
- 隐藏项开关加载失败时恢复复选框原状态，避免控件状态与列表不一致。

### AC08 键盘、焦点和窗口布局（静态部分已实现，实机未验证）

- 分类导航、设置列表项、保存、显示、恢复均为原生 `<button>`；搜索为原生 `<input type="search">`；AC/DC 为原生 `select`/`input`。
- 未设置 `tabindex="-1"`；`styles.css` 为 `button`、`summary`、`input`、`select` 提供 `:focus-visible` 轮廓。
- `dialog` 设置 `max-height: 90vh` 和 `overflow: auto`；编辑区在 `max-width: 760px` 时折叠为单列，分类导航横向换行；`max-height: 620px` 时缩小列表高度，主要动作可滚动到达。
- 真实键盘操作、1000×700 渲染、125%/150% 缩放下的实际布局未在桌面容器中执行，见第 6 节。

## 4. 实际验证命令、退出码与证据

执行环境：Windows，Node.js `v26.13.1`。

### 4.1 语法检查

```powershell
node --check src/web/app.js
node --check src/web/editor.js
node --check src/web/management.js
node --check tests/web/fake-dom.mjs
node --check tests/web/t001-ui-flow.test.mjs
```

实际结果：以上 5 条命令退出码均为 `0`。

### 4.2 模拟 bridge 交互测试

```powershell
node tests/web/t001-ui-flow.test.mjs
```

实际输出：

```text
PASS AC01 主页区分当前启用与正在查看，保留全部入口
PASS AC02 高级设置使用分类导航、分组列表和详情，未知分类回退 GUID
PASS AC04 名称/分类/GUID 搜索与分类联动，无结果清空目标并禁用保存
PASS AC05/AC06 草稿跨分类、搜索、隐藏项保留；只清除已保存项
PASS AC03/AC04 隐藏项分类浏览、全局影响说明及有效目标按钮
PASS AC08 控件为原生可聚焦元素，布局有窄窗口与滚动回退

T001 UI flow tests passed.
```

退出码：`0`。

测试方式：

- `tests/web/fake-dom.mjs` 实现本页面前端实际使用的少量 DOM API，不安装 jsdom/Playwright 等新依赖。
- `tests/web/t001-ui-flow.test.mjs` 按 `index.html` 的脚本顺序拼接执行真实的 `management.js`、`editor.js`、`app.js`，并注入模拟的 `window.pywebview.api`。
- 模拟数据包含：两个电源计划、处理器/睡眠/显示/未知分类、多项 AC/DC 参数、枚举项、只读项、隐藏项、隐藏分类、属性备份记录、保存拒绝和延迟保存。
- 覆盖点：
  - AC01：当前启用/正在查看切换、启用计划、全部工具入口。
  - AC02：分类导航、分组标题、未知分类 GUID 回退、无全量设置下拉框、只读详情。
  - AC04：名称/GUID/分类搜索、分类与搜索联动、无结果清空编辑目标并禁用保存/显示/恢复。
  - AC05/AC06：跨分类/搜索/隐藏项草稿保留、真实变更数、取消关闭、取消预览、保存当前项、其他草稿保留、后端拒绝保留草稿。
  - AC07：AC/DC 对应、保存 payload、只读原因、处理中重复点击只写入一次、异常后恢复控件且不误报成功。
  - AC08：仅做静态检查（原生控件、焦点 CSS、窄窗口媒体查询、dialog 滚动）。

### 4.3 差异与静态结构检查

```powershell
git diff --check
```

退出码：`0`。Git 仅提示 `editor.js`、`index.html`、`styles.css` 的 LF→CRLF 行尾转换警告，没有空白错误。

额外检查：

```text
HTML 标签平衡检查 => exit 0
html errors: none
html unclosed: none

el() ID 引用检查 => exit 0
el() ID references: 38 missing: none
```

- HTML 检查使用 Python `html.parser` 遍历 `src/web/index.html`，结果无未闭合/错配标签。
- ID 检查扫描 `management.js`、`editor.js`、`app.js` 中的 `el("...")` 引用，与 `index.html` 中的 `id` 对比，38 个引用全部存在。

### 4.4 工作区状态证据

```text
 M src/web/app.js
 M src/web/editor.js
 M src/web/index.html
 M src/web/management.js
 M src/web/styles.css
?? docs/DSH_AUTH_TROUBLESHOOTING.md
?? docs/REQUIREMENTS_PYTHON_HANDOFF.md
?? docs/REQUIREMENTS_VNEXT.md
?? tasks/
?? tests/web/
```

`git diff --stat`：5 个已跟踪文件，`583 insertions(+), 128 deletions(-)`；`tests/web/` 和 `tasks/T001-ui-flow/IMPLEMENTATION.md` 为未跟踪新增。

## 5. 未执行检查及原因

1. **未启动真实 WebView2/pywebview 桌面窗口**
   - 本环境 `python -c "import webview"` 检查为未安装（`webview False`），无法加载项目实际的 pywebview 容器。
   - 尝试无头 Chrome/Edge 时，DSH 沙箱拒绝其进程/命名管道：Chrome 报 `mojo\public\cpp\platform\platform_channel.cc:112 Check failed`（拒绝访问）；Python Playwright 启动子进程报 `PermissionError: [WinError 5]`。
   - 因此未执行真实桌面点击、键盘 Tab/Enter、焦点环截图和实际 1000×700 / 125% / 150% 渲染检查；AC08 只完成了静态实现和静态断言，不能标记为实机通过。

2. **未执行真实电源写入或真实 PowerShell/Python 后端调用**
   - T001 只做前端交互；测试使用模拟 bridge，没有调用 `powercfg`、`operations.ps1` 或任何真实电源 API。
   - 备份、写后读回、部分失败回滚、显示属性冲突检查属于后端/后续阶段，本报告不宣称已验证这些后端行为。

3. **未运行旧 `scripts/test.ps1` 或旧 GUI 测试**
   - 任务单明确说明旧测试不能代表本阶段前端验收；且旧测试可能触及旧业务/真实电源操作，因此未作为 T001 证据。

4. **未提交、推送、发布或修改凭据**
   - 工作区保留全部改动，供 Codex 独立审查。

## 6. 交付说明

本轮交付后停止修改，等待 Codex 验收。状态为 **待 Codex 验收**，不自行宣布通过。若验收要求真实桌面/缩放手测或后端集成验证，需要在具备 pywebview/WebView2 且允许桌面进程的环境中另行执行。
