# 电源计划管理器

Windows 中文桌面工具，用于管理电源计划、编辑接通电源 / 使用电池（AC/DC）设置，以及备份和恢复配置。

- 计划切换、复制、重命名、删除及 `.pow` 导入导出。
- 分类搜索、高级与隐藏参数管理、修改前备份。
- 浅色 / 深色主题和外观偏好。

## 下载与状态

[下载正式版 v0.3.2](https://github.com/Myan0316/PowerPlanManager-GitHub-source/releases/latest) · [使用指南](docs/USER_GUIDE.md) · [发布说明](docs/RELEASE_NOTES_v0.3.2.md)

正式版使用 PowerShell/WinForms；开发中的新版采用 Python + WebView2，尚未发布。**新版打包 EXE 仍有启动问题，交付验收未完成**；实际系统 DPI、交互式 UAC 取消及干净机器兼容性仍待验证。

## 运行新版源码

环境：Windows x64、Python 3.11、.NET Framework 4.8、WebView2 Runtime。在项目根目录执行：

```powershell
python -m venv .local/venv
.local/venv/Scripts/python.exe -m pip install -r requirements.txt
.local/venv/Scripts/python.exe src/main.py
```

直接打开 `src/web/index.html` 可体验模拟数据界面。桌面版会操作本机电源计划，写入时按需请求 Windows 授权；备份与偏好存放在 `%LOCALAPPDATA%\PowerPlanManager`。

## 测试与构建

前端测试及构建还需安装 Node.js。

```powershell
# Python 与前端回归
.local/venv/Scripts/python.exe -m unittest discover -s tests/python -p "test_*.py"
node tests/web/t001-ui-flow.test.mjs
node tests/web/t003-elevation-ui.test.mjs

# 构建 Python 便携预览包
.local/venv/Scripts/python.exe -m pip install -r requirements-build.txt
.local/venv/Scripts/python.exe -X utf8 scripts/build-python.py
```

产物位于 `dist/python-preview/`，运行时须完整解压并保留 `_internal` 文件夹。构建成功不代表启动问题已修复。

旧版入口为 `src/PowerPlanManager.ps1`，测试与构建分别使用 `scripts/test.ps1`、`scripts/build.ps1`。详细步骤见 [开发与测试](docs/DEVELOPMENT.md)。

## 项目结构

```text
src/          源码（core、desktop、web 及旧版入口）
tests/        自动回归与 Windows 实机检查
scripts/      构建、测试和发布脚本
docs/         使用、开发与历史文档
tasks/        需求、交接和验收摘要
dist/         发布产物，不提交
artifacts/    构建和测试中间文件，不提交
.local/       本地环境与归档，不提交
```

[新版需求](docs/REQUIREMENTS_VNEXT.md) · [开发日志](docs/DEVELOPMENT_LOG.md) · [问题记录](docs/BUG_FIX_LOG.md) · [发布流程](docs/GITHUB_PUBLISHING.md)

## 许可

允许免费使用、修改和分享，**禁止收费销售**；对外分发修改版时须公开完整对应源码。详见自定义 [LICENSE](LICENSE)。
