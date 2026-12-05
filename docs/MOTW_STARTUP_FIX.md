# 下载 ZIP 启动失败：MOTW、Low 完整性与修复边界

日期：2026-12-05。状态：待验收预览包；源码与本地便携包自测完成，Medium 原生启动、交互式 UAC 与跨机验证未执行，不能记为稳定版通过。本文供独立审核对照证据和代码边界。

## 1. 用户现象与最短证据

用户下载便携 ZIP、完整解压后运行 `PowerPlanManager-Preview.exe`，启动失败。旧包在仓库 `dist` 中运行 `--smoke-test` 得到：

```text
Failed to resolve Python.Runtime.Loader.Initialize from ...\_internal\pythonnet\runtime\Python.Runtime.dll
```

同一包的 `--diagnose` 可以通过，说明 Python 运行时、网页资源、WebView2 Runtime 检测和计划读取本身正常；失败发生在 pywebview 启动、CLR 加载 `Python.Runtime.dll` 的阶段。

## 2. MOTW 是主因

浏览器下载 ZIP 时，Windows 给 ZIP 写入 `Zone.Identifier`（Mark-of-the-Web，MOTW）。解压工具通常把该标记复制到每个解压出的文件。.NET Framework 4 默认拒绝从“远程/Internet 来源”加载程序集，因此：

1. `_internal/pythonnet/runtime/Python.Runtime.dll` 带 MOTW；
2. `_internal/webview/lib/Microsoft.Web.WebView2.Core.dll` 也带 MOTW；
3. pythonnet 只把失败概括成 `Failed to resolve Python.Runtime.Loader.Initialize`。

本机用新包做模拟：给上述两个 DLL 写入 `Zone.Identifier`，不改变其他文件；冻结 EXE 的 `--unblock-self-test` 清除 2 个标记，随后 `--diagnose` 在隔离 PATH、无外部 Python 的环境通过。`tests/windows/package_check.py` 会重复这个模拟。

早期“解除下载标记不是解决因素”的结论只针对本机构建产物：本机 `dist` 中的 DLL 本身没有 MOTW，所以当时无法复现下载路径；用户从浏览器下载的 ZIP 才会把 MOTW 带到 DLL。两者不矛盾。

## 3. Low 完整性是次因，不是用户通常遇到的主因

Windows 进程完整性取“用户令牌完整性”和“可执行文件完整性标签”的较小值。仓库/受限目录可能带 Low 标签，从其中启动的进程就是 Low；Low 令牌下混合模式 `Python.Runtime.dll` 也可能初始化失败。当前 DSH 工作会话本身就是 Low（`whoami /groups` 显示 `S-1-16-4096`），所以本会话不能代表用户普通桌面的 Medium 环境：

- Low 会话中，本机 `--smoke-test` 仍失败；`test_elevation_server.PeerVerificationTests` 的 4 项也无法创建 Medium 标签命名管道（Win32 1314），因此明确跳过。
- 用户把 ZIP 解压到桌面、文档等普通目录时，进程是 Medium；此时“解压后仍失败”应优先按 MOTW 处理。
- 若把 ZIP 解压回源码仓库或带 Low 标签的目录，Low 才是原因；错误提示会要求把整个文件夹移到桌面/文档。

## 4. 修复的精确边界

`src/desktop/startup.py` 的 `unblock_package()` 只在**冻结包**启动、导入 pywebview/.NET 之前运行：

- 根目录仅来自 `Path(sys.executable).resolve().parent`，以及 one-file 构建的 `sys._MEIPASS`；
- 递归范围仅限该程序目录内的普通文件；
- 只删除文件名后的 `:Zone.Identifier` 备用数据流；
- 不写入、不删除、不改名任何用户文件；不碰 `%LOCALAPPDATA%\PowerPlanManager` 的备份、外观或计划文件；
- 不修改 ACL、完整性标签、注册表、执行策略、防火墙、UAC 或全局 .NET 信任设置；
- 源码运行默认不做任何清理；`--unblock-self-test` 只用于包内自测。

如果包目录只读，清理会失败；程序保留具体失败信息并显示可执行的手工步骤：右键 ZIP → 属性 → 解除锁定，再完整解压到普通可写目录。

## 5. 为什么没有启用 loadFromRemoteSources

`<loadFromRemoteSources enabled="true" />` 是 .NET Framework 的应用配置文件开关。启用后，进程内从远程/带 MOTW 位置加载的程序集被授予完全信任；作用范围是**整个进程的所有 Assembly.LoadFrom 路径**，而不仅是本程序的两个随包 DLL，并且需要随包携带 `.exe.config`。它也不能解决 Low 完整性。

本任务采用更窄、可审计的替代方案：只删除本程序随包文件上的 MOTW 流。这样不需要放宽 .NET 的远程程序集信任，也不会影响用户其他程序或全局安全设置。此前该配置也未获自动审批通过，因此没有保留。

其他可选方案（本次未采用）：

- 让用户在解压前对 ZIP“解除锁定”；
- 单文件打包，让 DLL 在临时目录重新生成而不继承 ZIP 的 MOTW；
- 签名安装器或安装到普通用户目录；
- 对只读目录给出明确错误并让用户换到可写目录。

## 6. 已执行与未执行

已执行：

- 128 项 Python 测试：124 通过，4 项 Low 会话管道权限用例明确跳过；
- 2 个前端文件共 9 组通过（`t001` 6 组、`t003` 3 组），与历史 9 组一致；
- 最终 ZIP 105 个文件清单/CRC、模拟 MOTW 清理、隔离 PATH `--diagnose`、非法 helper 退出码 2；
- 只读实机 4 个计划、每个 144 项设置，读取前后计划列表和活动 GUID 不变；非管理员导出以 0x522 拒绝；
- 打包网页在 Orchestrator 的 Chromium/WebView 面板中完成 18 项设置、AC/DC 草稿、隐藏项页、取消授权提示的交互检查。

未执行（不得记为通过）：

- 普通 Medium 桌面上的原生 WebView2 窗口启动；
- 交互式 UAC 成功/取消、另一管理员账户；
- Windows 125%/150%/200% DPI、多屏和另一台无 Python 干净电脑；
- 真实临时计划的保存、导入、导出、备份、恢复和隐藏项属性写入。

最小手工步骤见 `docs/CROSS_MACHINE_CHECKLIST.md`。
