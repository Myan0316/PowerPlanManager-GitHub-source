[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Zip,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [string]$Python = '',
    [string]$EvidenceDirectory = '',
    [ValidateSet('Automated','Soak','All')][string]$Mode = 'All',
    [string]$VenvDirectory = ''
)

# The controller needs an existing High token for disposable-plan writes.
# Each packaged application is independently required to run at Medium.
# No self-elevation, execution-policy changes, UAC changes, or source-tree writes.
$ErrorActionPreference = 'Stop'
$sourceRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$started = [DateTime]::UtcNow
$runId = $started.ToString('yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$savedEnvironment = @{}
$oldLocation = Get-Location
$runDirectory = $privateDirectory = $shareDirectory = $venvPython = $basePython = $zipPath = $null
$hasFailure = $false
$collectionBlocked = $false
$canRun = $false
$canWrite = $false
$writeBlockReason = ''
$report = [ordered]@{
    schema_version = 1
    status = 'RUNNING'
    full_rc2_acceptance = 'NOT_TESTED'
    merge_or_release_authorized_by_this_script = $false
    mode = $Mode
    started_utc = $started.ToString('o')
    version = $null
    zip_sha256 = $null
    expected_zip_sha256 = $ExpectedSha256.ToLowerInvariant()
    preflight = [ordered]@{}
    phases = [ordered]@{}
    pending = @('Clean Windows VM without Python and real browser provenance',
        'Real same-account UAC approval and cancellation; standard-account behavior',
        'GUI presets/save/hidden-setting recovery and remaining P0 evidence',
        'Eight-hour trend and actual monitor/scanner cadence review',
        'Real application/game/launcher, GPU/battery, OS/language/DPI/theme matrix')
    sharing = [ordered]@{status='NOT_CREATED'; files=@(); excluded='Backups, recovery ledgers, profiles, logs, extracted binaries, browser transports and raw download-mark streams stay local.'}
}
foreach ($name in @('power','desktop','distribution','soak')) {
    $requested = $(if ($name -eq 'soak') {$Mode -in @('Soak','All')} else {$Mode -in @('Automated','All')})
    $report.phases[$name] = @{status=$(if ($requested) {'PENDING'} else {'NOT_REQUESTED'})}
}

function Assert-SeparateTree([string]$Path,[string]$Other,[string]$Label) {
    $one = [IO.Path]::GetFullPath($Path).TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
    $two = [IO.Path]::GetFullPath($Other).TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
    if ($one.StartsWith($two,[StringComparison]::OrdinalIgnoreCase) -or $two.StartsWith($one,[StringComparison]::OrdinalIgnoreCase)) {
        throw ($Label + ' must be outside, and must not contain, the source tree.')
    }
}

function Assert-NoReparseAncestor([string]$Path) {
    $candidate = [IO.Path]::GetFullPath($Path)
    while ($candidate) {
        if (Test-Path -LiteralPath $candidate) {
            $item = Get-Item -LiteralPath $candidate -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Evidence and virtual-environment paths must not follow reparse points.' }
        }
        $parent = [IO.Path]::GetDirectoryName($candidate)
        if ($parent -eq $candidate) { break }
        $candidate = $parent
    }
}

function Set-RunEnvironment([string]$Name,[string]$Value) {
    if (-not $savedEnvironment.ContainsKey($Name)) { $savedEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name,'Process') }
    [Environment]::SetEnvironmentVariable($Name,$Value,'Process')
}

