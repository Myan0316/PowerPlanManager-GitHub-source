[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$artifactRoot = Join-Path $projectRoot 'artifacts'
$outputRoot = Join-Path $projectRoot 'dist'
$stage = Join-Path $artifactRoot ('source-export-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($stage)
[void][IO.Directory]::CreateDirectory($outputRoot)

# Explicit public source roots; do not include Git history, task notes or local evidence.
$publicRootFiles = @('LICENSE','.gitignore','.gitattributes','.editorconfig','requirements.txt','requirements-build.txt','.github/workflows/ci.yml')
$publicDocuments = @(
    'README.md',
    'docs/USER_GUIDE.md',
    'docs/RELEASE_NOTES_v0.3.1.md',
    'docs/RELEASE_NOTES_v0.3.2.md',
    'docs/RELEASE_NOTES_v0.4.0.md',
    'docs/REQUIREMENTS_v0.4.0_GA.md',
    'docs/REQUIREMENTS_v0.5.0.md'
)
$publicSourceDirectories = @('src','scripts','tests')
$allowedExtensions = @('.ps1','.cs','.cmd','.py','.html','.css','.js','.mjs','.cjs')

$files = New-Object 'System.Collections.Generic.List[string]'

function Get-RelativePath([string]$path) {
    return $path.Substring($projectRoot.Length + 1)
}

function Assert-NotReparsePoint([string]$path) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw ('Source export does not follow reparse points: ' + (Get-RelativePath $path))
    }
    return $item
}

foreach ($name in $publicRootFiles) {
    $path = Join-Path $projectRoot $name
    if (-not [IO.File]::Exists($path)) { throw ('Required public file is missing: ' + $name) }
    [void](Assert-NotReparsePoint $path)
    $files.Add($name)
}

$docsRoot = Join-Path $projectRoot 'docs'
if (-not [IO.Directory]::Exists($docsRoot)) { throw 'Required public docs directory is missing.' }
[void](Assert-NotReparsePoint $docsRoot)
foreach ($name in $publicDocuments) {
    $path = Join-Path $projectRoot $name
    if (-not [IO.File]::Exists($path)) { throw ('Required public document is missing: ' + $name) }
    [void](Assert-NotReparsePoint $path)
    $files.Add($name)
}

foreach ($directory in $publicSourceDirectories) {
    $directoryPath = Join-Path $projectRoot $directory
    if (-not [IO.Directory]::Exists($directoryPath)) { throw ('Required public source directory is missing: ' + $directory) }
    [void](Assert-NotReparsePoint $directoryPath)
    $entries = @(Get-ChildItem -LiteralPath $directoryPath -Recurse -Force)
    if (@($entries | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count -gt 0) {
        throw 'Source export does not follow reparse points.'
    }
    foreach ($file in ($entries | Where-Object { -not $_.PSIsContainer })) {
        if ($file.DirectoryName.Split([IO.Path]::DirectorySeparatorChar) -contains '__pycache__') { continue }
        $relativePath = Get-RelativePath $file.FullName
        if ($file.Extension -ieq '.md') { throw ('Markdown is not permitted in public source directory: ' + $relativePath) }
        if ($file.Extension -notin $allowedExtensions) { throw ('Unexpected source file type: ' + $relativePath) }
        $files.Add($relativePath)
    }
}

$manifest = New-Object 'System.Collections.Generic.List[string]'
foreach ($relativePath in ($files | Sort-Object)) {
    $source = Join-Path $projectRoot $relativePath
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
