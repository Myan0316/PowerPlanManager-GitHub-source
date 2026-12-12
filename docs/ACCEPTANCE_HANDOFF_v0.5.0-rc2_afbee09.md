# RC2 Windows 实机验收交接：afbee09 候选

这份交接对应修复分支的 **`afbee09` / `0.5.0-rc2` CI 候选**，尚未合并 `main`，也不是已经发布的 Pre-release。当前 CI 的构建、电源及分发子项已通过；两个桌面 job 均因通知区图标尚未定位而停在 **0/20**。用户电脑上的同候选复测用于取得真实结果，不能预先认为问题一定来自产品或托管环境。

**本会话目前没有连接到你的 Windows 电脑执行命令。** 以下准备和首次启动需在该电脑完成；脚本会自动收集可执行的部分，其余实机矩阵仍需实际操作和审查。

## 1. 下载并解压外层交付包

在测试电脑已登录 GitHub 的真实浏览器中，下载 [push run 39 的 PowerPlanManager-windows-x64 artifact](https://github.com/Myan0316/PowerPlanManager-GitHub-source/actions/runs/48965694011/artifacts/16612774331)。不需要向审查者提供密码、GitHub token 或下载签名地址。

这是一个**外层 ZIP**，里面还有程序 ZIP、程序 `.sha256`、源码 ZIP 和构建核对报告。不要把外层 ZIP 当作程序 ZIP，也不要使用 GitHub 自动生成的 Source code ZIP。

| 对象 | 已核对的 SHA-256 |
| --- | --- |
| 浏览器下载的外层 artifact ZIP | `c9a810aef0ab4dfa28d0421d502fbae4762f0d145ad5bedd6f149c812789a306` |
| 内层 `PowerPlanManager-v0.5.0-rc2-win-x64.zip` | `2763c6ea40f4139718d5906ceb8db700d9cbf9d6545582eddb6738f08eb44c53` |
| 内层 `PowerPlanManager-GitHub-source.zip` | `f2a99756c65aeb408872cb6750190239951f5258ef7cae45b310b7639e7b1fe6` |

用 **Windows 文件资源管理器的“全部解压缩”**，将外层 ZIP 解压到本机 NTFS 磁盘上的一个新目录。保留浏览器下载记录和外层原文件，不解除外层或内层程序 ZIP 的下载标记，不经云盘、非 NTFS 介质或其他可能丢失备用数据流的方式中转。内层文件会在不同子目录里，下面的命令会递归定位。

此时**不用手动解压程序或源码 ZIP**。命令会核对程序和源码的上述固定散列、程序旁的校验文件，以及程序 ZIP 已有的 `ZoneId=3`。若真实标记没有传播到内层程序 ZIP，会明确停止；不要人工添加标记来取得通过。外层散列列在表中供核对，命令自动核对的是两个内层 ZIP。

## 2. 在管理员 Windows PowerShell 中一次启动

先准备同账户可用的 **Python 3.11 x64 完整安装**（包含 `venv`、`ensurepip`，不是嵌入式 ZIP）和 WebView2 Runtime；首次建立测试 venv 需要依赖下载网络。Python 只用于这台测试控制器，不能在另外用于“无 Python”验收的干净 VM 上安装它。

从开始菜单打开 **Windows PowerShell，以管理员身份运行，使用 64 位版本**，保持当前登录账户的交互式桌面。将下面整个命令块粘贴进去。它只询问一次：刚才由资源管理器解压的**外层交付包目录**。

如果解释器不在命令搜索路径中，可先将命令块开头的 `$ppmPythonOverride = ''` 改为实际 `python.exe` 完整路径。自动探测会尝试 `py -3.11` 和 `python`，确认版本、位数及必要模块后，将实际路径通过 `-Python` 传给入口；不需要运行 `Activate.ps1`。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $ppmPythonOverride = ''
    $ppmExpectedPortable = '2763c6ea40f4139718d5906ceb8db700d9cbf9d6545582eddb6738f08eb44c53'
    $ppmExpectedSource = 'f2a99756c65aeb408872cb6750190239951f5258ef7cae45b310b7639e7b1fe6'

    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or [IntPtr]::Size -ne 8) {
        throw '请在测试电脑的 64 位 Windows PowerShell 中运行。'
    }
    $ppmPrincipal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $ppmPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw '请用同一登录账户以管理员身份打开 Windows PowerShell，再运行本命令块。'
    }
    Get-ExecutionPolicy -List | Format-Table -AutoSize

    function Assert-PpmPlainPath([string]$Path) {
        $candidate = [IO.Path]::GetFullPath($Path)
        while ($candidate) {
            if (Test-Path -LiteralPath $candidate) {
                $item = Get-Item -LiteralPath $candidate -Force
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    throw '请选择本机普通目录；交接路径不经过链接或重解析点。'
                }
            }
            $parent = [IO.Path]::GetDirectoryName($candidate)
            if ($parent -eq $candidate) { break }
            $candidate = $parent
        }
    }

    $ppmInput = (Read-Host '粘贴外层交付包的解压目录（不是 ZIP 文件或源码目录）').Trim().Trim('"')
    $ppmRoot = Get-Item -LiteralPath $ppmInput -Force
    if (-not $ppmRoot.PSIsContainer) { throw '需要选择外层 ZIP 已解压出的目录。' }
    Assert-PpmPlainPath $ppmRoot.FullName
    $ppmDrive = New-Object System.IO.DriveInfo -ArgumentList ([IO.Path]::GetPathRoot($ppmRoot.FullName))
    if (-not $ppmDrive.IsReady -or $ppmDrive.DriveType -eq [IO.DriveType]::Network -or $ppmDrive.DriveFormat -ne 'NTFS') {
        throw '交付包必须位于本机 NTFS 磁盘，不能使用映射的网络盘。'
    }

    $ppmPending = New-Object 'System.Collections.Generic.Stack[System.String]'
    $ppmFiles = New-Object 'System.Collections.Generic.List[System.IO.FileInfo]'
    $ppmPending.Push($ppmRoot.FullName)
    $ppmEntries = 0
    while ($ppmPending.Count) {
        foreach ($item in Get-ChildItem -LiteralPath ($ppmPending.Pop()) -Force) {
            $ppmEntries++
            if ($ppmEntries -gt 1000) { throw '请选择本轮外层交付包的独立解压目录，不要选择整个下载目录或磁盘。' }
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw '交付目录中出现链接或重解析点，已停止。' }
            if ($item.PSIsContainer) { $ppmPending.Push($item.FullName) }
            else { $ppmFiles.Add($item) }
        }
    }
    $ppmZips = @($ppmFiles | Where-Object { $_.Extension -eq '.zip' })
    $ppmPortableMatches = @($ppmZips | Where-Object { $_.Name -eq 'PowerPlanManager-v0.5.0-rc2-win-x64.zip' })
    $ppmSourceMatches = @($ppmZips | Where-Object { $_.Name -eq 'PowerPlanManager-GitHub-source.zip' })
    if ($ppmZips.Count -ne 2 -or $ppmPortableMatches.Count -ne 1 -or $ppmSourceMatches.Count -ne 1) {
        throw '本轮交付目录必须恰好包含一个程序 ZIP 和一个匹配源码 ZIP；请勿混放其他轮次。'
    }
    $ppmPortable = $ppmPortableMatches[0]
    $ppmSource = $ppmSourceMatches[0]
    $ppmChecksums = @($ppmFiles | Where-Object { $_.Name -eq ($ppmPortable.Name + '.sha256') })
    if ($ppmChecksums.Count -ne 1 -or $ppmChecksums[0].DirectoryName -ne $ppmPortable.DirectoryName) {
        throw '程序 ZIP 旁必须有唯一的对应 .sha256 文件。'
    }
    $ppmChecksumFields = (Get-Content -LiteralPath $ppmChecksums[0].FullName -Raw).Trim() -split '\s+'
    if ($ppmChecksumFields.Count -ne 2 -or $ppmChecksumFields[0] -ne $ppmExpectedPortable -or $ppmChecksumFields[1] -ne $ppmPortable.Name) {
        throw '随包校验文件与本轮已确认的程序身份不符。'
    }
    if ((Get-FileHash -LiteralPath $ppmPortable.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ppmExpectedPortable -or
        (Get-FileHash -LiteralPath $ppmSource.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ppmExpectedSource) {
        throw '程序或源码 ZIP 的字节与本轮候选不符，未启动验收。'
    }
    try { $ppmZone = Get-Content -LiteralPath $ppmPortable.FullName -Stream Zone.Identifier -Raw }
    catch { throw '无法读取程序 ZIP 的真实下载标记；请检查浏览器下载和资源管理器解压链，不要手工补标记。' }
    $ppmZoneIds = @([regex]::Matches($ppmZone, '(?im)^\s*ZoneId\s*=\s*(\d+)\s*$'))
    if ($ppmZoneIds.Count -ne 1 -or $ppmZoneIds[0].Groups[1].Value -ne '3') {
        throw '程序 ZIP 未保留唯一的 Internet ZoneId=3；未启动验收。'
    }
    Write-Host '程序、源码 SHA-256 和程序 ZIP 现有下载标记已核对；未打印原始下载流。'

    $ppmProbeCode = "import json,platform,struct,sys,venv,ensurepip; assert platform.system()=='Windows' and sys.version_info[:2]==(3,11) and struct.calcsize('P')==8; ensurepip.version(); print(json.dumps(dict(executable=sys.executable,version=platform.python_version())))"
    $ppmPayload = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($ppmProbeCode))
    $ppmProbeCommand = "import base64;exec(base64.b64decode('$ppmPayload'))"
    $ppmCandidates = @()
    if ($ppmPythonOverride) {
        $command = Get-Command -Name $ppmPythonOverride -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $ppmCandidates += @{Executable=$command.Source; Prefix=@()}
    } else {
        foreach ($name in @('py','python')) {
            $command = Get-Command -Name $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            $ppmPrefix = @()
            if ($name -eq 'py') { $ppmPrefix = @('-3.11') }
            if ($command) { $ppmCandidates += @{Executable=$command.Source; Prefix=$ppmPrefix} }
        }
    }
    $ppmPython = $null
    foreach ($candidate in $ppmCandidates) {
        $ppmArguments = @($candidate.Prefix) + @('-I','-B','-X','utf8','-c',$ppmProbeCommand)
        $ppmPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $ppmOutput = @(& $candidate.Executable @ppmArguments 2>$null)
            $ppmCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = $ppmPreference }
        if ($ppmCode -ne 0) { continue }
        try {
            $ppmResult = ($ppmOutput -join "`n") | ConvertFrom-Json
            if ($ppmResult.version -match '^3\.11\.' -and (Test-Path -LiteralPath $ppmResult.executable -PathType Leaf)) {
                $ppmPython = [string]$ppmResult.executable
                break
            }
        } catch { continue }
    }
    if (-not $ppmPython) { throw '未找到含 venv/ensurepip 的 Python 3.11 x64。请准备完整安装，或在命令块开头指定实际 python.exe 路径。' }

    $ppmLocal = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    if (-not $ppmLocal) { throw '当前账户的 LocalAppData 不可用。' }
    $ppmSourceRoot = Join-Path $ppmLocal ('PowerPlanManager-Acceptance-Source-afbee09-' + [Guid]::NewGuid().ToString('N'))
    Assert-PpmPlainPath $ppmSourceRoot
    New-Item -ItemType Directory -Path $ppmSourceRoot | Out-Null
    Expand-Archive -LiteralPath $ppmSource.FullName -DestinationPath $ppmSourceRoot
    $ppmEntry = Join-Path $ppmSourceRoot 'scripts\run-acceptance.ps1'
    if (-not (Test-Path -LiteralPath $ppmEntry -PathType Leaf)) { throw '匹配源码中缺少验收入口。' }
    Write-Host ('已单独解压匹配源码：' + $ppmSourceRoot)
    Write-Host '现在按现有执行策略启动入口；如果脚本加载前被策略阻止，不会生成验收分享包。'
    $ppmController = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    & $ppmController -NoProfile -File $ppmEntry -Zip $ppmPortable.FullName -ExpectedSha256 $ppmExpectedPortable -Python $ppmPython -Mode All
    Write-Host ('入口进程退出码：' + $LASTEXITCODE + '。请保留上方实际结果；2 不代表整套验收通过。')
}
```

命令只解压已核对的源码 ZIP，不修改源码字节，不创建源码内 venv。测试依赖、证据及私有恢复资料由入口写到源码树以外；源码新目录与默认 `LocalAppData\PowerPlanManager-Acceptance` 证据树相互独立。

命令显示现有执行策略，然后使用正常 `-File` 启动入口；不设置执行策略、不使用 Bypass、不批量解除下载标记，也不更改 UAC 或目录 ACL。管理员身份不会自动解除脚本执行限制：`Restricted` 会阻止 `.ps1`，`RemoteSigned` 也可能阻止带 Internet 标记的未签名源码脚本。若当前策略在入口加载前拒绝执行，**此时没有分享包可找**；返回错误即可，由测试机现有管理流程处理经核对源码的运行许可。不要解除程序 ZIP 或整个交付目录的下载标记。

## 3. 运行期间与返回文件

- 控制器会对**预登记的临时计划副本**执行真实复制、写入、激活、导入和删除，并在结束时恢复原活动计划、核对原计划；最终 EXE 会另以实际 Medium、未提权状态启动并核对。全机隐藏属性不是某个计划的私有属性：自动阶段读取并核对它们，不替代手工显示/恢复验收；未解释的变化会阻断。保留原计划备份与恢复账本，不自行批量删除计划。
- `All` 包含电源、20 轮桌面、分发和连续 8 小时采集，条件具备时总耗时超过 8 小时。保持交互式桌面可用、电脑持续唤醒，不锁屏、休眠、重启或关闭控制器；桌面操作时不要争用鼠标键盘。入口不会自动更改睡眠策略。任一写入阶段失败、阻塞或未完成，后继写入阶段停止；只读分发仍可收集证据，所以不能预先保证本轮一定进入八小时阶段。
- 最后只返回入口打印的 **`PowerPlanManager-acceptance-evidence-<轮次>.zip`**。默认位置为当前账户 `LocalAppData\PowerPlanManager-Acceptance\<轮次>\`。它只包含固定白名单的报告、清单和必要截图；分享前检查内容。不要打包整个轮次目录或返回 `.pow`、恢复账本、配置、私有日志、原始下载流。
- 退出 `1` 表示失败；`2` 表示阻塞、未完成或待审。即使八小时数据采完，也只是 `REVIEW_REQUIRED`，不是全部 RC2 通过。若入口已运行但分享包生成失败，保留本机恢复资料并返回最后错误，不改为发送整个目录。

完整最终 EXE 交互、真实 UAC 同意/取消、标准账户、无 Python 干净 VM、真正缺少 Runtime、实际游戏/启动器、实体 GPU/电池、Windows 版本与 DPI 等，仍按 [WINDOWS_ACCEPTANCE.md](WINDOWS_ACCEPTANCE.md) 的矩阵逐项实测。当前自动工具的托盘阻塞是否在用户电脑复现，以本轮报告为准。所有必需验收和恢复检查完成并通过后，才合并 `main`，再从合并代码重建并发布新的 Pre-release。

### 参考

- [本轮分条审查记录与待验证项](CODE_REVIEW_REPORT_v0.5.0-rc2.md)
- [GitHub：下载 workflow artifacts](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)
- [Microsoft：Windows PowerShell 5.1 执行策略](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)
- [Microsoft：Unblock-File 会移除 Zone.Identifier](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.utility/unblock-file?view=powershell-5.1)