function Protect-SharedText([string]$Text) {
    $paths = @($sourceRoot,$runDirectory,$VenvDirectory,$zipPath,$basePython,$env:USERPROFILE,$env:LOCALAPPDATA,$env:APPDATA) |
        Where-Object {$_} | Select-Object -Unique | Sort-Object -Property Length -Descending
    foreach ($path in $paths) {
        foreach ($form in @($path.Replace('\','\\\\'),$path.Replace('\','\\'),$path.Replace('\','/'),$path)) {
            $Text = $Text.Replace($form,'<private-path>')
        }
    }
    # Reports should never contain download credentials; additionally remove
    # URL query strings from the share copy, leaving the private original alone.
    return [regex]::Replace($Text,'(?i)(https?://[^?\s"\\]+)\?[^"\s\\]+','$1?<redacted-query>')
}

function Write-Json([string]$Path,$Value) {
    $json = Protect-SharedText ($Value | ConvertTo-Json -Depth 40)
    [IO.File]::WriteAllText($Path,$json,(New-Object Text.UTF8Encoding($false)))
}

function Save-Summary {
    if ($runDirectory) { Write-Json (Join-Path $runDirectory 'acceptance-summary.json') $report }
}

function Invoke-PythonJson([string]$Executable,[string[]]$Prefix,[string]$Code,[string[]]$Arguments) {
    $payload = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Code))
    $command = "import base64;exec(base64.b64decode('" + $payload + "'))"
    $nativeArguments = @($Prefix) + @('-I','-B','-X','utf8','-c',$command) + @($Arguments)
    $stderr = Join-Path $privateDirectory ('probe-' + [Guid]::NewGuid().ToString('N') + '.log')
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $text = & $Executable @nativeArguments 2> $stderr
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previousPreference }
    if ($code -ne 0) { throw 'The selected Python could not run the read-only probe. Details remain in private probe logs.' }
    return (($text -join "`n") | ConvertFrom-Json)
}

function Invoke-LoggedProcess([string]$Executable,[string[]]$Arguments,[string]$Log) {
    $previousPreference = $ErrorActionPreference
    try {
        # Windows PowerShell 5 represents native stderr as ErrorRecord objects.
        # Preserve the actual process exit code instead of treating a warning
        # on stderr as an exception. The full log is private and never shared.
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments 2>&1 | ForEach-Object {
            $line = [string]$_
            Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
            Write-Host $line
        }
        return $LASTEXITCODE
    } finally { $ErrorActionPreference = $previousPreference }
}

function Invoke-AcceptancePhase([string]$Name,[string]$Script,[string]$Summary,[string[]]$Extra,[bool]$Writes) {
    if (-not $canRun) {
        $report.phases[$Name] = @{status='SKIPPED'; reason='Package/source/runtime preflight or isolated dependencies are unavailable.'}
        Save-Summary
        return
    }
    if ($Writes -and ($hasFailure -or -not $canWrite)) {
        $report.phases[$Name] = @{status='SKIPPED'; reason=$(if ($hasFailure) {'A prior failure prohibits further system-write phases.'} elseif ($writeBlockReason) {$writeBlockReason} else {'An existing High administrator controller is required for registered disposable-plan writes.'})}
        Save-Summary
        return
    }
    $scriptPath = Join-Path $sourceRoot $Script
    if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
        $report.phases[$Name] = @{status='FAILED'; reason='The matching source package is missing a required acceptance runner.'}
        $script:hasFailure = $true
        return
    }
    $directory = Join-Path $runDirectory $Name
    New-Item -ItemType Directory -Path $directory | Out-Null
    $entry = [ordered]@{status='RUNNING'; system_write_phase=$Writes; started_utc=[DateTime]::UtcNow.ToString('o'); report=($Name + '/' + $Summary)}
    $report.phases[$Name] = $entry
    Save-Summary
    Write-Host ('Starting ' + $Name + ' evidence collection ...')
    $arguments = @('-E','-s','-B','-X','utf8',$scriptPath,'--zip',$zipPath,'--output-dir',$directory) + @($Extra)
    try {
        $code = Invoke-LoggedProcess -Executable $venvPython -Arguments $arguments -Log (Join-Path $privateDirectory ($Name + '.log'))
        $entry.exit_code = $code
        $path = Join-Path $directory $Summary
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'The phase did not produce its required summary report.' }
        $result = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        $status = [string]$result.status
        if ($status -notin @('PASS','FAILED','BLOCKED','INCOMPLETE','REVIEW_REQUIRED')) { throw 'The phase has no completed, recognized result; RUNNING is not acceptance evidence.' }
        if (($code -eq 0 -and $status -ne 'PASS') -or ($code -eq 1 -and $status -ne 'FAILED') -or
            ($code -eq 2 -and $status -notin @('BLOCKED','INCOMPLETE','REVIEW_REQUIRED')) -or $code -notin @(0,1,2)) {
            throw 'The process exit code and phase summary disagree.'
        }
        if ($result.zip_sha256 -and $result.zip_sha256 -ne $report.zip_sha256) { throw 'A phase tested different ZIP bytes.' }
        if ($result.version -and $result.version -ne $report.version) { throw 'A phase tested a different build version.' }
        $entry.status = $status
        if ($result.implemented_checks_status) { $entry.implemented_checks_status = $result.implemented_checks_status }
        if ($status -eq 'FAILED') { $script:hasFailure = $true }
        if ($Writes -and $status -in @('BLOCKED','INCOMPLETE')) {
            $script:canWrite = $false
            $script:writeBlockReason = 'A previous system-write phase is blocked or incomplete; further system-write phases are skipped.'
        }
    } catch {
        $entry.status = 'FAILED'
        $entry.reason = $_.Exception.Message
        $script:hasFailure = $true
    } finally {
        $entry.finished_utc = [DateTime]::UtcNow.ToString('o')
        Save-Summary
    }
}

