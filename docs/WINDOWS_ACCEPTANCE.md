# Windows 实机验收入口

本入口把可自动完成的实机验证收集到一个证据包。它使用最终便携 ZIP、与该 ZIP **逐文件字节一致**的源码，以及真实 Windows 电源计划和桌面；运行完毕仍需核对干净机、真实 UAC、硬件和显示矩阵。验收口径以 [REVIEW_RULES.md](REVIEW_RULES.md) 和 [REQUIREMENTS_v0.5.0-rc2.md](REQUIREMENTS_v0.5.0-rc2.md) 为准。

PR #2 已阶段性合并，合并本身没有关闭任何实机验收项。后续候选分别留存证据。脚本不会合并分支、创建标签或发布 Release，也不会把尚未执行的用例记为通过。

### 双模式界面的开发回归

以下命令适用于普通权限的交互式 Windows 桌面。先按 [README](../README.md) 准备 `$python`、Chrome 和 Playwright 的 `NODE_PATH`。在仓库外新建证据目录。只读检查期间请关闭其他本应用实例，保持屏幕、供电、计划和负载稳定。

```powershell
$ui = Join-Path $env:LOCALAPPDATA ('PowerPlanManager-dev/ui-' + [guid]::NewGuid().ToString('N'))
$env:PPM_BROWSER_OUTPUT = Join-Path $ui 'browser'
node tests/web/workspace-flow.cjs
& $python -X utf8 tests/web/native_scenario.py --output-dir "$ui/scenario"
& $python -X utf8 tests/windows/ui_workspace.py --output-dir "$ui/placement"
```

- **交互与排版**　`workspace.json` 和截图来自 Chrome 测试接口。检查按下后移出取消、连续预览、键盘返回、减少动效、高对比度、跨模式草稿和分批保存。布局记录区分支持与拒绝的尺寸。相同尺寸的分区在浏览器中共测一次。浏览器像素密度和 WebView2 页面缩放都不能替代 Windows 显示缩放实测。
- **联调**　`native-scenario.json` 来自隐藏的 WebView2、桌面桥接和业务代码。Windows 电源操作、硬件、进程列表和时钟使用测试替身。核对取消零写入、创建与复用、只改接电一侧、提前恢复、冷却重入、手动接管和暂停。
- **真实窗口**　`placement-*/first.json` 和 `restart.json` 记录实际工作区、DPI、窗口边框、可见按钮和重启记忆。两种模式测试三档尺寸和 11 个内置分区。因可用区域过小而拒绝的分区单列。此脚本仅预览本机方案，不会确认应用。物理拔屏、异 DPI 跨屏、系统原生贴靠需另测。Windows 11 还应按 [微软窗口指南](https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/ui/apply-snap-layout-menu) 分别记录最大化按钮和 Win + Z 的表现。

对比资源时将 `$baseline` 指向可信的旧版源码根目录。下列测量各自启动独立的进程树，逐条执行并核对退出码。请勿与其他桌面验收并行。

```powershell
& $python -X utf8 tests/windows/ui_resources.py --source $baseline --output-dir "$ui/before"
& $python -X utf8 tests/windows/ui_resources.py --output-dir "$ui/after"
& $python -X utf8 tests/windows/ui_resources.py --rule off --modes cycles --output-dir "$ui/cycles"
```

默认在关闭、开启自动切换两种条件下分别预热 60 秒、记录 300 秒，输出 `ui-resources.json`。旧版若没有普通首页，只记录原有监控页、最小化和托盘。新版本另测普通首页。启用时使用不会命中的测试进程名，真实枚举进程并阻止计划写入。核对 `stable`、硬件采样次数、进程扫描次数、CPU、GPU、私有字节、句柄和线程。剔除电源状态变化的时段。额外的 `cycles` 用于观察反复切换后的增长趋势。以上结果仅覆盖对应源码，便携包、长稳、真实授权与用户试用需单独留证。

