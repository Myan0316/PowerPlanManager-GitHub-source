# T001 验收记录

- 日期：2026-12-03
- 对应任务版本：1
- 当前结论：REWORK（2026-12-04 目视发现 R04 分类文字重叠；原生 WebView2 和实际系统缩放仍待验证，详见末节）
- 最新 dsh 会话：session-2470085e-cf9d-452b-86d5-c41ec5a55898；下文保留 run-01 历史记录。

## 实际证据

通过本机 dsh headless 启动，显式使用 workspace-write 与 approval-policy never。进程 PID 23640 已退出，退出码 1。run-01.jsonl 包含会话、首轮事件与 final；final.reason.kind 为 error，错误代码 MISSING_CREDENTIAL。deepseek-official 路由未取得 API key。没有 completed 事件，不能认定实现完成。

此次运行的前端文件哈希与 baseline-hashes.json 一致，没有新增生产代码改动。派发前已有 editor.js/index.html 修改保留。本轮没有执行真实电源写入。

## 验收范围

AC01–AC08 均未验证，本次未开始功能实现。不得将此记录视为代码审查通过。日志保存在本任务目录，原始日志不自动提交。

## run-01 时的判断（已被后续启动纠正更新）

需在本机为实际 headless 使用的 DeepSeek 路由配置可用认证；进程错误提示支持凭据服务或启动环境的 DEEPSEEK_API_KEY。不得在聊天或日志中提供密钥，不由 Codex读取、复制或修改现有密钥，不切换用户选定模型路由。

配置可用后核对差异，更新状态并串行重试；前次进程已退出，真实 session ID 如上。无需重写任务需求。

## 启动纠正

核对之前任务记录，已确认成功通道为仅向 dsh 子进程传入本机保存的 API key。run-01 遗漏了该步骤；不是用户需要重新配置凭据。现在用相同通道启动 run-02，不更改永久配置或模型路由。此前启动阻塞结论仅描述 run-01，功能验收仍未开始。

## run-02 实测结果

已沿用之前成功的认证路径，仅通过子进程环境提供已保存密钥。会话 session-2470085e-cf9d-452b-86d5-c41ec5a55898；进程退出码 1，final.reason.kind=error，code=AUTH，status=401，服务端报告 API key invalid。此次已不再是 MISSING_CREDENTIAL，而是提供方拒绝所传密钥；仅凭此结果无法判断是否发生撤销、更新或其他账户变化。没有工具执行或生产代码修改。需要用户在本机核对/更新该路由的有效凭据，勿在聊天中提供密钥。

## 持久化与恢复入口

2026-12-03：已将通用排查流程和本机已验证方式保存至个人技能 codex-dsh-workflow 的 references/dsh-auth.md，并从技能入口及调用约定链接。项目摘要见 docs/DSH_AUTH_TROUBLESHOOTING.md。只更新文档，未重新请求模型或修改认证。

## 用户要求继续后的单次认证验证

2026-12-03：凭据文件修改时间未晚于 run-02。根据用户新的继续指令进行一次 read-only / never 验证，未调用工具。会话 session-197b72a8-5455-4baa-b75a-218ba5cf9676，进程退出码 1，final 为 AUTH 401 invalid key。证据：auth-check-03.jsonl、auth-check-03.stderr.log、auth-check-03-exit.txt。认证仍未恢复，未派发编码；不再自动重试，等待有效认证配置变化。

## 认证恢复

auth-check-04：session-99a96e78-dc9d-4726-95f4-cd6af4c079c2 返回 DSH_CONNECTION_OK，final completed，退出码 0。正式启动 run-03；功能仍待实施验收。

## 独立前端验收与后续顺序

run-03 会话 session-393abeee-bf0c-4f55-91e2-df7e7c9def2f：退出码 0、final completed。Codex 已独立执行 node tests/web/t001-ui-flow.test.mjs（通过）和 git diff --check（通过）。真实临时 Chromium 载入原 HTML/JS 并注入模拟 bridge：分类搜索、AC/DC、两项草稿、隐藏页返回、取消关闭、拒绝保存、单项保存、键盘 Enter/Tab、默认/窄窗口及缩放 CSS 等效视口检查通过，无 pageerror。证据见 evidence/browser-review.json 与截图；未验证原生 WebView2/Windows DPI。截图目视读取曾被宿主审批额度拒绝，不宣称完成目视验收。用户现要求继续后端迁移，独立推进 T002，保留本阶段限制。

## 2026-12-04 目视复验：REWORK

Codex 已实际读取全部六张历史截图。T002 accepted-hashes.json 的 35 个源码/测试文件与当前工作区完全一致；node tests/web/t001-ui-flow.test.mjs 六组通过，git diff --check 退出 0。

