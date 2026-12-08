[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$ReleasePath,
    [string]$SourceZip,
    [string]$Python = (Join-Path $env:LOCALAPPDATA 'PowerPlanManager-dev\venv\Scripts\python.exe'),
    [switch]$Publish
)
# Compatibility entry point. No authentication/network occurs in default/WhatIf mode.
& (Join-Path $PSScriptRoot 'publish-release.ps1') @PSBoundParameters