$runtimeProbe = @'
import json, platform, struct, sys
print(json.dumps(dict(executable=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
    version=list(sys.version_info[:3]), bits=struct.calcsize('P') * 8,
    windows=platform.system() == 'Windows', virtual_environment=sys.prefix != sys.base_prefix)))
'@
$sourceProbe = @'
import json, sys, zipfile
from pathlib import Path
root, archive = map(Path, sys.argv[1:3])
sys.path[:0] = [str(root / 'scripts'), str(root / 'tests' / 'windows')]
result = dict(status='FAILED')
try:
    from release_tools.release_metadata import source_snapshot, VERSION
    with zipfile.ZipFile(archive) as package:
        items = [x for x in package.infolist() if x.filename == 'PowerPlanManager/BUILD-INFO.json']
        if len(items) != 1 or items[0].file_size > 2097152:
            raise ValueError('Missing, duplicate or oversized BUILD-INFO.json.')
        build = json.loads(package.read(items[0]))
    expected, actual = build['inputs'], source_snapshot()
    if not isinstance(expected, dict) or not expected or expected != actual:
        raise ValueError('BUILD-INFO inputs do not exactly match the current public source file set and bytes. Use the matching exported source archive; do not convert line endings.')
    if build['version'] != VERSION:
        raise ValueError('BUILD-INFO version differs from the matching source version.')
    result.update(version=build['version'], input_count=len(actual), exact_source_snapshot=True)
    from native_ci import Win32, public_token
    win = Win32()
    token = win.process_token()
    result['controller_token'] = public_token(token, token['_user_sid'])
    result['interactive_desktop'] = win.desktop_state()['interactive_window_station']
    result['status'] = 'PASS'
except Exception as error:
    result['status'] = 'BLOCKED' if result.get('exact_source_snapshot') else 'FAILED'
    result['error'] = str(error)
print(json.dumps(result, ensure_ascii=True))
'@

