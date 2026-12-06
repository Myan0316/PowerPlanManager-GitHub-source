[CmdletBinding()]
param(
    [string]$Python = (Join-Path $env:LOCALAPPDATA 'PowerPlanManager-dev\venv\Scripts\python.exe'),
    [string]$Source = (Get-Location).Path,
    [string]$Dist,
    [string]$Work,
    [switch]$AllowLowSource
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Write-Error ('Python 不存在，请先按 README 在仓库外创建环境：' + $Python)
    exit 1
}
$checkArgs = @('-X', 'utf8', (Join-Path $PSScriptRoot 'dev_environment.py'), '--source', $Source)
if ($Dist) { $checkArgs += @('--dist', $Dist) }
if ($Work) { $checkArgs += @('--work', $Work) }
if ($AllowLowSource) { $checkArgs += '--allow-low-source' }
& $Python @checkArgs
$checkExit = $LASTEXITCODE
if ($checkExit -ne 0) {
    Write-Host '环境预检未通过。若出现 _ctypes/DLL 加载错误，请使用仓库外 Python，并从普通 Windows 终端重试。'
}
exit $checkExit
