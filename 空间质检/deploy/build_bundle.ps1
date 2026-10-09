param(
    [string]$PythonInstaller  = 'D:\软件\python-3.13.3-amd64.exe',
    [string]$PgInstaller      = 'D:\软件\PG15\postgresql-15.15-2-windows-x64.exe',
    [string]$PostgisInstaller = 'D:\软件\PG15\postgis-bundle-pg15x64-setup-3.6.1-1.exe',
    [string]$AceInstaller     = '',
    [string]$VcInstaller      = 'D:\软件\3DMGAME-MSVBCRTAIOv2019.01.25X64X86\MSVBCRT_AIO_2019.01.25_X64.exe',
    [string]$SeedDir          = 'C:\Users\Administrator\Desktop\AI项目\数据标准调整\一厅八室数据标准-转换产出\json',
    [switch]$SkipWheels
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\scripts\common.ps1"

$off = Get-OfflineDir
$pr  = Get-ProjectRoot
foreach ($d in 'installers','redis','libredwg','wheels','seed') {
    New-Item -ItemType Directory -Path (Join-Path $off $d) -Force | Out-Null
}

function Copy-To([string]$src, [string]$dstDir, [string]$dstName) {
    if (-not (Test-Path -LiteralPath $src)) { throw "source missing: $src" }
    $dst = Join-Path $dstDir $dstName
    Copy-Item -LiteralPath $src -Destination $dst -Force
    Write-StageLog "copied -> offline/$dstName" 'OK'
}

# 1) installers (canonical names)
Copy-To $PythonInstaller  (Join-Path $off 'installers') 'python-3.13.3-amd64.exe'
Copy-To $PgInstaller      (Join-Path $off 'installers') 'postgresql-15.15-2-windows-x64.exe'
Copy-To $PostgisInstaller (Join-Path $off 'installers') 'postgis-bundle-pg15x64-setup-3.6.1-1.exe'
Copy-To $VcInstaller      (Join-Path $off 'installers') 'MSVBCRT_AIO_x64.exe'
if ($AceInstaller) { Copy-To $AceInstaller (Join-Path $off 'installers') 'accessdatabaseengine_X64.exe' }
else { Write-StageLog "ACE installer not provided (-AceInstaller). ACE stage will be skipped at install time." 'WARN' }

# 2) redis (exclude runtime artifacts)
$redisSrc = Join-Path $pr 'Redis8'
Copy-Item -Path (Join-Path $redisSrc '*.exe') -Destination (Join-Path $off 'redis') -Force
Copy-Item -Path (Join-Path $redisSrc '*.dll') -Destination (Join-Path $off 'redis') -Force
Copy-Item -Path (Join-Path $redisSrc 'redis.conf') -Destination (Join-Path $off 'redis') -Force
Write-StageLog "redis copied from Redis8/" 'OK'

# 3) libredwg
Copy-Item -Path (Join-Path $pr 'tools\libredwg\*') -Destination (Join-Path $off 'libredwg') -Force
Write-StageLog "libredwg copied from tools/libredwg/" 'OK'

# 4) seed (reference standards JSON)
if (Test-Path -LiteralPath $SeedDir) {
    Copy-Item -Path (Join-Path $SeedDir '*.json') -Destination (Join-Path $off 'seed') -Force
    $n = (Get-ChildItem -LiteralPath (Join-Path $off 'seed') -Filter '*.json').Count
    Write-StageLog "seed copied: $n json" 'OK'
} else { Write-StageLog "seed dir not found: $SeedDir" 'WARN' }

# 5) wheels (offline pip download for cp313 / win_amd64)
if (-not $SkipWheels) {
    if (-not (Test-CommandExists -Name 'py')) { throw "py launcher required to download wheels" }
    Write-StageLog "downloading wheels (py -3.13 -m pip download)..." 'INFO'
    & py -3.13 -m pip download -r (Join-Path $pr 'requirements.txt') `
        -d (Join-Path $off 'wheels') --only-binary=:all:
    if ($LASTEXITCODE -ne 0) { throw "pip download failed" }
    $w = (Get-ChildItem -LiteralPath (Join-Path $off 'wheels')).Count
    Write-StageLog "wheels: $w files" 'OK'
}

# 6) manifest (all files under offline/, relative path + sha256 + size)
$files = Get-ChildItem -LiteralPath $off -Recurse -File |
    Where-Object { $_.Name -ne 'manifest.json' } |
    ForEach-Object {
        [ordered]@{
            path   = $_.FullName.Substring($off.Length + 1).Replace('\','/')
            sha256 = Get-FileSha256 -Path $_.FullName
            size   = $_.Length
        }
    }
$manifest = [ordered]@{
    version  = '1'
    created  = (Get-Date).ToString('s')
    python   = '3.13.3'
    postgres = '15.15'
    postgis  = '3.6.1'
    files    = @($files)
}
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $off 'manifest.json') -Encoding UTF8
$totalMB = [math]::Round((($files | ForEach-Object { [long]$_['size'] } | Measure-Object -Sum).Sum) / 1MB, 1)
Write-StageLog "manifest.json written: $($files.Count) files, $totalMB MB" 'OK'
exit 0
