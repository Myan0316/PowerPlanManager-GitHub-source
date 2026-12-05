# T003 按需 Windows 授权 · 实施报告

- 任务单：`tasks/T003-elevation/TASK.md` v1
- 状态：**待 Codex 验收**
- 基线：`ed3871b` 加现有 T001/T002 未提交工作；`tasks/T003-elevation/baseline-hashes.json`
- 实现范围：`src/core/`、`src/desktop/`、`src/main.py`、`src/web/` 的授权提示/草稿/忙碌状态、`tests/python/`、`tests/web/`、`README.md`、本报告
- 未修改：旧 PS1/C#、构建依赖、T001 布局/DPI、显示缩放、安全设置、认证或环境变量
- 未创建其他执行者；未安装第三方依赖；未提交、推送或发布
- 未执行真实电源写入、注册表写入、真实 `.pow` 导入或 UAC 授权；所有写路径均由 mock 覆盖

## 1. 实施结果

### 1.1 默认普通权限，按需提权

普通进程负责列表、读取、备份、业务校验、写后读回、回滚和用户文件 I/O。写动作不再要求“以管理员身份重启整个程序”，也不再在错误文本里提示用户重启。

每个写原语先以当前令牌执行：

1. `core.elevation_server.execute_local` 做独立参数/绑定/当前状态校验后执行原语。
2. 仅当原语返回**结构化权限拒绝**（`PowerCfgError.access_denied`，或 `PowerWriteSettingAttributes` 返回 5/1314），且进程未提升时，调用 `assert_unchanged` 重新读取系统状态。
3. `assert_unchanged` 必须证明目标状态仍是“旧状态”才允许请求授权；如果目标值已到达，报告“结果未确认”并**不重试**；如果是第三种状态，报告状态冲突并停止。
4. 通过 `ShellExecuteExW(verb="runas")` 启动一次短时 helper，helper 与本次操作绑定；该操作后续原语复用同一 helper 会话，避免每次原语都弹 UAC。
5. helper 或已提升进程执行原语后，普通进程仍负责最终读回和业务成功判定。

这样避免了“任何异常都提权”和“部分成功后整批重放”：重试的始终是同一个原语，且重试前已证明没有发生该原语的写入。

### 1.2 各写动作的权限路径

| 动作 | 绑定到 helper 会话的原语 | 普通进程保留的业务 |
| --- | --- | --- |
| activate | `setactive` | 读取当前活动计划、写后重新 `list_plans` 确认 |
| copy | `duplicate` + `changename` | 新 GUID 生成/冲突检查、复制后读回、失败提示新 GUID |
| rename | `changename` | 修改前备份、名称冲突检查、写后读回 |
| delete | `delete` | 备份、活动/最后计划保护、删除后确认不存在 |
| import | `import`（仅暂存文件） | 先读取/校验 `.pow`、复制到受控暂存、导入后读回、清理暂存 |
| save | `setacvalueindex`/`setdcvalueindex` + 可选 `setactive` | 备份、范围/步长/枚举/基线校验、逐侧写入、逐侧读回、定向回滚 |
| reveal / restoreVisibility | `PowerWriteSettingAttributes` 的受限 `clear`/`restore` | 属性备份记录、冲突检查、读回、恢复记录 |

`export`、`appearance`/`setAppearance`、`list_plans`、`snapshot`、`visibility`（读取）不进入授权路径。`export` 直接调用普通权限的 `powercfg /export`；外观写入只写用户目录 JSON。

### 1.3 helper 会话与独立校验

`core.elevation.SessionConfig` 在启动 helper 前固定本次操作绑定：

- `activate`：目标 plan GUID
- `copy`：源 plan、新 GUID、新名称
- `rename`：目标 plan、新名称
- `delete`：目标 plan
- `import`：新 GUID、暂存 ID
- `save`：plan/group/setting
- `visibility`：group/setting（分类入口 setting 为空）

`core.elevation_server` 对所有请求重新验证：