try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or [IntPtr]::Size -ne 8) {
        throw 'Use Windows x64 PowerShell on the intended test PC.'
    }
    if (-not $EvidenceDirectory) { $EvidenceDirectory = Join-Path $env:LOCALAPPDATA 'PowerPlanManager-Acceptance' }
    $EvidenceDirectory = [IO.Path]::GetFullPath($EvidenceDirectory)
    Assert-SeparateTree $EvidenceDirectory $sourceRoot 'Evidence directory'
    Assert-NoReparseAncestor $EvidenceDirectory
    $runDirectory = Join-Path $EvidenceDirectory $runId
    $privateDirectory = Join-Path $runDirectory 'private'
    $shareDirectory = Join-Path $runDirectory 'share'
    New-Item -ItemType Directory -Path $privateDirectory,$shareDirectory | Out-Null
    Save-Summary
    $zipPath = (Get-Item -LiteralPath $Zip).FullName
    if (-not (Test-Path -LiteralPath $zipPath -PathType Leaf)) { throw 'The final portable ZIP is unavailable.' }
    $report.zip_sha256 = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($report.zip_sha256 -ne $report.expected_zip_sha256) {
        $hasFailure = $true
        throw 'The portable ZIP hash differs from the approved build. No acceptance application was launched.'
    }
    $report.preflight.approved_zip_hash = 'PASS'
    Set-RunEnvironment 'PYTHONDONTWRITEBYTECODE' '1'
    Set-RunEnvironment 'PYTHONUTF8' '1'
    Set-RunEnvironment 'PYTHONIOENCODING' 'utf-8'
    Set-RunEnvironment 'PIP_DISABLE_PIP_VERSION_CHECK' '1'
    Set-RunEnvironment 'PIP_REQUIRE_VIRTUALENV' 'true'
    Set-RunEnvironment 'PIP_NO_INPUT' '1'
    Set-RunEnvironment 'PIP_CACHE_DIR' (Join-Path $privateDirectory 'pip-cache')
    $temporaryDirectory = Join-Path $privateDirectory 'temp'
    New-Item -ItemType Directory -Path $temporaryDirectory | Out-Null
    Set-RunEnvironment 'TEMP' $temporaryDirectory
    Set-RunEnvironment 'TMP' $temporaryDirectory
    Set-Location -LiteralPath $sourceRoot
    $prefix = @()
    if ($Python) {
        $basePython = (Get-Command -Name $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    } elseif (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
        $basePython = (Get-Command py -CommandType Application | Select-Object -First 1).Source
        $prefix = @('-3.11')
    } else {
        $basePython = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    }
    $runtime = Invoke-PythonJson -Executable $basePython -Prefix $prefix -Code $runtimeProbe -Arguments @()
    if (-not $runtime.windows -or $runtime.bits -ne 64 -or $runtime.version[0] -ne 3 -or $runtime.version[1] -ne 11) {
        throw 'The controller requires an existing Windows x64 Python 3.11 installation. Use -Python with its executable path.'
    }
    $basePython = [string]$runtime.executable
    $report.preflight.python = @{status='PASS'; version=($runtime.version -join '.'); bits=$runtime.bits}
    $preflight = Invoke-PythonJson -Executable $basePython -Prefix @() -Code $sourceProbe -Arguments @($sourceRoot,$zipPath)
    $report.preflight.source_and_controller = $preflight
    $report.version = $preflight.version
    if ($preflight.status -ne 'PASS') {
        $hasFailure = $preflight.status -eq 'FAILED'
        throw 'The exact source/build/controller preflight is unavailable; see acceptance-summary.json.'
    }
    $canWrite = $preflight.controller_token.integrity -eq 'High' -and $preflight.controller_token.elevated -and $preflight.controller_token.admin_enabled
    $report.preflight.disposable_write_controller = $(if ($canWrite) {'PASS'} else {'BLOCKED'})
    if (-not $canWrite) { Write-Host 'This console is not High. Power/desktop/soak write phases will be skipped; independent distribution evidence may still run.' }
    if (-not $VenvDirectory) {
        $VenvDirectory = $(if ($Python -and $runtime.virtual_environment) {$runtime.prefix} else {Join-Path $runDirectory 'venv'})
    }
    $VenvDirectory = [IO.Path]::GetFullPath($VenvDirectory)
    Assert-SeparateTree $VenvDirectory $sourceRoot 'Virtual environment'
    Assert-NoReparseAncestor $VenvDirectory
    $venvPython = Join-Path $VenvDirectory 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $VenvDirectory)) {
        Write-Host 'Creating an isolated Python 3.11 environment outside the source tree ...'
        $code = Invoke-LoggedProcess -Executable $basePython -Arguments @('-I','-B','-m','venv',$VenvDirectory) -Log (Join-Path $privateDirectory 'venv-setup.log')
        if ($code -ne 0) { throw 'The external virtual environment could not be created; see private setup logs.' }
    }
    $configuration = Join-Path $VenvDirectory 'pyvenv.cfg'
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf) -or -not (Test-Path -LiteralPath $configuration -PathType Leaf) -or
        (Get-Content -LiteralPath $configuration -Raw) -notmatch '(?im)^include-system-site-packages\s*=\s*false\s*$') {
        throw 'Use an isolated venv with include-system-site-packages=false; an existing global environment is not modified.'
    }
    Assert-NoReparseAncestor $venvPython
    Assert-NoReparseAncestor $configuration
    $venv = Invoke-PythonJson -Executable $venvPython -Prefix @() -Code $runtimeProbe -Arguments @()
    if (-not $venv.virtual_environment -or $venv.bits -ne 64 -or $venv.version[0] -ne 3 -or $venv.version[1] -ne 11 -or
        [IO.Path]::GetFullPath($venv.prefix).TrimEnd('\') -ne $VenvDirectory.TrimEnd('\')) { throw 'The selected venv does not provide the required isolated x64 Python 3.11.' }
    Write-Host 'Installing the documented acceptance dependencies in the external venv ...'
    $installArguments = @('-I','-B','-m','pip','install','--disable-pip-version-check','--no-input','--require-virtualenv',
        '-r',(Join-Path $sourceRoot 'requirements.txt'),'pywinauto==0.6.9','Pillow==13.0.0')
    $code = Invoke-LoggedProcess -Executable $venvPython -Arguments $installArguments -Log (Join-Path $privateDirectory 'dependency-install.log')
    if ($code -ne 0) { throw 'Acceptance dependencies could not be installed. The source tree was not used as an environment; see private setup logs.' }
    $report.preflight.dependencies = @{status='PASS'; venv_outside_source=$true; requirements='requirements.txt'; pywinauto='0.6.9'; Pillow='13.0.0'}
    $canRun = $true
    if ($Mode -in @('Automated','All')) {
        Invoke-AcceptancePhase 'power' 'tests/windows/power_cases/power_acceptance.py' 'power-acceptance.json' @('--allow-local-disposable-writes') $true
        Invoke-AcceptancePhase 'desktop' 'tests/windows/desktop_cases/desktop_acceptance.py' 'desktop-acceptance.json' @('--cycles','20') $true
        $distributionArgs = @('--browser-zip',$zipPath)
        if ($PSVersionTable.PSEdition -eq 'Core') {
            $distributionArgs += @('--powershell-exe',(Join-Path $PSHOME 'pwsh.exe'))
        }
        Invoke-AcceptancePhase 'distribution' 'tests/windows/distribution_cases/distribution_acceptance.py' 'distribution-acceptance.json' $distributionArgs $false
    }
    if ($Mode -in @('Soak','All')) {
        Invoke-AcceptancePhase 'soak' 'tests/windows/desktop_cases/resource_soak.py' 'resource-soak.json' @('--allow-local-disposable-writes','--hours','8','--sample-seconds','900') $true
    }
    # Detect user/editor/packaging changes over a long run before returning evidence.
    $report.preflight.final_source_snapshot = Invoke-PythonJson -Executable $venvPython -Prefix @() -Code $sourceProbe -Arguments @($sourceRoot,$zipPath)
    $report.preflight.final_zip_hash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($report.preflight.final_source_snapshot.status -ne 'PASS' -or $report.preflight.final_zip_hash -ne $report.zip_sha256) { $hasFailure=$true }
} catch {
    $collectionBlocked = $true
    $report.error = $_.Exception.Message
    Write-Host $report.error
} finally {
    $report.finished_utc = [DateTime]::UtcNow.ToString('o')
    $report.duration_seconds = [Math]::Round(([DateTime]::UtcNow-$started).TotalSeconds,3)
    foreach ($name in @($report.phases.Keys)) {
        if ($report.phases[$name].status -eq 'PENDING') {
            $report.phases[$name] = @{status='SKIPPED'; reason='The controller stopped before this phase; see preflight and the top-level error.'}
        }
    }
    $report.status = $(if ($hasFailure) {'FAILED'} elseif ($collectionBlocked -or -not $canRun -or @($report.phases.Values | Where-Object {$_.status -in @('BLOCKED','INCOMPLETE','SKIPPED','RUNNING')}).Count) {'BLOCKED'} else {'REVIEW_REQUIRED'})
    if ($runDirectory) {
        try {
            $manual = [ordered]@{schema_version=1; version=$report.version; zip_sha256=$report.zip_sha256; overall='NOT_TESTED';
                instruction='Fill observations and evidence after performing each required case. A collected automatic subcase is not a full-case PASS. Keep private recovery files on this PC.'; cases=@()}
            foreach ($case in @('P0-01','P0-02','P0-03','P0-04','P1-01','P1-02','P1-03','P1-04','P2-01','P2-02')) {
                $manual.cases += [ordered]@{id=$case; status='NOT_TESTED'; environment_and_permission=''; steps=''; expected=''; actual=''; evidence_files=@(); defect_ids=@(); retest_status='NOT_TESTED'}
            }
            Write-Json (Join-Path $runDirectory 'manual-evidence-template.json') $manual
            # Fixed filenames only. Never recursively copy a phase directory:
            # those directories contain real recovery backups and profiles.
            $allowlist = @('acceptance-summary.json','manual-evidence-template.json',
                'power/power-acceptance.json','desktop/desktop-acceptance.json',
                'distribution/distribution-acceptance.json','distribution/runtime-unavailable.png',
                'soak/resource-soak.json','soak/resource-samples.csv','soak/resource-timeline.jsonl')
            foreach ($round in 1..20) {
                $allowlist += ('desktop/round-{0:00}-draft.png' -f $round)
                $allowlist += ('desktop/round-{0:00}-failure.png' -f $round)
            }
            $report.sharing.status = 'PREPARING'
            Save-Summary
            $shared = @()
            foreach ($relative in $allowlist) {
                $source = Join-Path $runDirectory $relative
                if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { continue }
                Assert-NoReparseAncestor $source
                if ((Get-Item -LiteralPath $source).Length -gt 33554432) { throw 'A public evidence file exceeds the bounded sharing size.' }
                $target = Join-Path $shareDirectory $relative
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
                if ([IO.Path]::GetExtension($source) -eq '.png') { [IO.File]::Copy($source,$target,$false) }
                else {
                    $text = Protect-SharedText ([IO.File]::ReadAllText($source,[Text.Encoding]::UTF8))
                    [IO.File]::WriteAllText($target,$text,(New-Object Text.UTF8Encoding($false)))
                }
                $shared += $relative
            }
            $report.sharing.status = 'CREATED'
            $report.sharing.files = @($shared) + @('sharing-manifest.json')
            Save-Summary
            [IO.File]::Copy((Join-Path $runDirectory 'acceptance-summary.json'),(Join-Path $shareDirectory 'acceptance-summary.json'),$true)
            $manifest = [ordered]@{version=$report.version; zip_sha256=$report.zip_sha256; files=@()}
            foreach ($relative in $shared) {
                $manifest.files += @{path=$relative; sha256=(Get-FileHash -LiteralPath (Join-Path $shareDirectory $relative) -Algorithm SHA256).Hash.ToLowerInvariant()}
            }
            Write-Json (Join-Path $shareDirectory 'sharing-manifest.json') $manifest
            Add-Type -AssemblyName System.IO.Compression
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $shareZip = Join-Path $runDirectory ('PowerPlanManager-acceptance-evidence-' + $runId + '.zip')
            $pendingZip = $shareZip + '.pending'
            $archive = [IO.Compression.ZipFile]::Open($pendingZip,[IO.Compression.ZipArchiveMode]::Create)
            try {
                foreach ($relative in $report.sharing.files) {
                    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive,(Join-Path $shareDirectory $relative),$relative,[IO.Compression.CompressionLevel]::Optimal) | Out-Null
                }
            } finally { $archive.Dispose() }
            [IO.File]::Move($pendingZip,$shareZip)
            Write-Host ('Share this ZIP after checking its listed reports/screenshots: ' + $shareZip)
            Write-Host ('Private recovery evidence and logs remain on this PC: ' + $runDirectory)
        } catch {
            $report.sharing.status = 'FAILED'
            $report.sharing.error = $_.Exception.Message
            $report.status = 'FAILED'
            $hasFailure = $true
            Save-Summary
            Write-Host 'The evidence ZIP could not be completed. Preserve the local evidence and recovery files.'
        }
    }
    foreach ($name in $savedEnvironment.Keys) { [Environment]::SetEnvironmentVariable($name,$savedEnvironment[$name],'Process') }
    Set-Location -LiteralPath $oldLocation.Path
}

Write-Host ('Collection result: ' + $report.status + '. Full RC2 acceptance remains NOT_TESTED until all required evidence is reviewed.')
if ($hasFailure) { exit 1 }
# A wrapper run never approves the missing manual matrix, merge, or release.
exit 2
