# 电源计划管理器 v0.5.0

- 普通模式提供清凉静音、满血高性能、夜间挂机和离电长续航四种场景。应用前可预览变更，应用后可恢复上一个计划。
- 专业模式提供 AC/DC 参数编辑、硬件监控、方案比较、待机体检和备份恢复。两种模式共用草稿和自动切换规则。
- 托盘支持切换电源计划、暂停自动切换、打开预设或体检，以及彻底退出。可在设置中选择关闭窗口后退出或收进托盘。
- 修复部分电脑因计划名称末尾带有额外空字符而无法加载计划列表的问题。无法完整读取时显示错误和刷新入口。
- 窗口默认 940 × 620，可拖动边框调整大小，支持最大化和还原。分屏使用 Windows 的窗口贴靠。

## 下载与运行

下载同一版本的 `PowerPlanManager-v0.5.0-win-x64.zip` 和 `.zip.sha256`。校验后完整解压，再以普通权限运行 `PowerPlanManager.exe`，保留同级的 `_internal` 文件夹。适用于 Windows 10 或 11 x64，需要 .NET Framework 4.8 和 Microsoft Edge WebView2 Evergreen Runtime，无需安装 Python。

便携包目前未做代码签名。首次打开时可能看到 Windows 安全提示。详细操作和校验方法见 [使用指南](https://github.com/Myan0316/PowerPlanManager-GitHub-source/blob/v0.5.0/docs/USER_GUIDE.md)。
