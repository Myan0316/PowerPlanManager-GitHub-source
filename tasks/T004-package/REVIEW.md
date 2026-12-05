# T004 验收记录

日期：2026-12-04。Codex 直接实施，不使用 dsh。结论：本机便携预览版构建、原生启动、授权与临时计划回归通过；未签名、未提交、未推送或发布。

## 产物与构建

- ZIP：`dist/python-preview/PowerPlanManager-Preview.zip`，13,223,150 字节（约 12.61 MiB）。
- SHA256：`8a4aac91823d2195026ccf206ba319c2949a2ee87de925140003249396e56566`；同目录 `.zip.sha256`。
- 完整解压后运行 `PowerPlanManager-Preview.exe`，保留 `_internal`。
- Windows 10 19045 x64、Python 3.11.0、pywebview 6.2.1、PyInstaller 6.22.0、WebView2 158.0.4370.45。

普通完整性目录中的独立 Python 3.11 x64 虚拟环境：

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-build.txt
.venv/Scripts/python.exe -X utf8 scripts/build-python.py
```

本次启动修复构建先执行 123 项 Python 测试及 6+3 组 JS 测试。固定构建依赖，记录环境，附项目与依赖许可证、中文说明、109 个文件的 SHA256。没有旧 PS1/C# 业务。构建可重新执行，但不承诺 ZIP 字节级可重现。最终使用独立虚拟环境，避免全局 Python 中的无关库进入产物。

## 最终产物验收

`evidence/package-checks.json`：ZIP CRC/哈希、解压路径包含检查、文件清单完整性及 109 个文件哈希全部通过。标准 Python 将 ZIP 解压到普通目录，路径含中文和空格；测试 EXE 的 PATH 只保留 System32，删除 PYTHONHOME/PYTHONPATH。

- `evidence/isolated-diagnose.json`：frozen Python、5 项网页资源、WebView2、4 个计划与 1 个活动计划通过。
- `evidence/isolated-smoke-test.json`：真实 WebView2 渲染及 Python 桥接读取计划通过，不只检查进程存在。
- windowed `--elevation-helper --unknown-option` 返回 2，没有阻塞异常对话框。
- `evidence/frozen-helper.json`：最终 EXE 的真实 runas/管道成功，非法命令拒绝，计划不变。
- `evidence/frozen-export.json`：最终 EXE 的管理员 helper 只读导出并解码 12,288 字节备份，计划不变。

复验：`python tests/windows/package_check.py --zip dist/python-preview/PowerPlanManager-Preview.zip --output-dir tasks/T004-package/evidence`。这属于同机隔离 PATH 验收，不是干净无 Python 虚拟机。

## 真实功能回归与恢复

`evidence/live/live-plan-flow.json`：从活动计划复制到新 GUID；备份后改名；在未激活副本中将屏幕超时 AC/DC 分别改为 601/301 秒并读回；导出再导入到另一个新 GUID；核对两侧值后备份删除两个测试计划。最终没有残留新 GUID，原有四个计划、名称、全部设置原始查询及活动状态与基线一致。没有激活测试计划，也没有修改 Windows 隐藏显示属性。

首次实测发现 /export 需要 0x522 权限，保护逻辑正确停止改名和删除，但留下已复制的临时计划。修复受限备份授权后，该计划先备份再清理；记录为 `evidence/live/live-before-export-fix.json`。最终整套流程重新通过。备份 `.pow` 文件保留在同目录以便审计。

显式真实回归命令：`python tests/windows/live_plan_flow.py --allow-system-writes --output-dir <证据目录>`；只跟踪自己创建、未激活且名称未变化的计划，遇外部活动状态变化停止清理并报告，不删除来源不明的计划。

## 界面、异常与限制

T001 的真实 Chromium 5 视口、6 项交互检查，真实 WebView2 三种窗口尺寸及 zoom1.25/1.5 的布局和草稿交互通过；已目视检查关键截图。原生页面使用模拟计划，真实电源流程单独按上一节验收。121 项 Python 测试覆盖备份失败、冲突、部分失败恢复、超时、取消、策略拒绝、身份/协议边界、压缩备份输入边界；缺失 WebView2 安装引导通过 mock 验证。

未验证：实际交互式 UAC 取消（本机管理员请求自动提升，未改策略）、另一账户实机授权、真实 Windows 系统 125%/150% DPI 矩阵、另一台无 Python 干净机器、卸载 WebView2 后启动及全局隐藏属性实机写入/恢复。这些不能由 zoom、同机隔离 PATH 或模拟测试替代，不宣称完整兼容性验收完成。

## 早期原生失败的诊断结论

仓库目录继承 Low Mandatory 完整性，原 `.local/venv` 的 Python 以 Low 令牌运行，.NET 程序集加载失败并导致管道访问限制。标准 Python 在普通目录创建环境并解压包后成功，保留原目录和系统策略不变。用户授权核验的 DLL 已与 RECORD 哈希核对，均无 Zone.Identifier，解除下载标记不是解决因素。没有启用被自动审批拒绝的 loadFromRemoteSources 配置，也没有保留现代 CLR 兼容尝试。

早期 `evidence/smoke-test.json`、`diagnose.json` 为历史诊断；最终以 `isolated-*.json`、`package-checks.json` 和 `frozen-*.json` 为准。无需用户扩大 .NET 信任范围。


## 用户启动反馈后的修复

用户从仓库 dist 目录启动，复现 Python.Runtime.Loader.Initialize 失败。已重新确认该 EXE/DLL 继承 Low 完整性标签。改进错误提示，CLR 加载错误指向仓库外完整解压与文件检查，不再一律建议安装 WebView2。额外修复原生管道测试的连接竞争：保持客户端存活至服务器实际完成身份核验，防止 232 错误或假通过。

当前 ZIP 哈希与大小已更新到本文顶部。新构建 123 项 Python、9 组 JS 测试通过，日志在 `evidence/startup-fix/build.log`。固定解压目录、109 文件校验、隔离 PATH 原生启动和 helper 非法参数测试均通过，见 `evidence/startup-fix/package-checks.json`。旧 evidence 下的 JSON 对应前一构建，保留作为历史。

已在 `%LOCALAPPDATA%/Programs/PowerPlanManager-Preview/8a4aac91823d/PowerPlanManager-Preview` 放置完整核验副本，并创建桌面“电源计划管理器（Python预览）”快捷方式。正常显示应用窗口，标题“电源计划管理器 · Python 预览版”；路径和进程证据见 `evidence/startup-fix/desktop-launch.json`。没有调整原仓库安全标签或 .NET 信任设置。

## 下载 ZIP 解压后仍失败的根因修复（2026-12-05）

复现用户反馈：从仓库 `dist` 启动旧包时，`--smoke-test` 报 `Python.Runtime.Loader.Initialize`；仅复制/解压 ZIP 到某些目录仍复现。对照发现上文“解除下载标记不是解决因素”只适用于本机构建产物（DLL 本身无 Zone.Identifier），不能覆盖用户从浏览器下载 ZIP 的路径。

根因有两条，必须在同一份包里同时处理：

1. **Mark-of-the-Web（主因）**：浏览器给下载的 ZIP 写入 `Zone.Identifier`，解压后每个 DLL 都带该标记；.NET Framework 4 默认拒绝从“远程/Internet 来源”加载程序集，pythonnet 因而只报 `Failed to resolve Python.Runtime.Loader.Initialize`。这正是“已经解压仍失败”的原因。
2. **Low 完整性（次因）**：Windows 进程完整性取用户令牌与 EXE 文件标签的较小值；从仓库或受限目录启动时，进程为 Low，混合模式 `Python.Runtime.dll` 无法初始化。此前只改错误提示，未修复主因。

修复：

- `src/desktop/startup.py` 新增 `unblock_package()`，在 `src/main.py` 导入 pywebview/.NET 之前，仅对本程序目录（`sys.executable` 所在目录及 `sys._MEIPASS`）递归删除 `Zone.Identifier`；源码运行时不动仓库文件。
- 新增 `--unblock-self-test <report.json>`，只验证清理路径，不加载 .NET；新增 `process_integrity_level()`，`--diagnose` 输出 `integrity`，启动错误同时区分下载标记与 Low 完整性，并给出“解压到桌面/文档、保留 `_internal`、右键 ZIP 解除锁定”的可执行步骤。
- `tests/windows/package_check.py` 在解压后给 `Python.Runtime.dll` 和 `Microsoft.Web.WebView2.Core.dll` 注入模拟下载标记，先验证冻结 EXE 能全部清除，再运行 `--diagnose`；Low 会话只把原生 `--smoke-test` 记为 NOT RUN，不再误判为包失败。
- 构建脚本移除此前未获批准且无法在 Medium 验证的 `loadFromRemoteSources` 配置，只用运行时清理这一条可验证路径。

当前包是**待验收预览包**，不是稳定版；下列通过项不等于完整验收。本机构建与验证（Windows 10 19045 x64、Python 3.11.0、pywebview 6.2.1、PyInstaller 6.22.0、WebView2 158.0.4370.61；当前会话为 Low 完整性）：

- 128 项 Python 测试：124 通过，4 项 `PeerVerificationTests` 因 Low 会话无法创建 Medium 标签命名管道（Win32 1314）而明确跳过；2 个前端文件共 9 组通过（`t001` 6 组、`t003` 3 组），与历史 9 组一致。
- ZIP：13,076,862 字节，SHA-256 `e7fb738f0d7a38c0620a401c52ea486217c2ab84827f77ac4dba9d295f24eaa7`；105 个文件哈希与 ZIP CRC、路径、无旧 PS1/C# 检查全部通过。
- 注入模拟下载标记后，冻结 EXE 的 `--unblock-self-test` 清除 2 个标记；`--diagnose` 在隔离 PATH、无 Python 环境下通过；`--elevation-helper --unknown-option` 返回 2。
- 只读实机：4 个计划、当前启用“平衡”、每个计划 144 项设置读取成功，读取前后计划列表与活动 GUID 不变；非管理员 `/export` 以 0x522 拒绝，未静默成功。
- 真实 UI：用打包后的 web 资源在 Orchestrator 的 Chromium/WebView 面板（1035×858）打开；18 项高级设置、AC/DC 草稿 11/22、隐藏项页、取消授权提示“已取消 Windows 授权，草稿已保留”、无页面错误均通过，截图在会话临时目录。

仍未验证（不记作通过）：Medium 正常桌面上的原生 WebView2 窗口启动、交互式 UAC 取消/成功、Windows 125%/150%/200% DPI 与多屏、另一台无 Python/无 WebView2 干净电脑，以及真实临时计划的保存/导入/导出/备份/恢复（需要管理员授权）。最小手工步骤见本次交付报告。