同时核对 `visibility_stable` 和 `minimum_webview_processes`。若测量中途窗口显示状态改变，或进程树中已找不到 WebView2，只保留该时段的诊断信息，重新测量。同一命令可加 `--rule on --modes tray` 等参数单独复测。单测隐藏状态时，脚本会先确认监控实际开始了采样。

### 普通桌面的只读托盘对照

若控制器不能导出计划备份或托管桌面找不到图标，可先在普通交互桌面对照同一便携包。使用已安装 pywinauto 和 Pillow 的 Python 3.11，关闭其他本应用实例，设置 `$zip`、可信的 `$expectedSha256` 和仓库外的 `$evidence`。运行期间不要操作鼠标键盘。

```powershell
python -X utf8 tests/windows/packaged_tray_probe.py --zip $zip --expected-sha256 $expectedSha256 --output-dir $evidence --draft-close tray
```

将 `tray` 改为 `exit` 可检查关闭即退出。省略 `--draft-close` 只检查图标、菜单和正常关闭。脚本在隔离配置中操作，保持自动切换关闭，不保存电源参数。每次生成独立的 `tray-probe-*/packaged-tray.json`。OBSERVED 仅表示观测到所选行为，不计入 P0-04 的 20 轮。报告含本机诊断信息，分享前脱敏。

托管桌面验收失败后的 `tray-diagnostic.json` 还记录源码进程的 Shell 查询。只有 `SOURCE_RECTANGLE_OBSERVED` 表示系统为该源码进程的通知图标返回了非空位置；查不到是未确认，并不等于图标未注册。这个结果不能替代最终 EXE 的托盘查找、菜单或退出检查。

若源码进程未取得位置，诊断会在同一受限进程中临时添加一个不使用产品资源的 Win32 对照图标，记录添加、位置查询、删除和窗口销毁。对照结果用于区分测试环境与应用差异，不计入 20 轮。

需要核对双模式首页时，可在装有 pywin32 和 Pillow 的环境中加 `--capture-home`。脚本通过 Windows 的 PrintWindow 请求本次应用窗口自行绘制，保存 `normal.png`、`professional.png`。若页面为空则停止，不读取桌面区域。截图可能包含计划名和设备信息，请仅在本地核对。另用 `tests/windows/package_check.py` 运行此包的只读启动测试。该测试在首次加载和刷新后，将前端呈现的名称、GUID、活动标记与 Windows 重新枚举的结果逐项核对，并记录列表摘要。在同一设备记录 `powercfg /list` 和 `powercfg /getactivescheme`，将 ZIP 散列、截图和命令结果一并留存。

在独占的 Windows 11 测试桌面可追加 `--check-snap`。该选项只在测试窗口处于前台且没有按着修饰键或鼠标键时发出 Win + Z，记录窗口样式、前台归属、可见窗口数量变化和位置。它不选择系统分区。即使出现新窗口也不能据此判定系统分区、调整和还原成功。

## 1. 本机自动部分：一次启动

### 准备三个文件和一个测试环境

从本轮验收交付物取得最终 `PowerPlanManager-v<版本>-win-x64.zip`、对应的 `.sha256` 文件，以及同一次 Windows 构建导出的 `PowerPlanManager-GitHub-source.zip`。版本从便携 ZIP 内的 `BUILD-INFO.json` 读取，不由脚本文件名推断。

1. 用测试电脑上的真实浏览器下载最终便携 ZIP，保留浏览器下载记录和原 ZIP。不要先解除该便携 ZIP 的下载标记，也不要通过会丢失 NTFS 备用数据流的方式中转它。分发检查会读取已有的 `Zone.Identifier`；缺失时记录阻塞。
2. 将对应源码包完整解压，例如 `D:\PPM source`。使用构建导出的源码包，不用 GitHub 自动生成的 Source code ZIP 替代，不转换换行、不编辑文件，不把 venv 或证据放进源码目录。入口会调用 `release_metadata.source_snapshot()`，核对 `BUILD-INFO.inputs` 的完整文件集合与每个 SHA-256；电源和长稳 runner 在写入前还会独立复核。
3. 使用获准进行临时电源计划测试的 Windows 10/11 x64 电脑，准备 **Python 3.11 x64** 和可运行的 WebView2 Runtime。首次运行需要安装 Python 测试依赖的网络连接。用同一个交互式登录账户打开 **管理员 PowerShell**，进入源码根目录。控制器需要 High 权限建立和恢复测试副本；被验收的 EXE 会单独核对为 Medium、未提权。该方式不能替代真实标准账户登录或 UAC 同意/取消证据。

