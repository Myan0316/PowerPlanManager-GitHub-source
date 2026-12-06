# v0.4.0 正式版转正实机验收需求

**目标**：完成 `v0.4.0`（Python + WebView2）剩余 3 项实机验证，确认无阻塞问题后，将 GitHub Release `v0.4.0` 从 **Pre-release** 转为 **Latest 正式版**，替代旧版 PowerShell `v0.3.2`。

**前置条件**：使用已发布的 `PowerPlanManager-v0.4.0-win-x64.zip`（先核对 `.zip.sha256`）。不修改系统 UAC 策略、执行策略或 .NET 信任配置。

---

## 需求 1：隐藏属性真实写入与恢复（本机可执行）

**背景**：当前仅完成前端交互与单元测试，尚未在候选包上完成真实系统隐藏属性的写入与回滚验证。

**执行步骤**：
1. 完整解压便携包到普通本地目录，以普通权限启动 `PowerPlanManager.exe`。
2. 记录当前计划列表与任一选定隐藏项的原始属性（可通过 `powercfg /qh` 或界面信息确认）。
3. 进入 **高级设置 → 管理 Windows 隐藏项**，搜索并选择 1 个无害的隐藏设置项，点击 **显示所选项**。
4. 核对 `%LOCALAPPDATA%\PowerPlanManager\VisibilityBackups` 生成了对应的备份文件，且系统读回该项 `Attributes` 的隐藏位（bit0）已清除。
5. 对同一项点击 **恢复原隐藏状态**，核对读回值恢复为原始值。

**验收标准**：
- 解除隐藏与恢复操作均成功且读回一致，不影响其他电源参数。
- `VisibilityBackups` 备份记录完整，重复操作或异常情况下不发生静默覆盖。

---

## 需求 2：干净无 Python 环境与浏览器下载 MOTW 验证

**背景**：当前仅在本机（已安装 Python）隔离 `PATH` 环境下验证过便携包，尚未在真正无 Python 的纯净系统上验证浏览器下载后的首次启动流程。

**执行步骤**：
1. 准备一台未安装 Python 的 Windows 10/11 x64 环境（推荐使用 **Windows 沙盒 / Windows Sandbox**，或 Hyper-V / VMware / 另一台干净电脑）。
2. 在该环境中使用浏览器（如 Edge）从 GitHub Releases 下载 `PowerPlanManager-v0.4.0-win-x64.zip`（确保保留真实的浏览器 MOTW 下载标记）。
3. 核对 SHA256 后完整解压到普通目录（若出现 SmartScreen 或阻止提示，按引导在 ZIP 属性中确认或“解除锁定”后解压）。
4. 双击启动 `PowerPlanManager.exe`，确认主窗口正常显示电源计划并可浏览设置；同时在终端执行诊断冒烟：
   ```powershell
   .\PowerPlanManager.exe --diagnose diagnose.json
   .\PowerPlanManager.exe --smoke-test smoke.json
   ```

**验收标准**：
- 不依赖任何系统 Python 环境即可正常启动并加载 WebView2 界面。
- `diagnose.json` 与 `smoke.json` 中 `passed` 均为 `true`，窗口标题与版本均为 `0.4.0`。

---

## 需求 3：交互式 UAC 弹窗“同意 / 取消”验证

**背景**：开发机默认自动批准管理员提权，无法触发真实的 Windows UAC 弹窗交互，需要验证真实弹窗下的“取消保留草稿”与“同意写入”两条路径。

**执行步骤**：
1. 在开启默认 UAC 提示的 Windows 环境（另一台电脑或虚拟机）中，使用管理员组账户的普通权限桌面启动 `PowerPlanManager.exe`（禁止右键“以管理员身份运行”）。
2. 新建一个临时测试计划副本（避免影响原计划），修改某一项 AC/DC 参数并点击 **保存当前项**。
3. **取消路径**：在弹出的 Windows UAC 对话框中点击 **否（取消）**。
   - 验证界面明确提示授权已取消、未发生写入、原有草稿完整保留。
4. **同意路径**：再次点击 **保存当前项**，在 Windows UAC 对话框中点击 **是（同意）**。
   - 验证自动备份完成、参数写入成功、读回值与新值一致，且仅清除了当前已保存项的草稿。
5. 验证完成后删除该临时测试计划副本。

**验收标准**：
- UAC 取消时：系统设置无任何改变，草稿保留，可继续编辑或重试。
- UAC 同意时：按需提权写入与读回校验一次通过，无残余后台进程或异常状态。

---

## 转正收尾（以上 3 项全部通过后执行）

1. 更新 [v0.4.0 发布说明](RELEASE_NOTES_v0.4.0.md) 中的验证矩阵，将上述 3 项状态更新为已验证并移除“发布阻塞项”标注。
2. 更新 [README.md](../README.md) 与 [使用指南](USER_GUIDE.md)，将 `v0.4.0` 标注为当前正式版（Latest）。
3. 提交变更并推送到 GitHub `main` 分支，随后在 GitHub Releases 将 `v0.4.0` 取消 Pre-release 勾选，正式设为 **Latest**。
