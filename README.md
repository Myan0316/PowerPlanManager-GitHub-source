# 电源计划管理器

面向 Windows 的中文桌面电源计划管理工具，支持直观管理电源方案、编辑接通电源 / 使用电池（AC/DC）高级参数，以及安全备份与恢复配置。

首次启动进入普通模式。点击场景卡片只选中场景，不读取或切换电源计划。点“预览所选方案”核对后，再确认应用。需要修改具体参数时，在顶部切换到专业模式。两个模式共用本机计划、同一条自动切换规则和本次运行中的草稿。

## 主要功能

- **普通模式**可预览清凉静音、满血高性能、夜间挂机和离电长续航。确认时核对本机支持情况和已有副本，应用后可恢复上一个计划。
- **专业模式**区分当前启用和正在查看的计划，支持调整参数、实时监控、计划管理和恢复。桌面应用启动后约每 2 秒采样一次，最小化或收入托盘后也会继续。窗口可自由调整大小和最大化，分屏由 Windows 贴靠功能处理。
- **从预设创建**：选择四种场景之一，在创建独立副本前调整 AC/DC 参数，可选择是否立即启用。
- **计划对比与睡眠问题诊断**只列出两份计划中不同的供电侧，支持查看睡眠请求、上次唤醒、定时器和睡眠状态。
- **硬件状态**：在前台查看当前设备可提供的 CPU、GPU、供电和电池数据。
- **自动切换与托盘**支持仅检查匹配、按进程名切换、全部退出后冷却恢复、手动接管和跳过本轮。默认关闭，开启后可在两种模式或托盘暂停。
- **电源计划管理**：查看并切换启用计划，支持复制、重命名、删除，以及 `.pow` 文件导出、导入与从备份恢复为新计划。
- **高级参数编辑**：按分类与关键字搜索电源设置，独立保留 AC/DC 多项修改草稿；保存前预览变更、自动备份并读回核对。
- **隐藏项与按需提权**：支持查看、解除与恢复 Windows 隐藏电源设置属性；主程序以普通权限运行，仅在实际写入需要授权时按需请求同账户 Windows UAC。
- **主题与外观偏好**：支持跟随系统、浅色、深色模式及多组强调色。

## 下载与版本状态