- 操作/命令白名单；`copy` 只允许改新 GUID，`rename` 只允许改绑定 plan，`delete` 必须匹配预期名称且不能删活动/最后计划。
- GUID 格式、非零 GUID、名称长度/控制字符、uint32 数值、枚举/范围/步长、AC/DC 基线。
- 当前状态：目标 plan 存在/不存在、活动计划、复制目标不存在、设置当前 AC/DC 与请求基线一致、显示属性当前值与请求基线一致。
- 显示属性只允许两种受限变换：`clear` 必须等于 `current & ~1`；`restore` 必须只恢复 bit0 且其他位保持不变。helper 不接受任意属性值。
- `import` 不接受请求里的任意路径：请求只带 32 位十六进制暂存 ID，helper 从自己的 `%LOCALAPPDATA%\PowerPlanManager\ElevationStaging\<id>\plan.pow` 解析，校验 realpath  containment、普通文件、非符号链接/重解析点、16B–64MiB；普通进程先读取并校验原文件。
- 写后由 helper 先做读回；普通进程再做最终读回。写后读回失败一律 `unconfirmed`，不报告成功或“无改动”。

### 1.4 IPC 与安全边界

- 本地命名管道：`\\.\pipe\PowerPlanManager-Elevation-<128-bit hex>`。
- 服务端使用 `FILE_FLAG_FIRST_PIPE_INSTANCE`、`nMaxInstances=1`、`PIPE_REJECT_REMOTE_CLIENTS`。
- DACL：`D:P(A;;GA;;;<当前用户 SID>)`；不授予 Everyone/Authenticated Users/Builtin Users，不开放远程。
- 客户端连接后验证：
  - `GetNamedPipeServerProcessId` 等于实际启动的 helper PID；
  - 服务端进程 SID/会话与父进程一致；
  - 父进程连接前核对 helper 进程 SID/会话，跨账户直接拒绝。
- 服务端 `GetNamedPipeClientProcessId` 验证：
  - 客户端 PID 等于命令行传入的父 PID；
  - 客户端创建时间等于父进程创建时间（防 PID 重用）；
  - 客户端 SID/会话与本 helper 一致；跨账户 UAC 拒绝。
- 消息：协议版本 1；4 字节小端长度前缀；UTF-8 严格 JSON；单帧上限 64KiB；拒绝重复 JSON 键、非对象、未知字段、超长、畸形、NaN/Infinity。
- 会话：随机 UUID session ID、单调递增 Seq、一次性 RequestId UUID、过期时间（默认 300 秒）、服务端记录已用 RequestId，重放/乱序/过期拒绝。
- 没有 pickle、eval/exec、通用 shell、HTTP、仅凭可猜 token 的文件；helper 不提供任意命令/文件/DLL/注册表路径。
- 系统调用使用绝对路径：`%SystemRoot%\System32\powercfg.exe`；`kernel32/advapi32/shell32/powrprof` 优先从绝对 `System32` 路径加载。
- 句柄/进程有界清理：父进程关闭管道、等待 helper 退出，超时/异常时终止；helper 有会话过期自终止 watchdog；失败响应不包含 traceback。

### 1.5 取消、失败、超时和未知结果

- UAC 取消（ShellExecuteEx 返回 1223）：`ElevationCancelled`，提示“已取消 Windows 授权，未执行写入；草稿已保留”。不写、不重试、不再弹第二次 UAC。
- helper 启动失败 / 连接超时：区分为 `start_failed`、`connect_timeout`；明确“未执行写入”，清理进程和句柄。
- 执行超时 / helper 崩溃 / 写后读回失败：`unconfirmed`；提示结果未确认，请刷新核对，不报告成功或“没有变化”。
- 组策略拒绝（1260）：`policy_denied`；不重试、不提权绕过。
- 普通权限原语被拒绝但目标状态已到达：`unconfirmed`，不重试；第三种状态：`state_changed`，停止。
- `PlanApi` 在一次 `unconfirmed` 后设置 `_unknown_state`；阻止后续 activate/copy/rename/delete/save/reveal/restoreVisibility 和导入/恢复写操作，直到成功的 `list_plans` 刷新清除。
- 单写锁改为非阻塞：重复提交直接拒绝，不排队造成后续隐式写入；UI 的 `busy`/`working` 仍保留。

