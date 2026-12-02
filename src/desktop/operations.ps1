$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
. (Join-Path (Split-Path $PSScriptRoot) 'PowerPlan.Core.ps1')
. (Join-Path (Split-Path $PSScriptRoot) 'PowerPlan.UI.ps1')
function Get-SettingKey($setting) { return ($setting.GroupId + '/' + $setting.SettingId) }

try {
    $r = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $result = switch ($r.action) {
        'copy' { New-ManagedPowerPlan -SourceId $r.id -Name $r.name }
        'rename' { Rename-ManagedPowerPlan -Id $r.id -Name $r.name -ExpectedName $r.expected }
        'delete' { Remove-ManagedPowerPlan -Id $r.id -ExpectedName $r.expected }
        'export' { Export-ManagedPowerPlan -Id $r.id -Path $r.path -Overwrite:([bool]$r.overwrite) }
        'import' { Import-ManagedPowerPlan -Path $r.path }
        'snapshot' {
            $snapshot = Get-PowerPlanSnapshot (Get-ManagedPlan $r.id) -IncludeHidden:([bool]$r.hidden)
            foreach ($setting in $snapshot.Settings) {
                $problem = Test-PowerSettingValue $setting $setting.AcValue
                if (-not $problem) { $problem = Test-PowerSettingValue $setting $setting.DcValue }
                $setting | Add-Member -NotePropertyName ReadOnlyReason -NotePropertyValue $problem
            }
            $snapshot
        }
        'save' { Set-ManagedPowerSetting -PlanId $r.id -Setting $r.setting -AcValue $r.ac -DcValue $r.dc }
        'visibility' {
            $entries = @(Get-VisibilityEntries (Get-ManagedPlan $r.id))
            $records = @{}
            $invalid = 0
            if (Test-Path -LiteralPath $script:VisibilityBackupRoot) {
                foreach ($file in (Get-ChildItem -LiteralPath $script:VisibilityBackupRoot -Filter '*.json' -File | Sort-Object LastWriteTimeUtc)) {
                    try {
                        $rec = Read-VisibilityRecord $file.FullName
                        if ($rec.Phase -ne 'Restored') { $records[($rec.GroupId + '/' + $rec.SettingId)] = $file.FullName }
                    } catch { $invalid++ }
                }
            }
            [pscustomobject]@{entries=$entries;records=$records;invalid=$invalid}
        }
        'reveal' { Enable-PowerSettingVisibility $r.snapshot $r.name }
        'restoreVisibility' { Restore-PowerSettingVisibility $r.path }
        'appearance' { Read-Appearance; $script:Appearance }
        'setAppearance' {
            if ($r.mode -notin @('System','Dark','Light') -or $r.accent -notin $script:AccentChoices.Id) { throw 'Invalid appearance' }
            $script:Appearance = [pscustomobject]@{Mode=$r.mode; Accent=$r.accent}
            Save-Appearance
        }
        default { throw 'Unknown operation' }
    }
    [Console]::Write((ConvertTo-Json -InputObject @{value=$result;backup=$script:LastBackupPath} -Depth 12 -Compress))
} catch { [Console]::Error.Write($_.Exception.Message); exit 1 }
