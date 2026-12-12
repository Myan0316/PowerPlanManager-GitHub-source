[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Zip,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [string]$OutputDirectory,
    [string]$VmProvenance = ''
)

# Runs using Windows PowerShell and built-in .NET only. Does not install Python,
# enable virtualization, alter UAC/attachment policy, or change power settings.
$ErrorActionPreference = 'Stop'
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $env:TEMP ('PowerPlanManager-clean-evidence-' + [Guid]::NewGuid().ToString('N'))
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$report = [ordered]@{
    status = 'BLOCKED'
    purpose = 'P0-03 clean-machine evidence collection; manual provenance and UI evidence remain explicit'
    checks = [ordered]@{}
    operator = @{vm_provenance_statement=$VmProvenance; statement_is_not_machine_measurement=$true}
    system_write_commands = @()
    manual_evidence = [ordered]@{
        clean_VM_provenance = 'NOT_PROVIDED'
        browser_download_origin_and_screenshot = 'NOT_PROVIDED'
        startup_without_UAC = 'NOT_PROVIDED'
        icon_home_health_monitor_tray_and_exit = 'NOT_PROVIDED'
        actual_missing_Runtime_visible_prompt = 'NOT_PROVIDED'
    }
}
$powerBefore = $null
$package = $null

function Get-BytesHash([byte[]]$Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($algorithm.ComputeHash($Bytes))).Replace('-','').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}
function Get-ZoneEvidence([string]$File) {
    try {
        $bytes = [IO.File]::ReadAllBytes($File + ':Zone.Identifier')
        $text = [Text.Encoding]::UTF8.GetString($bytes)
        $match = [regex]::Match($text,'(?m)^ZoneId=(\d+)\s*$')
        $number = if ($match.Success) { [int]$match.Groups[1].Value } else { $null }
        return @{present=$true; zone_id=$number; stream_sha256=(Get-BytesHash $bytes)}
    } catch [IO.FileNotFoundException] { return @{present=$false; zone_id=$null} }
}
function Get-PowerHashes {
    $result = [ordered]@{}
    $command = Join-Path $env:SystemRoot 'System32\powercfg.exe'
    foreach ($option in @('/list','/getactivescheme','/qh')) {
        $text = (& $command $option 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0) { throw ('Read-only powercfg failed: ' + $option) }
        $result[$option] = Get-BytesHash ([Text.Encoding]::UTF8.GetBytes($text))
    }
    return $result
}
function Add-Check([string]$Name,[string]$Status,[hashtable]$Details) {
    $entry = [ordered]@{status=$Status}
    foreach ($key in $Details.Keys) { $entry[$key] = $Details[$key] }
    $report.checks[$Name] = $entry
}