### 1.6 草稿与界面

- 高级设置保存失败/取消/未知结果时不删除草稿；只有成功读回后才清除当前项。失败后 `panel-body` 解除 inert，保存按钮可用，用户可重试。
- 首页操作失败时不再清空计划列表；错误提示追加“请刷新核对后重试”。
- 操作进行中提示“处理中…如出现 Windows 授权窗口，请确认后再继续。”
- 关闭窗口/面板时仍按现有草稿计数确认；授权等待期间不允许关闭操作。

### 1.7 入口

- `src/main.py` 在导入 `desktop.window`/pywebview **之前**检查 `--elevation-helper` 并转交 `desktop.helper`。
- `src/desktop/helper.py` 只导入 `core.elevation_server`，不导入 GUI。
- 源码模式：`sys.executable -m desktop.helper --elevation-helper ...`，工作目录为 `src`。
- frozen 模式：`sys.executable --elevation-helper ...`（同一 EXE 自启动），分支已实现；未实际打包验证。

## 2. 文件

| 文件 | 内容 |
| --- | --- |
| `src/core/elevation.py` | 协议帧、严格 JSON、SessionConfig、Win32 身份/管道/`ShellExecuteExW`、`ElevationClient`、错误类型 |
| `src/core/elevation_server.py` | helper 参数、管道服务端、请求头校验、白名单/绑定/当前状态校验、原语执行、`assert_unchanged` |
| `src/core/privileged.py` | `WriteSession`：直接原语 → 结构化拒绝 → 状态未变 → 单次 helper 会话；取消后不再请求授权 |
| `src/desktop/helper.py` | 无 GUI 的 helper 入口 |
| `src/main.py` | helper 先于 GUI 分发 |
| `src/desktop/api.py` | 非阻塞单写锁、未知状态阻断、真实 API 路由接入 |
| `src/core/power_plans.py` | activate 走授权路径 |
| `src/core/plans.py` | copy/rename/delete/import 走授权路径；导入暂存与读回确认 |
| `src/core/settings.py` | AC/DC 写原语走授权会话；取消不触发回滚 UAC；未知状态传播 |
| `src/core/visibility.py` | 显示属性写走授权会话；结构化 `NativeWriteError`；绝对路径 powrprof |
| `src/core/system.py` | `PowerCfgError` 结构化权限/策略分类；绝对路径 powercfg |
| `src/web/app.js` | 失败时保留计划列表 |
| `src/web/management.js` | 授权等待提示 |
| `README.md` | 按需授权说明、测试命令、未验收范围 |
| `tests/python/elevation_support.py` | 协议/管道测试辅助 |
| `tests/python/test_elevation_protocol.py` | 帧、配置、响应、启动取消/分支、原生只读 |
| `tests/python/test_elevation_server.py` | 原语状态校验、服务端重放/未知字段/超长、真实管道 DACL/对端校验、真实管道帧 |
| `tests/python/test_privileged.py` | 直接成功、权限拒绝提升、取消、策略拒绝、超时、已提升不递归、保存取消不回滚 |
| `tests/python/test_elevation_routes.py` | `PlanApi` 锁/未知状态/文件路由、helper/GUI 入口隔离 |
| `tests/web/t003-elevation-ui.test.mjs` | 授权取消/未知结果保留草稿，成功只清除已保存项 |

## 3. 关键接口/协议

- `elevation.SessionConfig(operation, plan_id=..., new_id=..., name=..., group_id=..., setting_id=..., staging_id=...)`
- `elevation.ElevationClient(config).start()/request(command, payload)/close()`
- `privileged.open_session(operation, **binding)` → `WriteSession`
- `WriteSession.set_active/duplicate/rename/delete/import_plan/set_value/set_visibility`
- `elevation_server.HelperConfig(session, pipe, session_id, expires, parent_pid, parent_created)`
- `elevation_server.execute_local(session, command, payload)`、`assert_unchanged(...)`、`serve(config, executor=None)`
- `PlanApi._exclusive()`、`PlanApi._unknown_state`

