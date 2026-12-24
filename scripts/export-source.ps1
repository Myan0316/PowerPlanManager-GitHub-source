[CmdletBinding()]
param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$artifactRoot = Join-Path $projectRoot 'artifacts'
$outputRoot = Join-Path $projectRoot 'dist'
$stage = Join-Path $artifactRoot ('source-export-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($stage)
[void][IO.Directory]::CreateDirectory($outputRoot)

# Share the exact whitelist (including versioned documents) with the build.
# release_metadata validates file types and all parent directories for links.
$listed = & $Python -X utf8 (Join-Path $PSScriptRoot 'release_tools/release_metadata.py') --source-files
if ($LASTEXITCODE -ne 0) { throw 'Could not read the public build inputs.' }
$files = New-Object 'System.Collections.Generic.List[string]'
foreach ($name in @($listed | ConvertFrom-Json)) { $files.Add([string]$name) }
if (-not $files.Count) { throw 'The public build input list is empty.' }

function Assert-NotReparsePoint([string]$path) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw ('Source export does not follow reparse points: ' + $path)
    }
    return $item
}

$manifest = New-Object 'System.Collections.Generic.List[string]'
foreach ($relativePath in ($files | Sort-Object)) {
    $source = Join-Path $projectRoot $relativePath
    [void](Assert-NotReparsePoint $source)
    $destination = Join-Path $stage $relativePath
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination))
    [IO.File]::Copy($source,$destination,$false)
    $hash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $hash) { throw 'Source changed during export.' }
    $manifest.Add($hash + '  ' + $relativePath.Replace('\','/'))
}
[IO.File]::WriteAllLines((Join-Path $stage 'SOURCE_MANIFEST.sha256'),$manifest,(New-Object Text.UTF8Encoding($false)))
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$pending = Join-Path $outputRoot ([guid]::NewGuid().ToString('N') + '.pending')
$archive = Join-Path $outputRoot 'PowerPlanManager-GitHub-source.zip'
try {
    $zip = [IO.Compression.ZipFile]::Open($pending,[IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($relativePath in @($files.ToArray()) + @('SOURCE_MANIFEST.sha256')) {
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip,(Join-Path $stage $relativePath),$relativePath.Replace('\','/'),
                [IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $zip.Dispose() }
    if ([IO.File]::Exists($archive)) {
        $previousArchive = Join-Path $artifactRoot ('source-export-previous-' + [guid]::NewGuid().ToString('N') + '.zip')
        [IO.File]::Replace($pending,$archive,$previousArchive)
    }
    else { [IO.File]::Move($pending,$archive) }
} finally { if ([IO.File]::Exists($pending)) { [IO.File]::Delete($pending) } }
Write-Output ('Exported {0} public files plus checksum manifest: {1}' -f $files.Count,$archive)
