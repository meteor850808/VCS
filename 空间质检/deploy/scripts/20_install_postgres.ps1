param([switch]$DryRun)
. "$PSScriptRoot\common.ps1"

Write-StageLog "[20_postgres] begin"
if (Test-Pg15Installed) { Write-StageLog "[20_postgres] postgresql-x64-15 present -> SKIP" 'SKIP'; exit 0 }
if ($DryRun) { Write-StageLog "[20_postgres] DRY-RUN would install PostgreSQL 15.15" 'INFO'; exit 0 }

Assert-Admin
$pwd = if ($env:VCS_PG_SUPERPASSWORD) { $env:VCS_PG_SUPERPASSWORD } else { 'postgres' }
$exe = Join-Path (Get-OfflineDir) 'installers\postgresql-15.15-2-windows-x64.exe'
$args = @(
    '--mode','unattended',
    '--prefix','C:\Program Files\PostgreSQL\15',
    '--datadir','C:\Program Files\PostgreSQL\15\data',
    '--superpassword',$pwd,
    '--serverport','5432',
    '--locale','Chinese_China.936',
    '--enable-components','server,pgAdmin,commandlinetools'
)
$code = Invoke-SilentInstaller -FilePath $exe -ArgumentList $args
# 0 = success, 3010 = success but reboot pending
if ($code -notin @(0,3010)) { Write-StageLog "[20_postgres] installer exit $code" 'ERROR'; exit 1 }

if (Test-Pg15Installed) {
    Start-Service -Name 'postgresql-x64-15' -ErrorAction SilentlyContinue
    Write-StageLog "[20_postgres] OK" 'OK'; exit 0
}
Write-StageLog "[20_postgres] FAILED - service not found after install" 'ERROR'
exit 1
