[CmdletBinding()]
param(
    [int]$From = 0,
    [int]$Only = -1,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

$deployRoot = Get-DeployRoot
$logDir = Join-Path $deployRoot 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$env:VCS_DEPLOY_LOG = Join-Path $logDir "deploy_$stamp.log"

Write-StageLog "=== VCS offline deploy (DryRun=$DryRun From=$From Only=$Only) ==="
Write-StageLog "log file: $($env:VCS_DEPLOY_LOG)"

$nonCritical = @(22, 25)   # ACE, VC++ -> warn but continue
$stages = Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.ps1' |
    Where-Object { $_.Name -match '^(\d{2})_.+\.ps1$' } |
    Sort-Object Name

$results = @()
foreach ($f in $stages) {
    if ($f.Name -notmatch '^(\d{2})_') { continue }
    $num = [int]$Matches[1]
    if ($num -lt $From) { Write-StageLog "skip $($f.Name) (stage < From=$From)" 'SKIP'; continue }
    if ($Only -ge 0 -and $num -ne $Only) { continue }

    Write-StageLog ">>> $($f.Name)" 'INFO'
    $childArgs = @('-NoProfile','-ExecutionPolicy','Bypass','-File', ('"{0}"' -f $f.FullName))
    if ($DryRun) { $childArgs += '-DryRun' }
    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $childArgs -NoNewWindow -Wait -PassThru
    $code = [int]$p.ExitCode
    $ok = ($code -eq 0)
    $results += [pscustomobject]@{ Stage=$f.Name; Exit=$code; Ok=$ok }
    if ($ok) { Write-StageLog "<<< $($f.Name) OK" 'OK' }
    else {
        $level = if ($nonCritical -contains $num) { 'WARN' } else { 'ERROR' }
        Write-StageLog "<<< $($f.Name) FAILED (exit $code)" $level
        if ($nonCritical -notcontains $num) { break }
    }
}

$failed = @($results | Where-Object { -not $_.Ok })
if ($results.Count -eq 0) {
    Write-StageLog "=== summary: 0 stages executed (check -From/-Only) ==="
    Write-StageLog "RESULT: FAILED" 'ERROR'
    exit 1
}
Write-StageLog "=== summary: $($results.Count) stages, $($failed.Count) failed ==="
if ($failed.Count -gt 0) { Write-StageLog "RESULT: FAILED" 'ERROR'; exit 1 }
Write-StageLog "RESULT: SUCCESS" 'OK'
exit 0