请求头：

```json
{
  "Version": 1,
  "SessionId": "<uuid>",
  "Seq": 1,
  "RequestId": "<一次性 uuid>",
  "Expires": 1760000000,
  "Command": "setactive",
  "Payload": {"PlanId": "...", "ExpectedActive": "..."}
}
```

响应固定字段：`Version/RequestId/Ok/Result/Code/Message/Unconfirmed`。错误码包括 `access_denied`、`policy_denied`、`state_changed`、`validation`、`unconfirmed`、`protocol_error`、`cancelled`、`start_failed`、`connect_timeout`、`execution_timeout`、`crashed`。

## 4. 验收标准对应

- **AC01**：`list_plans`、`snapshot`、`visibility` 读取、`appearance`、`export` 不进入 `privileged`；普通启动不发 helper。`activate` 先普通权限尝试，只有结构化权限拒绝且状态未变才请求授权；`is_process_elevated()` 为真时 `WriteSession` 直接本地执行，不递归启动 helper。测试：`test_privileged.py::WriteSessionTests`、`test_activate_uses_direct_primitive_and_reads_back`、`test_elevation_routes.py`。
- **AC02**：第 1.2 节所有动作均有明确路径；备份/校验/冲突/读回/回滚保留在普通进程；`copy`/`rename`/`delete`/`import` 写后重新读回；`save` 逐侧写、逐侧读回、只回滚本次尝试；取消时 `attempted` 不置位，避免回滚二次 UAC；成功只在最终读回后返回。测试：`test_plans.py` 原有 62 项仍通过；`test_privileged.py::test_save_cancel_skips_rollback_and_keeps_backup`、`test_elevation_server.py` 状态校验、`test_operations.py` 路由。
- **AC03**：helper 白名单/绑定/独立校验如 1.3；非本用户/会话、PID/创建时间不符、过期、重放、超长、畸形、未知字段均拒绝。测试：`test_elevation_server.py::ChannelTests`（重放、未知字段、错误 session、序号跳变、超长）、`PeerVerificationTests`（真实管道同 PID 接受、错误 PID 拒绝、跨用户 SID 拒绝、真实管道帧）、`test_elevation_protocol.py::SessionConfigTests`。helper 没有任意路径/命令/DLL/注册表路径入口；export/备份不经过 helper。
- **AC04**：源码与 frozen 启动分支；1223 取消、启动错误、连接/执行超时、崩溃、协议错误均有独立中文提示；未知结果 `unconfirmed`；父进程等待/终止/关闭管道，helper 过期自终止。测试：`test_elevation_protocol.py::LaunchTests`、`test_privileged.py::test_remote_timeout_marks_session_broken_without_replay`、`test_elevation_routes.py::EntryPointTests`。真实 UAC 未执行，见第 6 节。
- **AC05**：备份/校验/冲突/读回/回滚保持；跨账户在管道 DACL 与 SID/会话/PID 双重拒绝；组策略拒绝不重试；`PlanApi` 非阻塞单写锁；未知状态阻断后续写直到刷新；取消/失败保留草稿。测试：`test_privileged.py`、`test_elevation_routes.py::test_single_operation_lock_rejects_instead_of_queueing`、`test_unconfirmed_result_blocks_writes_until_refresh`、`t003-elevation-ui.test.mjs`。
- **AC06**：新增 49 项后端测试（总计 111，原有 62 全部通过）；T001 6 项前端 PASS；新增 T003 3 项前端 PASS；Windows 原生只读验证覆盖 token 身份、DACL、真实管道服务端 PID/帧、`ShellExecuteExW` 符号；真实 UAC/写入未测并在第 6 节明确列出。

## 5. 验证命令与结果