try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or [IntPtr]::Size -ne 8) {
        throw 'This evidence collector requires Windows x64 PowerShell.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class PpmCleanToken {
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr p,uint a,out IntPtr t);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool GetTokenInformation(IntPtr t,int c,IntPtr b,uint n,out uint r);
  [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthorityCount(IntPtr s);
  [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthority(IntPtr s,uint i);
  public static int[] Read() {
    IntPtr token;
    if (!OpenProcessToken(GetCurrentProcess(),8,out token)) throw new System.ComponentModel.Win32Exception();
    try {
      uint size; GetTokenInformation(token,25,IntPtr.Zero,0,out size);
      IntPtr buffer=Marshal.AllocHGlobal((int)size);
      try {
        if (!GetTokenInformation(token,25,buffer,size,out size)) throw new System.ComponentModel.Win32Exception();
        IntPtr sid=Marshal.ReadIntPtr(buffer);
        byte count=Marshal.ReadByte(GetSidSubAuthorityCount(sid));
        int rid=Marshal.ReadInt32(GetSidSubAuthority(sid,(uint)(count-1)));
        IntPtr elevation=Marshal.AllocHGlobal(4);
        try {
          if (!GetTokenInformation(token,20,elevation,4,out size)) throw new System.ComponentModel.Win32Exception();
          return new int[]{rid,Marshal.ReadInt32(elevation)};
        } finally { Marshal.FreeHGlobal(elevation); }
      } finally { Marshal.FreeHGlobal(buffer); }
    } finally { CloseHandle(token); }
  }
}
'@
    $identity = [PpmCleanToken]::Read()
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $report.token = @{integrity_rid=$identity[0]; elevated=($identity[1] -ne 0); administrator_enabled=$admin}
    $os = Get-CimInstance Win32_OperatingSystem
    $computer = Get-CimInstance Win32_ComputerSystem
    $policy = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    $report.environment = [ordered]@{
        os=@{caption=$os.Caption; version=$os.Version; architecture=$os.OSArchitecture; languages=@($os.MUILanguages)}
        machine=@{manufacturer=$computer.Manufacturer; model=$computer.Model; hypervisor_present=$computer.HypervisorPresent}
        uac=@{EnableLUA=$policy.EnableLUA; ConsentPromptBehaviorAdmin=$policy.ConsentPromptBehaviorAdmin; ConsentPromptBehaviorUser=$policy.ConsentPromptBehaviorUser; PromptOnSecureDesktop=$policy.PromptOnSecureDesktop}
        collector_runtime='Windows PowerShell and built-in .NET; no Python invocation'
    }
    $commands = @()
    foreach ($name in @('python','python3','py','pypy','pypy3','conda')) {
        foreach ($command in @(Get-Command $name -CommandType Application -ErrorAction SilentlyContinue)) {
            $storeAlias = $command.Source -like '*\Microsoft\WindowsApps\*'
            $commands += @{name=$name; file=[IO.Path]::GetFileName($command.Source); microsoft_store_alias=$storeAlias}
        }
    }
    $registrations = @()
    foreach ($key in @('HKLM:\SOFTWARE\Python','HKLM:\SOFTWARE\WOW6432Node\Python','HKCU:\SOFTWARE\Python')) {
        if (Test-Path -LiteralPath $key) { $registrations += $key }
    }
    $pythonDetected = @($commands | Where-Object {-not $_.microsoft_store_alias}).Count -gt 0 -or $registrations.Count -gt 0
    $report.python_evidence = @{commands=$commands; registry_roots=$registrations; installation_detected=$pythonDetected;
        full_filesystem_absence_proven=$false; note='PATH and registration checks cannot exclude an unknown portable interpreter; review clean-VM provenance separately.'}
    Add-Check 'python_environment' $(if ($pythonDetected) {'BLOCKED'} else {'NO_INSTALLATION_DETECTED'}) @{
        reason=$(if ($pythonDetected) {'A Python installation is detectable; use the intended clean VM.'} else {'No registered/on-PATH Python was detected. Clean-VM provenance still requires operator evidence.'})}

    $Zip = (Get-Item -LiteralPath $Zip).FullName
    $actualHash = (Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
    $report.zip = [IO.Path]::GetFileName($Zip)
    $report.zip_sha256 = $actualHash
    if ($actualHash -ne $ExpectedSha256.ToLowerInvariant()) { throw 'ZIP SHA-256 does not match the approved final build.' }
    Add-Check 'approved_zip_hash' 'PASS' @{sha256=$actualHash}
    $report.download_mark = Get-ZoneEvidence $Zip
    Add-Check 'existing_internet_mark' $(if ($report.download_mark.zone_id -eq 3) {'PASS'} else {'BLOCKED'}) @{
        zone=$report.download_mark; browser_transfer_observed_by_collector=$false; artificial_mark_written=$false}
    $powerBefore = Get-PowerHashes
    $report.power_state_before = $powerBefore
    $report.power_hash_encoding = 'PowerShell text normalized to UTF-8'

    $expected = @()
    $archive = [IO.Compression.ZipFile]::OpenRead($Zip)
    try {
        $seen = @{}
        $total = [long]0
        foreach ($entry in $archive.Entries) {
            $name = $entry.FullName
            $parts = $name.TrimEnd('/').Split('/')
            if (-not $name -or $name.StartsWith('/') -or $name.Contains('\') -or $name.Contains(':') -or
                @($parts | Where-Object {$_ -eq '.' -or $_ -eq '..' -or -not $_ -or $_.TrimEnd([char[]]' .') -ne $_ -or $_ -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)'}).Count -gt 0) {
                throw 'ZIP contains an unsafe Windows extraction path.'
            }
            $key = $name.TrimEnd('/').ToLowerInvariant()
            if ($seen.ContainsKey($key)) { throw 'ZIP contains a duplicate Windows path.' }
            $seen[$key] = $true
            $total += $entry.Length
            if ($total -gt 536870912 -or $seen.Count -gt 10000) { throw 'ZIP exceeds the bounded acceptance package size.' }
            if (-not $name.EndsWith('/')) { $expected += @{name=$name; bytes=$entry.Length} }
        }
    } finally { $archive.Dispose() }
    $destination = Join-Path $OutputDirectory ('中文 空格 便携包 ' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $destination | Out-Null
    $shell = New-Object -ComObject Shell.Application
    $source = $shell.NameSpace($Zip)
    $target = $shell.NameSpace($destination)
    if ($null -eq $source -or $null -eq $target) { throw 'Windows Shell ZIP namespace is unavailable.' }
    $target.CopyHere($source.Items(),4 + 16)
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    do {
        $complete = $true
        foreach ($item in $expected) {
            $file = Join-Path $destination $item.name
            if (-not (Test-Path -LiteralPath $file -PathType Leaf) -or (Get-Item -LiteralPath $file).Length -ne $item.bytes) { $complete=$false; break }
        }
        if ($complete) { break }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    if (-not $complete) { throw 'Windows Shell extraction did not complete before deadline.' }
    $package = Join-Path $destination 'PowerPlanManager'
    $manifest = Get-Content -LiteralPath (Join-Path $package 'SHA256.json') -Raw | ConvertFrom-Json
    $manifestNames = @($manifest.PSObject.Properties.Name | Sort-Object)
    $fileNames = @(Get-ChildItem -LiteralPath $package -Recurse -File | Where-Object {$_.Name -ne 'SHA256.json'} | ForEach-Object {$_.FullName.Substring($package.Length+1).Replace('\','/')} | Sort-Object)
    if (@(Compare-Object $manifestNames $fileNames).Count) { throw 'Extracted file set differs from SHA256.json.' }
    foreach ($property in $manifest.PSObject.Properties) {
        if ((Get-FileHash -LiteralPath (Join-Path $package $property.Name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $property.Value) { throw 'Extracted package file hash mismatch.' }
    }
    $build = Get-Content -LiteralPath (Join-Path $package 'BUILD-INFO.json') -Raw | ConvertFrom-Json
    $report.version = $build.version
    Add-Check 'shell_extraction_and_package_hashes' 'PASS' @{file_count=$fileNames.Count; chinese_and_space_path=$true}
    $assemblyNames = @('_internal/pythonnet/runtime/Python.Runtime.dll','_internal/webview/lib/Microsoft.Web.WebView2.Core.dll','_internal/webview/lib/Microsoft.Web.WebView2.WinForms.dll')
    $report.assembly_marks_before_startup = [ordered]@{}
    foreach ($name in $assemblyNames) { $report.assembly_marks_before_startup[$name] = Get-ZoneEvidence (Join-Path $package $name) }
    if ($identity[0] -ne 8192 -or $identity[1] -ne 0 -or $admin) {
        Add-Check 'ordinary_permission_exe_startup' 'BLOCKED' @{reason='Run this collector from an ordinary Medium-integrity PowerShell window; it does not request or remove elevation.'}
    } else {
        $smokePath = Join-Path $OutputDirectory 'native-smoke-private.json'
        $exe = Join-Path $package 'PowerPlanManager.exe'
        $process = Start-Process -FilePath $exe -ArgumentList @('--smoke-test',('"' + $smokePath + '"')) -WorkingDirectory $package -PassThru
        $null = $process.Handle
        if (-not $process.WaitForExit(70000)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
            throw 'Packaged startup exceeded its deadline; forced cleanup is not a pass.'
        }
        $process.Refresh()
        if (-not (Test-Path -LiteralPath $smokePath)) { throw 'Packaged startup produced no native report.' }
        $smoke = Get-Content -LiteralPath $smokePath -Raw | ConvertFrom-Json
        $summary = @{exit_code=$process.ExitCode; passed=$smoke.passed; version=$smoke.version; frozen=$smoke.frozen;
            integrity=$smoke.integrity; elevated=$smoke.elevated; webview2=$smoke.webview2;
            plan_count=$smoke.plan_count; active_count=$smoke.active_count; renderer=$smoke.native.renderer; dpi=$smoke.native.dpi}
        if ($process.ExitCode -eq 0 -and $smoke.passed -and $smoke.frozen -and $smoke.integrity -eq 'Medium' -and
            $smoke.elevated -eq $false -and $smoke.version -eq $build.version -and $smoke.native.renderer -eq 'edgechromium') {
            Add-Check 'ordinary_permission_exe_startup' 'PASS' $summary
        } elseif ($smoke.error -like '*未检测到*WebView2*') {
            Add-Check 'ordinary_permission_exe_startup' 'BLOCKED' @{reason='WebView2 Runtime is genuinely unavailable in this environment; capture the normal-launch visible prompt before installing it.'; native_result=$summary}
        } else { throw 'Native startup did not meet all frozen/Medium/version/WebView2 checks.' }
        $report.assembly_marks_after_startup = [ordered]@{}
        foreach ($name in $assemblyNames) { $report.assembly_marks_after_startup[$name] = Get-ZoneEvidence (Join-Path $package $name) }
    }
} catch {
    $report.status = 'FAILED'
    $report.error = $_.Exception.Message
} finally {
    if ($null -ne $powerBefore) {
        try {
            $after = Get-PowerHashes
            $report.power_state_after = $after
            $same = $true
            foreach ($name in $powerBefore.Keys) { if ($powerBefore[$name] -ne $after[$name]) { $same=$false } }
            $report.power_state_unchanged = $same
            if (-not $same) { $report.status='FAILED'; $report.power_state_error='Read-only before/after plan hashes differ.' }
        } catch { $report.status='FAILED'; $report.power_state_error=$_.Exception.Message }
    }
    $json = $report | ConvertTo-Json -Depth 12
    foreach ($path in @($env:USERPROFILE,$env:TEMP,$OutputDirectory)) {
        if ($path) { $json=$json.Replace($path.Replace('\','\\'),'<private-path>').Replace($path,'<private-path>') }
    }
    [IO.File]::WriteAllText((Join-Path $OutputDirectory 'clean-machine-acceptance.json'),$json,(New-Object Text.UTF8Encoding($false)))
    Write-Host ('Evidence: ' + (Join-Path $OutputDirectory 'clean-machine-acceptance.json'))
    Write-Host 'Manual evidence still required: clean VM provenance, real browser download, startup without UAC, icon/home/health/monitor/tray/exit, and actual missing-Runtime prompt.'
    if ($package) { Write-Host ('Package for normal GUI checks: ' + $package) }
}
if ($report.status -eq 'FAILED') { exit 1 }
# Evidence collection is deliberately not a full P0-03 PASS without the manual matrix.
exit 2
