param([switch]$DryRun)
. "$PSScriptRoot\common.ps1"

Write-StageLog "[20_postgres] begin"
if (Test-Pg15Installed) { Write-StageLog "[20_postgres] postgresql-x64-15 present -> SKIP" 'SKIP'; exit 0 }
if ($DryRun) { Write-StageLog "[20_postgres] DRY-RUN would install PostgreSQL 15.15" 'INFO'; exit 0 }

Assert-Admin

# Policy A: any existing PostgreSQL other than our pinned 15.x must be removed
# before installing, otherwise the installer fails (port 5432 taken / files in
# the way). A single PG15 install is reused as-is.
$existing = Get-InstalledPostgres
$decision = Get-PostgresInstallDecision -Install $existing
if ($decision -eq 'skip') {
    Write-StageLog "[20_postgres] existing PostgreSQL 15 detected ($($existing.Source)) -> reuse, SKIP" 'SKIP'
    exit 0
}
if ($decision -eq 'conflict') {
    $ver = if ($existing.Version) { $existing.Version } else { "major $($existing.Major)" }
    Write-StageLog "[20_postgres] incompatible PostgreSQL $ver present (service '$($existing.ServiceName)'); PG 15.x is required" 'WARN'
    $ans = if ($env:VCS_ASSUME_YES -eq '1') { 'y' } else { Read-Host "Uninstall PostgreSQL $ver and continue? [y/N]" }
    if ($ans -notmatch '^[Yy]') {
        Write-StageLog "[20_postgres] removal declined by operator -> abort" 'ERROR'
        exit 1
    }
    $un = Resolve-PostgresUninstaller -Install $existing
    if (-not $un) {
        Write-StageLog "[20_postgres] no uninstaller found for PostgreSQL $ver; remove it manually then re-run" 'ERROR'
        exit 1
    }
    Write-StageLog "[20_postgres] uninstalling PostgreSQL $ver via $un" 'INFO'
    $uc = Invoke-SilentInstaller -FilePath $un -ArgumentList @('--mode','unattended')
    if ($uc -notin @(0,3010)) { Write-StageLog "[20_postgres] uninstaller exit $uc" 'ERROR'; exit 1 }
    $still = Get-InstalledPostgres
    if ($still) {
        Write-StageLog "[20_postgres] PostgreSQL still present after uninstall (service '$($still.ServiceName)'); remove manually then re-run" 'ERROR'
        exit 1
    }
    Write-StageLog "[20_postgres] existing PostgreSQL removed" 'OK'
}

$saPwd = if ($env:VCS_PG_SUPERPASSWORD) { $env:VCS_PG_SUPERPASSWORD } else { 'postgres' }
$exe = Join-Path (Get-OfflineDir) 'installers\postgresql-15.15-2-windows-x64.exe'
$args = Get-PostgresInstallerArg -SuperPassword $saPwd
$code = Invoke-SilentInstaller -FilePath $exe -ArgumentList $args
# 0 = success, 3010 = success but reboot pending
if ($code -notin @(0,3010)) {
    Write-StageLog "[20_postgres] installer exit $code - inspect %TEMP%\install-postgresql.log and %TEMP%\bitrock_installer*.log" 'ERROR'
    exit 1
}

# Post-install verification: service registered AND client binary laid down.
if (Test-Pg15Installed) {
    Start-Service -Name 'postgresql-x64-15' -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath 'C:\Program Files\PostgreSQL\15\bin\psql.exe')) {
        Write-StageLog "[20_postgres] FAILED - service present but bin\psql.exe missing (partial install)" 'ERROR'
        exit 1
    }
    Write-StageLog "[20_postgres] OK" 'OK'; exit 0
}
Write-StageLog "[20_postgres] FAILED - service postgresql-x64-15 not found after install" 'ERROR'
exit 1
