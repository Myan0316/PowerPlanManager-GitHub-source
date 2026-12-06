# 电源计划管理器

Windows 中文桌面工具，用于管理电源计划、编辑接通电源 / 使用电池（AC/DC）设置，以及备份和恢复配置。

- 计划切换、复制、重命名、删除及 `.pow` 导入导出。
- 分类搜索、高级与隐藏参数管理、修改前备份。
- 浅色 / 深色主题和外观偏好。

## 下载与状态

[下载已发布的 PowerShell v0.3.2](https://github.com/Myan0316/PowerPlanManager-GitHub-source/releases/latest) · [使用指南](docs/USER_GUIDE.md) · [发布说明](docs/RELEASE_NOTES_v0.3.2.md)

GitHub 当前正式版仍是 PowerShell/WinForms v0.3.2。Python + WebView2 v0.4.0 已发布 Pre-release 预览版；功能包括按需提权、参数编辑、备份恢复及启动诊断。参见 [预览版说明与验证矩阵](docs/RELEASE_NOTES_v0.4.0.md)。普通完整性环境的原生启动、125%/150% 系统缩放及真实计划操作流程已通过；交互式 UAC 同意/取消、隐藏属性写入恢复及干净机器兼容性仍待正式版前验证。

## 运行新版源码

环境：Windows x64、Python 3.11、.NET Framework 4.8、WebView2 Runtime。在项目根目录执行：

```powershell
$devRoot = Join-Path $env:LOCALAPPDATA 'PowerPlanManager-dev'
py -3.11 -m venv "$devRoot/venv"
$python = Join-Path $devRoot 'venv/Scripts/python.exe'
& $python -m pip install --upgrade pip
& $python -m pip install -r requirements.txt
# Python 入口不依赖 PowerShell 脚本执行策略。
& $python -X utf8 scripts/dev_environment.py --allow-low-source
if ($LASTEXITCODE -ne 0) { throw '环境预检未通过' }
& $python src/main.py
```

新建环境先升级 pip，避免 Python 3.11 自带旧 pip 在中文用户目录安装依赖时的编码错误。

直接打开 `src/web/index.html` 可体验模拟数据界面。桌面版会操作本机电源计划，写入时按需请求 Windows 授权；备份与偏好存放在 `%LOCALAPPDATA%\PowerPlanManager`。

## 测试与构建

前端测试及构建还需安装 Node.js。以下命令沿用上面的 `$python` 和 `$devRoot`，请在普通 Windows 终端运行。

```powershell
# Python 与前端回归
& $python -X utf8 -m unittest discover -s tests/python -p "test_*.py"
node tests/web/t001-ui-flow.test.mjs
node tests/web/t003-elevation-ui.test.mjs

# 构建 Python 便携包
& $python -m pip install -r requirements-build.txt
& $python -X utf8 scripts/build-python.py
```

ZIP 与 `.zip.sha256` 默认位于 `%LOCALAPPDATA%/PowerPlanManager-dev/build/dist/`，中间文件保留在 `build/work/run-*/`。可用 `--dist <目录>`、`--work <目录>` 指定仓库外的专用目录；路径不得位于源码、Python、系统目录或经过联接/符号链接。构建会先执行全量 Python 与两组 JS 测试，每次使用新的中间目录，成功后更新 ZIP。版本唯一来源为 `src/core/version.py`；EXE、窗口标题、诊断和 ZIP 使用同一版本。包内 `BUILD-INFO.json` 记录公开源码输入的哈希。

完整解压并保留 `_internal` 文件夹。同机便携包检查（包括诊断和原生窗口冒烟，不写电源设置）：

```powershell
& $python -X utf8 tests/windows/package_check.py `
  --zip "$devRoot/build/dist/PowerPlanManager-v0.4.0-win-x64.zip" `
  --output-dir tasks/T005-environment/evidence/package
```

预检默认拒绝 Low 源码目录。PowerShell 7 也可运行 `pwsh -NoProfile -File scripts/dev-check.ps1 -AllowLowSource`（退出码相同）；若本机策略拒绝脚本，使用上面的 Python 入口，不需修改策略。Python 的 `--allow-low-source` / PowerShell 的 `-AllowLowSource` 仅允许读取这类源码，仍拒绝 Low/未知完整性的进程、解释器和构建目录；构建脚本也执行这些检查。不修改 Windows 完整性标签或安全策略。目录标签与进程完整性是不同属性，单凭源码目录为 Low，不能断言 `_ctypes` 或 EXE 一定加载失败。

GitHub Actions 配置在 Windows runner 中安装固定依赖、执行同一构建测试门并上传 ZIP 和校验和。工作流在 push/PR 或手动触发时运行；本地新增文件不代表远端 CI 已通过。CI 构建不等于干净机器和交互式 UAC 验收。

发布资产准备（默认不联网、不上传）：

```powershell
# PowerShell 7；使用本机既有策略，不要求修改执行策略
pwsh -NoProfile -File scripts/export-source.ps1
pwsh -NoProfile -File scripts/publish-release.ps1
# publish-github.ps1 是同一入口；-WhatIf 也只校验并列出资产
```

预演校验 ZIP/内部文件清单/当前源码/源码 ZIP 是否一致；源码有改动就必须重建。全部实机验收通过、提交并推送相应 tag 后，显式 `-Publish` 才会通过已配置的 GitHub CLI 上传**草稿**；脚本不自动公开发布。

主分支已移除旧版 PowerShell/WinForms 程序、启动器及配套测试和构建入口；旧实现保留在 Git 历史中。`scripts/` 下现用 PowerShell 环境检查、源码导出和发布工具继续保留。历史发行说明描述对应旧版本，不作为当前构建步骤。

## 项目结构

```text
src/          源码（core、desktop、web）
tests/        自动回归与 Windows 实机检查
scripts/      构建、测试和发布脚本
docs/         公开使用指南与发布说明
tasks/        本地内部任务记录，不提交
dist/         发布产物，不提交
artifacts/    构建和测试中间文件，不提交
.local/       本地环境与归档，不提交
```

内部需求、代理交接、认证排障和详细测试证据仅保留本地，不随源码上传或打包。Markdown 默认忽略，公开文档使用明确白名单；忽略规则不清除既有 Git 历史。

## 许可

允许免费使用、修改和分享，**禁止收费销售**；对外分发修改版时须公开完整对应源码。详见自定义 [LICENSE](LICENSE)。