R04（AC02/AC08）：desktop-default.png 和 125pct-css-equivalent.png 中，长 GUID 分类文字超出按钮，与相邻分类重叠。最小窗口及150%等效截图中保存动作可到达；高级及隐藏管理布局和全局影响说明可见。疑点为 flex 列表高度受限而子项允许收缩；需要实际渲染回归，不可用现有无横向溢出断言代替。具体交接见 NATIVE-TASK.md。

截图读取阻塞已解除；当前结论由 BLOCKED 更新为 REWORK（发现可复现可视缺陷）。Windows 原生 WebView2 与实际125%/150%系统DPI仍未验证；CSS等效视口不计为系统DPI通过。

首次派发原生收尾被自动审批拒绝，未启动 dsh、未读取认证、未产生代码改动。拒绝理由：未确认本轮读取既有 DeepSeek API 密钥并传给 dsh 子进程的用途授权。已向用户请求明确授权，待回复后沿用现有通道。未改动系统电源配置。


环境准备：已创建忽略目录 .local/venv，未修改 requirements.txt。安装 pywebview==6.2.1 在下载阶段长时间无后续输出；升级虚拟环境 pip 的尝试同样无进展，已按进程 ID 与命令行核对后终止这两次安装。当前不能认定依赖安装成功，不保留后台安装或 dsh 执行进程。下一次先恢复依赖安装，再运行原生验证。

2026-12-04 后续：用户已明确持续授权，认证疑问已解除，见 docs/DSH_AUTH_TROUBLESHOOTING.md。pywebview 安装停顿经30秒有界堆栈诊断定位为 pip 用户缓存临时文件创建；通过仅本次进程将 TEMP/TMP 指向 .local/pip-temp 并使用 --no-cache-dir 成功安装 requirements.txt，未改变依赖声明。T003 已独立启动；T001 R04 与原生/DPI验证仍待处理。


## 2026-12-04 Codex 直接接手：R04 修复，原生验收未通过

不再启动 dsh。`src/web/styles.css` 为分类按钮和设置列表直接子项禁用纵向压缩，保留滚动、窄窗横排和换行。真实 Chromium 的文字 Range/按钮矩形检查覆盖 1000×700、940×620、800×560、667×467、420×460；六项交互检查通过，无 pageerror。940×620 截图已目视确认长 GUID 及多行设置名称不再重叠。证据 `evidence/browser-final/results.json` 及 PNG。

可重复命令：设置 NODE_PATH 指向包含 playwright 的 node_modules 后运行 `node tests/web/browser-layout.cjs`。已有 6 组模拟交互测试仍通过。

新增 `tests/web/native_ui.py`：Python mock bridge、真实 WebView2、窗口尺寸、WebView2 zoom、截图及草稿流程；只使用模拟数据，不写真实电源。实际运行在加载 Python.Runtime.dll 时失败，JSON 为 `evidence/native/results.json`；未进入渲染阶段，不能认定脚本后续断言已验证。125%/150% CSS 等效视口不代表 Windows DPI；此项仍未验证。

原生失败源为 .NET Framework 对本地程序集的加载判定（HRESULT 0x80131515）。DLL 无 Zone.Identifier 标记，不存在可解除的下载标记。尝试现代 CLR 发现 pywebview 的内部文件对话框不兼容，已撤回全部相关产品改动。应用域 loadFromRemoteSources 配置被自动审批拒绝，未写入、未启用；未更改系统信任策略。


## 2026-12-04 最终复验：布局与原生交互通过（保留 DPI 限制）

本节取代上文“原生启动失败”的当前结论，早期失败保留为诊断历史。源码虚拟环境继承仓库 Low Mandatory 完整性，执行令牌为 Low；普通目录中的 Python/便携 EXE 为 Medium。用标准 Python 在普通目录创建环境并解压 ZIP 后，.NET/WebView2 正常加载。未修改原目录标签、.NET 信任配置或全局策略。用户批准的 10 个 DLL 已核对 RECORD 哈希，但它们没有下载阻止标记，解除标记不是解决原因。

`tests/web/native_ui.py` 已在真实 WebView2 158.0.4370.45 中完成：1000×700、940×620、420×460，WebView2 zoom 1.25/1.5；长 GUID/多行文本边界、保存按钮可达、AC/DC 独立草稿、搜索空态、隐藏管理返回、取消授权保留草稿、单项保存与键盘焦点均通过。Python 桥接使用模拟计划，不写系统设置。证据 `evidence/native/results.json` 和 PNG；940×620、zoom1.5 截图已实际目视检查，无文字互相重叠。

实测 Form DeviceDpi=96，网页基线 devicePixelRatio=1.25；没有切换 Windows 显示设置。WebView2 zoom 检查不能等同于 Windows 系统 125%/150% DPI 验收；该兼容矩阵仍未完成。浏览器 5 视口、6 交互及原有 6 组 JS 测试也通过。