本分支开发 **v0.5.1-rc1**，见[本地试用说明](docs/RELEASE_NOTES_v0.5.1-rc1.md)。具体构建版本见 [version.py](src/core/common/version.py)。下方保留历史下载入口，已公开的预发布版和正式版请以 [GitHub Releases](https://github.com/Myan0316/PowerPlanManager-GitHub-source/releases) 的标记为准。请从同一版本下载便携包和校验文件。

**[下载最新稳定版](https://github.com/Myan0316/PowerPlanManager-GitHub-source/releases/latest)** · **[试用版使用指南](docs/USER_GUIDE.md)** · [v0.4.0 预览版](https://github.com/Myan0316/PowerPlanManager-GitHub-source/releases/tag/v0.4.0) · [v0.3.2 说明](docs/RELEASE_NOTES_v0.3.2.md)

- **v0.4.0** 引入 Python + WebView2 桌面实现，详见 [v0.4.0 验证矩阵](docs/RELEASE_NOTES_v0.4.0.md)。
- **v0.3.2** 使用旧版 PowerShell / WinForms 实现，对应源码保留在 Git 历史记录中。

## Python 便携版使用说明

1. **运行环境**：Windows 10 / 11 x64、.NET Framework 4.8、Microsoft Edge WebView2 Evergreen Runtime（无需安装 Python）。
2. **完整解压运行**：将 `PowerPlanManager-v<版本>-win-x64.zip` **完整解压**到桌面或文档等普通本地目录，保留同级 `_internal` 文件夹，以普通权限运行 `PowerPlanManager.exe`（请勿仅复制单文件或在压缩包内直接双击）。
3. **下载校验与解除锁定**：程序当前未做代码签名。下载后建议先核对 `.zip.sha256`；若浏览器下载触发拦截提示，确认信任后可在 ZIP 文件“属性”中勾选“解除锁定”再解压。
4. **本地数据目录**：自动备份（`Backups`）、隐藏属性备份（`VisibilityBackups`）、外观偏好（`appearance.json`）及启动诊断日志均保存在 `%LOCALAPPDATA%\PowerPlanManager`。
5. **注意事项**：按需提权仅支持当前同一 Windows 账户授权；隐藏项显示属性对本机所有电源计划生效，且系统保存读回成功不代表底层硬件或厂商策略一定支持该设置。详细操作说明请参阅 [使用指南](docs/USER_GUIDE.md)。

## 从源码运行与构建

源码开发与构建需安装 Windows x64 版 Python 3.11、Node.js（用于前端测试与构建门禁）、.NET Framework 4.8 与 WebView2 Runtime。虚拟环境与构建产物默认置于仓库外的 `%LOCALAPPDATA%\PowerPlanManager-dev`。

### 启动开发环境

在普通 Windows 终端进入项目根目录执行：

```powershell
$devRoot = Join-Path $env:LOCALAPPDATA 'PowerPlanManager-dev'
py -3.11 -m venv "$devRoot/venv"
$python = Join-Path $devRoot 'venv/Scripts/python.exe'
& $python -m pip install --upgrade pip
& $python -m pip install -r requirements.txt
& $python -X utf8 scripts/dev_environment.py --allow-low-source
if ($LASTEXITCODE -ne 0) { throw '环境预检未通过' }
& $python src/main.py
```

直接用浏览器打开 `src/web/index.html` 不能读取 Windows 计划。查看模拟场景和截图可运行下方 Chrome 回归。模拟接口只由测试注入。

### 试验中的只读查询（仅源码）

在普通权限的 Windows 桌面应用中，打开 **设置 → 权限 → 允许本机工具只读查询** 并确认。可先点击「预览可共享数据」查看这些查询的实际返回。默认关闭；关闭后，同一 MCP 会话的后续查询也会被拒绝。命令不会启动窗口、切换计划、安装驱动或开启后台采样。在项目目录运行：

```powershell
& $python src/query_cli.py get_capabilities
& $python src/query_cli.py get_power_state
& $python src/query_cli.py get_sensor_snapshot
& $python src/query_cli.py list_power_settings
& $python src/query_cli.py review_plan
```

如需接入支持 stdio 的 MCP 客户端，在独立开发虚拟环境安装 `requirements-agent.txt`，将客户端的启动命令设为该环境的 Python 可执行文件，参数为 `src/query_mcp.py` 的绝对路径。没有网络端口，不自动改客户端配置。专业模式的「管理 → 解释参数」不需要外部接入；开启只读后，CLI 的 `explain_setting <分组GUID> <参数GUID>` 和 MCP 同名查询也可返回同一份通用说明。这些说明不是本机参数范围或实测效果。客户端可能把返回数据交给它使用的模型。参数查询默认用活动计划，也可在 CLI 的 `list_power_settings` 后加一个已核对的计划 GUID，或在 MCP 调用中传 `plan_id`；仅覆盖已知参数，不共享系统返回的原始文本、隐藏设置或未知设备条目。当前不共享自定义计划名、运行中的规则或历史；单次采样缺少历史时显示不可用，不代填 CPU 利用率、热区或 CPU 封装温度。源码适配器不随便携 EXE 安装，真实 Windows 读数和具体客户端仍需验收。

### 测试与打包

```powershell
# 运行 Python 与前端自动化回归测试
& $python -X utf8 -m unittest discover -s tests/python -p "test_*.py"
node tests/web/t001-ui-flow.test.mjs
node tests/web/t003-elevation-ui.test.mjs
node tests/web/monitor-lifecycle.test.mjs

# Chrome 布局回归，需安装 Chrome
npm install --prefix "$devRoot/layout" --no-save --ignore-scripts playwright@1.66.0
$env:NODE_PATH = Join-Path $devRoot 'layout/node_modules'
node tests/web/browser-layout.cjs
$env:PPM_BROWSER_OUTPUT = Join-Path $devRoot 'evidence/workspace'
node tests/web/workspace-flow.cjs

# WebView2 与真实业务逻辑联调，Windows 电源与进程操作使用内存模拟
& $python -X utf8 tests/web/native_scenario.py --output-dir "$devRoot/evidence/scenario"

# 构建便携包（自动执行测试门禁，产物默认输出至 $devRoot/build/dist/）
& $python -m pip install -r requirements-build.txt
& $python -X utf8 scripts/build-python.py

# 导出公开源码包并执行离线发布资产一致性校验（需 PowerShell 7）
pwsh -NoProfile -File scripts/export-source.ps1
pwsh -NoProfile -File scripts/publish-release.ps1
```

版本唯一来源为 `src/core/common/version.py`。GitHub Actions 在推送或 PR 时运行测试并构建便携包。浏览器模拟只验证界面。最终程序包的真实桌面、电源副本、干净机和长稳验证见 [Windows 验收说明](docs/WINDOWS_ACCEPTANCE.md)。

内部开发资料独立维护；此处仅公开使用和构建验收必要信息。

## 项目结构

```text
src/          应用源码（core 业务逻辑、desktop 桌面端与桥接、web 前端界面）
tests/        Python 单元测试、前端交互回归与 Windows 实机检查脚本
scripts/      环境检查、便携包构建、源码导出与发布校验脚本
docs/         使用指南、发布说明与公开 Windows 验收入口
```

## 许可

允许免费使用、修改和分享，**禁止收费销售**；对外分发修改版时须同时公开完整对应源码。完整条款详见自定义 [LICENSE](LICENSE)。