| 命令 | 结果 |
| --- | --- |
| `python -X utf8 -m unittest discover -s tests/python -p 'test_*.py'` | `Ran 111 tests`，`OK`，退出码 0 |
| `node tests/web/t001-ui-flow.test.mjs` | 6 项 `PASS`，`T001 UI flow tests passed.`，退出码 0 |
| `node tests/web/t003-elevation-ui.test.mjs` | 3 项 `PASS`，`T003 elevation UI tests passed.`，退出码 0 |
| `git diff --check` | 退出码 0；仅有既有文件的 LF→CRLF 提示，无空白错误 |
| `python -X utf8 -m compileall -q src/core src/desktop tests/python` | 退出码 0 |

只读实机检查（未写电源/注册表）：

```text
plans= 4
active= 381b4222-f694-41f0-9685-ff5bb260df2e
settings= 133
settings_error= False
visibility_entries= 164
visibility_records= 0
visibility_invalid= 0
```

原生只读检查：

```text
elevated= False
sid= S-1-5-21-713044004-1360460156-3746401070-1001
session= 1
pipe= PowerPlanManager-Elevation-7e56a3b2459844efb55990d7010c043f
shell32_ShellExecuteExW= True
```

T001/T002 基线保留检查：`baseline-hashes.json` 的 34 个文件哈希完全一致；9 个文件为 T003 有意修改（`src/main.py`、`src/core/plans.py`、`src/core/power_plans.py`、`src/core/settings.py`、`src/core/system.py`、`src/core/visibility.py`、`src/desktop/api.py`、`src/web/app.js`、`src/web/management.js`）。`src/desktop/operations.py`、`src/web/editor.js`、`src/web/index.html`、`src/web/styles.css` 仍是 T001/T002 工作区修改，哈希与 T003 基线一致，未被覆盖。

## 6. 未验证范围与风险

1. **真实 UAC/helper 未执行。** 本环境 `is_process_elevated=False`，没有自动操作或点击 UAC；`ShellExecuteExW`、取消 1223、启动错误、源码/frozen 参数均由 mock 验证。真实 runas 成功、真实取消、真实跨账户 UAC、真实组策略 1260 需 Codex 后续单独安排。
2. **真实电源/注册表写入未执行。** 所有 `/setactive`、`/duplicatescheme`、`/changename`、`/delete`、`/import`、`/set*valueindex`、`PowerWriteSettingAttributes` 均由 mock；只读查询是真实执行。
3. **本沙箱中的命名管道写限制。** 当前会话是 Low integrity，`create_server_pipe` 的当前用户 SID DACL 经 `GetSecurityInfo` 验证为 `FA`（仅当前用户，无 Everyone/AU/BU），但本沙箱 `CreateFileW(GENERIC_WRITE)` 返回 5；只读连接、服务端 PID/对端校验可真实执行。为此：
   - 生产 DACL 用独立的 `GetSecurityInfo` 测试验证；
   - 真实 Win32 管道帧用测试专用 `D:NO_ACCESS_CONTROL` 管道验证；
   - helper 服务端循环/重放/超长/未知字段用 socketpair 真实协议帧验证。
   这**不等于**已在真实普通桌面验证“普通进程 → 提升 helper”的写管道；需真实 UAC 测试确认。
4. **frozen/EXE 未打包。** frozen 分支只通过 mock `sys.frozen` 和参数检查验证，未构建 PyInstaller 产物。
5. **跨账户 UAC 未用第二账户实测。** 逻辑用 patched `process_identity`/`current_identity` 验证 SID/会话拒绝；真实“覆盖管理员账户”UAC 流程未测。
6. **组策略 1260 未在真实策略环境触发。** 使用合成 `PowerCfgError(policy_denied=True)` 验证不提权路径。
7. **GUI 未启动。** 本环境没有 pywebview/WebView2 运行时；T001/T003 前端测试使用 `tests/web/fake-dom.mjs` 模拟桥接，未验证真实 WebView2 窗口、DPI/缩放和键盘焦点（T001 DPI 仍为原未完成项）。
8. **真实 helper 崩溃/超时未制造。** 超时/崩溃/未知结果用 fake client 和协议响应验证；未在真实提升进程中强杀写入中的 helper。
9. **未使用 `PowerSettingAccessCheckEx` 作为万能权限预测。** 官方文档明确它不是通用权限预测；本实现使用结构化原语失败 + 状态未变证明，再按需请求授权。
10. **Windows 版本/架构/语言范围未扩展。** 只按现有 Windows 11 x64、中文/英文 powercfg 输出验证；其他语言仍保持只读。
11. **可见性备份记录。** 授权取消或写入失败时，已落盘的 `Prepared` 记录不会被删除（与 T002 行为一致）；若实际状态未变，恢复会因“当前属性与修改后状态不同”而拒绝覆盖。该记录用于审计/人工核对，不是自动成功标记。

