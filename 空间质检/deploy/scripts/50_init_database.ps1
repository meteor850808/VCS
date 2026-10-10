param([switch]$DryRun)
. "$PSScriptRoot\common.ps1"

Write-StageLog "[50_db] begin"
$pr = Get-ProjectRoot
$pwd = if ($env:VCS_PG_SUPERPASSWORD) { $env:VCS_PG_SUPERPASSWORD } else { 'postgres' }
$psql = 'C:\Program Files\PostgreSQL\15\bin\psql.exe'
$alembic = Join-Path $pr '.venv\Scripts\alembic.exe'

if (-not (Test-Path -LiteralPath $psql)) { Write-StageLog "[50_db] psql not found: $psql" 'ERROR'; exit 1 }
if (-not (Test-Path -LiteralPath $alembic)) { Write-StageLog "[50_db] alembic not found (run stage 40 first)" 'ERROR'; exit 1 }

$env:PGPASSWORD = $pwd
$env:PGCLIENTENCODING = 'UTF8'

# create db if absent
$exists = & $psql -U postgres -h localhost -p 5432 -tAc "SELECT 1 FROM pg_database WHERE datname='vcs_db'"
if ($exists -ne '1') {
    if ($DryRun) { Write-StageLog "[50_db] DRY-RUN would create database vcs_db" 'INFO'; exit 0 }
    Write-StageLog "[50_db] creating database vcs_db" 'INFO'
    & $psql -U postgres -h localhost -p 5432 -c 'CREATE DATABASE vcs_db'
    if ($LASTEXITCODE -ne 0) { Write-StageLog "[50_db] createdb failed" 'ERROR'; exit 1 }
} elseif ($DryRun) {
    Write-StageLog "[50_db] vcs_db exists" 'INFO'
}

if ($DryRun) { Write-StageLog "[50_db] DRY-RUN done" 'INFO'; exit 0 }

# enable postgis
& $psql -U postgres -h localhost -p 5432 -d vcs_db -c 'CREATE EXTENSION IF NOT EXISTS postgis'
if ($LASTEXITCODE -ne 0) { Write-StageLog "[50_db] CREATE EXTENSION postgis failed" 'ERROR'; exit 1 }

# migrate to head
Push-Location $pr
& $alembic upgrade head
$rc = $LASTEXITCODE
Pop-Location
if ($rc -ne 0) { Write-StageLog "[50_db] alembic upgrade failed" 'ERROR'; exit 1 }

Write-StageLog "[50_db] OK" 'OK'
exit 0
