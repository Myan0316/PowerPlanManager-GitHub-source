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
