[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$ReleasePath,
    [string]$SourceZip,
    [string]$Python = (Join-Path $env:LOCALAPPDATA 'PowerPlanManager-dev\venv\Scripts\python.exe'),
    [switch]$Publish
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$checkArgs = @('-X', 'utf8', (Join-Path $PSScriptRoot 'release_tools/release_check.py'))
if ($ReleasePath) { $checkArgs += @('--zip', $ReleasePath) }
if ($SourceZip) { $checkArgs += @('--source-zip', $SourceZip) }
$manifestText = & $Python @checkArgs
if ($LASTEXITCODE -ne 0) { throw 'Release asset validation failed; nothing was uploaded.' }
$manifest = ($manifestText -join "`n") | ConvertFrom-Json
$manifest | ConvertTo-Json -Depth 6
# All validation above is local. Even -Publish -WhatIf must not contact GitHub.
if (-not $Publish -or $WhatIfPreference) { return }
if (-not $PSCmdlet.ShouldProcess($manifest.tag, 'Upload verified assets to a GitHub draft release')) { return }
Push-Location $projectRoot
try {
    $status = @(git status --porcelain)
    if ($LASTEXITCODE -ne 0 -or $status.Count -gt 0) { throw 'Commit and push the reviewed source before uploading.' }
    $commit = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Cannot determine source commit.' }
    $tagCommit = git rev-parse ($manifest.tag + '^{commit}')
    if ($LASTEXITCODE -ne 0 -or $tagCommit -ne $commit) { throw 'The local release tag must point to HEAD.' }
    $origin = git remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $origin -notmatch '^(?:https://github\.com/|git@github\.com:)(?<owner>[^/]+)/(?<repo>[^/]+?)(?:\.git)?$') { throw 'Expected a GitHub origin.' }
    $repository = $Matches.owner + '/' + $Matches.repo
    $remoteTag = @(git ls-remote --exit-code origin ('refs/tags/' + $manifest.tag) ('refs/tags/' + $manifest.tag + '^{}'))
    if ($LASTEXITCODE -ne 0 -or -not @($remoteTag | Where-Object { $_ -match ('^' + [regex]::Escape($commit) + '\s') }).Count) { throw 'Push the reviewed tag before uploading.' }
    [void](Get-Command gh -ErrorAction Stop)
    $assets = @($manifest.assets | ForEach-Object { $_.path })
    $releaseArguments = @('release','create',$manifest.tag) + $assets +
        @('--repo',$repository,'--verify-tag','--draft','--title',$manifest.title,'--notes-file',$manifest.notes)
    if ($manifest.version -match '-rc\d+$') { $releaseArguments += '--prerelease' }
    & gh @releaseArguments
    if ($LASTEXITCODE -ne 0) { throw 'Draft creation/upload failed; inspect GitHub before retrying.' }
    Write-Output 'Uploaded a draft. Review the assets and acceptance results before publishing it publicly.'
} finally {
    Pop-Location
}
