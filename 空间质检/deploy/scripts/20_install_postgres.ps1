param([switch]$DryRun)
. "$PSScriptRoot\common.ps1"

Write-StageLog "[20_postgres] begin"
if (Test-Pg15Installed) { Write-StageLog "[20_postgres] postgresql-x64-15 present -> SKIP" 'SKIP'; exit 0 }
if ($DryRun) { Write-StageLog "[20_postgres] DRY-RUN would install PostgreSQL 15.15" 'INFO'; exit 0 }

Assert-Admin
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