运行下列命令，替换便携 ZIP 路径和交付清单中的真实 SHA-256（64 个十六进制字符）：

```powershell
Set-Location -LiteralPath 'D:\PPM source'
.\scripts\run-acceptance.ps1 `
  -Zip 'C:\Users\Test\Downloads\PowerPlanManager-v0.5.0-rc2-win-x64.zip' `
  -ExpectedSha256 '<交付清单中的64字符SHA-256>' `
  -Mode All
```

SHA-256 应来自已确认的本轮构建清单；只对正在下载的同一个文件自行算散列，不能建立它与待验收构建的对应关系。命令示例中的 `<…>` 必须替换。

入口优先寻找 `py -3.11`，否则使用 `python`，并核实版本和 64 位架构。也可显式传入 `-Python 'C:\Python311\python.exe'`。默认在证据目录的新一轮子目录中建立 venv，安装 `requirements.txt`、`pywinauto==0.6.9` 和 `Pillow==13.0.0`。依赖、缓存、临时文件与证据均写入源码目录以外。

若已有专用测试 venv，可附加 `-VenvDirectory 'D:\PPM test venv'`；它必须是 Python 3.11 x64，且 `include-system-site-packages=false`。传入已有 venv 的 Python 路径也可复用该环境。脚本会在这个明确选定的 venv 中安装所列依赖，不修改全局 Python。

入口不自行提权、不更改 UAC、附件策略或 PowerShell 执行策略。推荐使用已获准运行项目脚本的 PowerShell 7，分发检查会沿用同一主机。Windows PowerShell 5.1 入口仍使用系统自带主机。如现有策略阻止脚本，按测试机已有管理流程处理。保留**便携 ZIP** 的真实下载标记。建议用较短的独立证据目录，例如 `-EvidenceDirectory "$env:LOCALAPPDATA\PPM-Evidence"`，为系统备份文件名留出路径长度。

### 运行期间

`All` 依次运行电源副本验证、20 轮桌面验证、分发验证和连续 8 小时资源采集，总耗时超过 8 小时。让测试电脑保持交互式桌面可用，避免锁屏、休眠、重启、关闭控制器或同时运行其他电源计划工具。桌面验证会操作此应用的窗口、编辑器和托盘，不要同时争用鼠标键盘。长稳 runner 不修改系统睡眠策略；观测到睡眠或超过 90 秒的心跳缺口时会记为未完成，并尝试恢复测试副本。

电源、桌面和长稳阶段使用登记的临时计划副本。结束时先恢复原活动计划，再只删除本轮登记的副本，最后复核原计划；电源和长稳报告还包含隐藏属性前后核对。备份、恢复账本和隔离配置保留在本机。任一写入阶段失败、阻塞或未完成时，后续有系统写入的阶段停止，保留证据供核对；不要通过批量删除计划来“清理”。

分发阶段只做包、下载标记、普通权限启动和错误提示检查，不改变系统电源计划。前一阶段失败后，它仍可独立采集证据。入口无法确认包和源码一致时，不启动任何被验收程序。

### 分次运行与参数

| 参数 | 含义 |
| --- | --- |
| `-Zip` | 最终便携 ZIP 的原始下载文件。分发阶段把同一文件传给 `--browser-zip`。 |
| `-ExpectedSha256` | 已确认构建清单中的 SHA-256。与实测文件不一致时停止。 |
| `-Python` | 可选的 Python 3.11 x64 可执行文件，不接受一整段 shell 命令。 |
| `-EvidenceDirectory` | 证据父目录；每次创建唯一子目录，避免覆盖前一轮恢复资料。默认在当前账户的 `LocalAppData\PowerPlanManager-Acceptance`。自选位置须在源码目录外，且本人普通权限可写；只允许管理员写入的目录可能使 Medium 子进程受阻，入口不修改既有目录 ACL。 |
| `-VenvDirectory` | 可选的源码目录外专用 venv。可复用已有隔离环境。 |
| `-Mode Automated` | 电源、20 轮桌面与分发；不做 8 小时采集。适合先检查本机条件。 |
| `-Mode Soak` | 单独做连续 8 小时采集；仍先核对 ZIP、完整源码和权限，不复用上一轮进程的时间。 |
| `-Mode All` | 默认，依次执行所有自动阶段。 |

如需分两次执行，第一轮把上面的 `-Mode All` 改为 `-Mode Automated`，确认没有失败及恢复问题，再用相同 ZIP、SHA-256、源码运行 `-Mode Soak`。分别保留两个证据包。多次短跑、多个 CI job、拼接不同进程的时间，均不满足“连续至少 8 小时”。

## 2. 输出与判定

每轮最后打印一个 `PowerPlanManager-acceptance-evidence-<轮次>.zip` 路径。分享前检查里面的报告和截图，然后把该 ZIP 返回给审查者。不要压缩整个证据父目录：其中包含原计划 `.pow`、恢复账本、隔离用户配置、解压程序及私有日志。

分享包使用固定文件白名单：

| 文件 | 可以证明的范围 |
| --- | --- |
| `acceptance-summary.json` | 实际版本、便携 ZIP SHA-256、完整源码匹配、控制器权限、每阶段状态、开始结束时间和未完成项。 |
| `power/power-acceptance.json` | 生产源码 API 对登记副本的真实写入、AC/DC 读回、故障注入与恢复核对。GUI 和真实 UAC 不在其通过范围内。 |
| `desktop/desktop-acceptance.json` | 最终 EXE 的真实 UI Automation、20 轮草稿取消/确认、关闭/托盘、活动计划同步及退出清理。本机和自托管环境不读取屏幕像素；只有一次性的 GitHub-hosted CI 会附带指定编辑区域截图。 |
| `distribution/distribution-acceptance.json`、`runtime-unavailable.png` | 已有真实 Internet 标记的 ZIP 经 Shell 解压与启动、单独标注的模拟标记白名单验证、按进程隔离 Runtime 定位后的可见提示。浏览器下载过程仍需操作者证明。 |
| `soak/resource-soak.json`、`resource-samples.csv`、`resource-timeline.jsonl` | 同一 EXE 实例的实际持续时间、15 分钟资源样本、窗口/托盘/自动切换状态操作时序和恢复结果。只有该应用及其所属进程被采样，不收集全机进程名单或其他应用标题。 |
| `manual-evidence-template.json` | 全部 P0/P1/P2 用例的 `NOT_TESTED` 模板，供实际执行后填写。 |
| `sharing-manifest.json` | 分享文件清单与 SHA-256，便于核对传回的证据。 |

分享副本会清洗完整的已知私人路径（含账户路径）和 URL 查询字符串，不按裸账户名或计算机名替换普通词语，以免改坏固定证据文件名。原始恢复证据留在本机；部分分发测试材料放在当前账户 `LocalAppData` 的专用目录，仍位于源码树外。分享包不收集这些材料、`.pow`、profiles、原始下载流、凭据、signed URL、控制器完整日志或任意目录。手工截图也要遮住私人计划名、账户名、其他应用窗口和私人路径。

入口退出码与整体结论：

| 退出码 | 含义与下一步 |
| --- | --- |
| `1` | 存在失败、证据不一致或分享包生成失败。保留证据；若涉及真实写入，先核对恢复结果。修复后对相同范围重跑，不能合并或发布受影响版本。 |
| `2` | 有环境阻塞、未完成或待审证据。打开总报告看具体阶段；`BLOCKED`、`INCOMPLETE`、`REVIEW_REQUIRED` 都不能折算成通过。 |

入口不会用退出码 `0` 宣布整套 RC2 已通过。即使自动子项全通过，`full_rc2_acceptance` 仍为 `NOT_TESTED`，直到剩余矩阵被执行并审查。长稳完整运行 8 小时后返回 `REVIEW_REQUIRED`：还需查看趋势、异常时段及监控采样启停证据。强制中断遗留的 `RUNNING` 也属于未完成。

## 3. 独立干净虚拟机：不安装 Python

P0-03 必须在**现成、来源可说明的干净 Windows x64 虚拟机**另做。开发机清空 PATH、临时 venv、管理员令牌降为 Medium，或本机已有 Runtime 时改变单个进程的查找目录，各自只能证明对应子项。

1. 记录虚拟机来源、Windows 版本/build、初始软件状态和测试账户类型。不要在这台 VM 上运行前面的 Python 控制器。把同一份已核对的源码解压过来，只需使用其中的 PowerShell 采集脚本；这不会安装 Python。
2. 在 VM 内用真实浏览器下载**同一 SHA-256** 的便携 ZIP。保留来源页和下载完成的截图，原 ZIP 保持 Internet 下载标记。用普通权限 PowerShell 运行：

```powershell
.\tests\windows\clean_machine_acceptance.ps1 `
  -Zip 'C:\Users\Test\Downloads\PowerPlanManager-v0.5.0-rc2-win-x64.zip' `
  -ExpectedSha256 '<同一构建的64字符SHA-256>' `
  -OutputDirectory 'C:\Users\Test\Desktop\PPM clean evidence' `
  -VmProvenance '由何种干净镜像创建、何时创建、初始已安装软件；不要填账户名或机器标识'