## 7. 最终文件 SHA-256

| 文件 | SHA-256 |
| --- | --- |
| `src/main.py` | `81ca540c59926fabd9f3a41cc998a3505d14298d44347c27d56fd4e512345f30` |
| `src/core/power_plans.py` | `d343cbd6c64e61a8bba4d2fc440a4ab684dd70e6647161a16de6391864aaf0b7` |
| `src/core/plans.py` | `87b8dc0ea3b69096424405f5efb2de47a44a6c488f4e6b39b88ef217226ab588` |
| `src/core/settings.py` | `1198481f6511d6be26a3a741fd94fb0389961a2221ff156e7d741f4b92eb592f` |
| `src/core/system.py` | `46afb77bf946d9555d5c1039a674399351df07f7dd132c0891e781c6954b14a6` |
| `src/core/visibility.py` | `4ba2d5433e06dc092a994517adcc002205f31732abac6568f2134f785d97f065` |
| `src/core/elevation.py` | `9683e9b6ccb5bd63e973f199dc483c4753c65c4132363b8d2e59d88c137001c2` |
| `src/core/elevation_server.py` | `b9fbc09b141d09d9b5e465e15468b40ab32315176e2cb300bd55812cb5d17107` |
| `src/core/privileged.py` | `08c48c5a01bfdb4536b75dbc750a421decf5bd61079e432e9fe6e4211b4a4d90` |
| `src/desktop/api.py` | `949511eaa2dd490a728f481a359e5c13f192b4a25fe24c132bef029a8bd50ef8` |
| `src/desktop/helper.py` | `3700c566f51dff9f8b4a94ed8d1f98dd6f1fb38971c7cc55481cbdb48216e31d` |
| `src/web/app.js` | `682ed601c42c7e7549694b334b8f9eb947d97c54b8bc6d9b346aa51ebafbc826` |
| `src/web/management.js` | `cca07e4a1b991b1558bf68fb6f1596a8dd1a6d3042e6b29695f92a74da43f4b5` |
| `README.md` | `9bb084b51400353370b768fd63aef59b3f1bcdf3ffeb40a7f01cc5d9baf1515e` |
| `tests/python/elevation_support.py` | `ea51f702a2d1f223b0e5691bc9bbcef55eeac3f3ade249f6cbfee22f4d271a96` |
| `tests/python/test_elevation_protocol.py` | `ab6d735c3535fac1422a7e57c6c53df2a7a46a19eaa2ddcaa5d14dc174af47b3` |
| `tests/python/test_elevation_server.py` | `40e9b2047abb36a02f123638dc624d339cc11f0580b39f605dc51af892d3289d` |
| `tests/python/test_privileged.py` | `51edd96b73f99516e20db71fa1e0d0926856d425331146c527abc38e18f36183` |
| `tests/python/test_elevation_routes.py` | `3d3e20f892178bb2c6ac9e094fbe72600f1493107109d34908d0addbefbc4a1f` |
| `tests/web/t003-elevation-ui.test.mjs` | `116d2c91890795ff1e3dc2908148d38e6ee427225765fc0fb28f6b5a6653b426` |

## 8. 停止说明

实现与自测已完成，未提交、未推送、未创建其他执行者。完成本报告后停止修改，状态待 Codex 验收。真实 UAC/写入、frozen 打包和本沙箱无法执行的管道写验证仍需后续单独安排，不能以本报告替代。