```

脚本只用 Windows PowerShell/.NET。它记录 Python 命令/注册信息的探测、实际权限、UAC 配置、ZIP 散列与下载标记，通过 Windows Shell 解压到中文加空格目录，再以当前普通权限启动最终 EXE 的原生 smoke 检查。管理员控制台不会被当作普通权限通过。`NO_INSTALLATION_DETECTED` 只表示检测位置中没有发现 Python；虚拟机初始状态和没有另放便携 Python 的事实仍需说明。

3. 按打印出的解压位置，普通双击 `PowerPlanManager.exe`，记录版本、图标、主页计划、体检、硬件看板、托盘、关闭及彻底退出，确认启动没有 UAC。报告中的原生 smoke 不能替代这些完整操作。
4. 在**实际没有可用 WebView2 Runtime** 的干净 VM/快照中普通双击 EXE，保留明确安装提示截图及环境记录。不要为测试卸载工作电脑的 Runtime。若现成 VM 已带 Runtime，此项填 `BLOCKED`，另用满足条件的初始环境；开发机上的空 Runtime 目录覆盖只能作为单独的“定位失败提示”子项。取得真正缺失时的提示证据后，再按产品提示安装官方 Runtime，并在同一 ZIP 上验证正常启动。

返回 `clean-machine-acceptance.json` 和经过检查的手工截图，不返回 `native-smoke-private.json` 或整个解压目录。该采集脚本退出 `2` 表示尚需手工证明来源和完整 UI；出现 `1` 时先处理报告中的失败。VM 来源声明是操作者信息，与机器自动探测分开记录。

## 4. 其余必须补齐的实机矩阵

把自动分享包中的 `manual-evidence-template.json` 另存为手工记录。各用例初始均为 `NOT_TESTED`；只有实际执行并附证据后才填写 `PASS`、`FAILED`、`BLOCKED` 或有事实依据的 `NOT_APPLICABLE`。设备尚未提供记 `BLOCKED`；设备本身确实没有某传感器时，应验证对应降级显示，并写明理由。

每一项记录：同一版本与 ZIP SHA-256、系统/硬件、账户和权限、操作时间、步骤、预期、实际、证据文件、缺陷编号及修复后复测。任何一轮另起的手工写入都需重新保存原活动 GUID、计划清单、各计划 AC/DC 快照、隐藏属性原值和测试基底备份；不能拿上一轮自动检查结束时的结果替代新的基线。通过应用在副本上操作，逐个记录其 GUID；结束时先恢复活动计划和隐藏属性，再清理明确属于本轮的副本并读回原状态。

| 用例 | 自动部分已有的证据类型 | 仍必须实际执行、保留的证据 |
| --- | --- | --- |
| **P0-01 预设与保存** | 匹配源码 API、真实副本、AC/DC 独立读回、未选项和原计划核对。 | 在最终 EXE 中逐一操作满血高性能、清凉静音、夜间挂机、离电续航；换基底、改名、取消单项、分别微调 AC/DC；覆盖立即/稍后启用。记录新 GUID、两侧读回、未选项不变、非法输入在复制前被拦截，以及导出/回读/切换/删除。 |
| **P0-02 真实授权与未知结果** | 源码故障注入及 Medium 启动边界，不含真实安全桌面。 | 从普通权限最终 EXE 发起确实需要授权的预设、单项保存、隐藏项显示及恢复；分别同意/取消真实 UAC，记录每批最多一次、取消后草稿保留及状态读回。同账户管理员的 Medium 登录与真正标准账户登录分别记录；跨账户凭据不能充当同账户授权通过。隔离环境里的复制后失败、助手中断、超时和读回不一致要验证可见结果、GUID、失败项及刷新前冻结写入。 |
| **P0-03 分发与干净机** | 真实原 ZIP 标记与 Shell 解压子项、模拟白名单、进程级 Runtime 定位失败提示。 | 完成上一节无 Python VM、浏览器来源与下载截图、普通完整 UI、启动无 UAC、实际缺 Runtime 的提示和安装后恢复。保留完整环境事实，不把开发机解释为干净机。 |
| **P0-04 20 轮生命周期** | 若桌面报告为 PASS：20 轮最终 EXE、草稿取消/确认、关闭即退出/关闭到托盘、自动切换开/关、托盘/窗口同步、退出清理。 | 检查确为 20 轮且每轮均通过，进程树和托盘图标在 10 秒内消失；缺少托盘可访问性等必需证据时按报告补测对应场景，不能用结束进程后的空进程树充当自然退出。本机不采集屏幕截图不影响这些真实操作与读回的判定。 |
| **P1-01 实际触发进程** | 副本之间的真实写入和受控进程触发时序。 | 分别用真实桌面应用、全屏游戏、启动器触发；覆盖多个匹配进程重叠、8 秒冷却内重启、恢复原计划/指定回退、窗口与托盘手动干预、普通权限拒绝。记录进程启动/退出时点和实际活动 GUID，无后台 UAC。受控命令行进程不替代游戏/启动器。 |
| **P1-02 连续 8 小时** | 同一实例每 15 分钟采样主进程及所属子进程 CPU、私有内存、句柄、线程，并轮换前台/最小化/托盘/恢复、半程开启自动切换。 | 检查实测持续时间、心跳空洞、所有进程汇总趋势、卡死/崩溃/异常弹窗以及持续单调增长；另核实看板前台 1.5～2 秒采样、隐藏即停、恢复即采样、关闭自动切换无进程扫描。一次启动和资源 CSV 不能独自证明内部采样节奏。 |
| **P1-03 硬件读数** | 环境记录可说明本次实际有哪些 GPU/电池，不能扩大设备覆盖。 | 台式机与笔记本；AC/拔电/充电/放电；NVIDIA、AMD、Intel 及缺厂商库设备。对照系统工具记录 CPU 频率/占用、GPU、温度、电量/功率方向和负载变化；缺传感器、无电池、恒定热区应正确降级。无需安装驱动或提升产品权限。 |
| **P1-04 对比、体检、隐藏项** | 部分 AC/DC 和故障路径的源码测试。 | 用测试副本形成仅 AC、仅 DC、单侧缺项差异，核对原值、单位、总数、隐藏/搜索/分类。中文/英文系统对照 `/a`、`/lastwake`、`/waketimers`、`/requests`。真实显示/恢复隐藏项后，计数刷新且编辑草稿保留，覆盖 BUG-026；保存原属性和恢复后读回。 |
| **P2-01 系统与 DPI** | 当前桌面报告只证明其实际系统、DPI 与当前可达控件。 | Windows 10/11 x64 中文/英文；系统实际设置的 100%/125%/150%/200% 缩放、跨屏移动；默认 940×620、最小 420×460、最大化、长名称。按场景截图验证按钮可达、弹窗及表单不重叠/截断。浏览器视口缩放不能替代 Windows DPI。 |
| **P2-02 易用性与偏好** | 已有回归和桌面操作子项。 | 浅色/深色/跟随系统、系统强调色、高对比度；平衡/高性能/节能的对应插画；查看不激活；键盘导航、可见焦点、取消返回以及重启后的偏好保留。 |

真实 UAC 发生在安全桌面时，常规 UI Automation 无法把它算作已点击或已观察。由测试者实际同意/取消，记录操作次数、时间和应用返回结果；必要时用外部设备拍摄测试提示，隐去账户信息。不要降低 UAC 策略或把安全桌面改为普通桌面来让自动化通过。

## 5. 审查、修复、复测、合并与 Pre-release

审查者依据总报告、各子项报告和手工矩阵逐项给出“通过 / 需修改 / 待验证”。发现产品问题后记录缺陷、修复、重建匹配源码与便携包，对修复路径和受影响回归重测；最终 P0 必须绑定最终 ZIP 的 SHA-256。出现新构建时不能直接把旧 ZIP 的通过记录移到新 SHA 上。

### 版本与交付顺序

以下三个版本沿用 [验收用例](REQUIREMENTS_v0.5.0-rc2.md)。命令中的 rc2 仅为示例，实际测试要替换为当次版本和可信散列。

| 版本 | 验收与变更范围 | GitHub 标记 |
| --- | --- | --- |
| v0.5.0-rc2 | 修复已确认问题。P0 全通过，修复项复测通过，完成本轮长稳与兼容性矩阵，审查 V01～V05 证据。 | Pre-release |
| v0.5.0-rc3 | 冻结功能，处理 RC2 反馈并回归现有配置、备份与升级流程。P0、P1 全通过，P2 无功能阻断。 | Pre-release |
| v0.5.0 | 从通过验收的候选准备正式包。复核去掉候选后缀后的标题、文件版本、归档名和发布说明，重新执行正式版验收。 | 正式版、Latest |

各版使用单独目录，记录提交、程序与源码 ZIP 散列、系统环境、验收结果和恢复结论。每个最终包都跑完整 20 轮和连续 8 小时，保留采集记录与人工趋势审查。用独立测试配置验证前一版的外观、托盘、自动切换设置和已有备份可读取，先关闭旧进程，升级失败可回到旧目录。缺失环境单列并保留阻塞状态。P2 显示问题记录影响和处理结论。数据丢失、错误写入、失败误报成功和后台循环授权一律阻断。

合并前确认无阻断或重大问题，恢复核对通过，待合并源码与验收输入一致。合并后核对提交和公开输入，执行 `scripts/release_check.py` 校验便携包、校验文件和源码包。若重建改变了 ZIP 散列，按新包重新验收。标签指向已审查的提交。发布前核对草稿附件和预发布标记，发布后重新下载核验，确认预发布不会替换 Latest。只公开脱敏结论，恢复账本和本机配置留在测试机。

整个入口保留 `NOT_TESTED`、`BLOCKED`、`INCOMPLETE` 和 `REVIEW_REQUIRED`，目的就是让缺少的实机证据清晰可补，而不是用收集脚本的完成状态替代验收结论。
