# Lightweight test runner for deploy scripts (no Pester dependency).
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\..\scripts\common.ps1"

$script:Passed = 0
$script:Failed = 0

function Assert-True([bool]$cond, [string]$msg) {
    if ($cond) { $script:Passed++ } else { $script:Failed++; Write-Host "FAIL: $msg" -ForegroundColor Red }
}
function Assert-Equal($actual, $expected, [string]$msg) {
    Assert-True ($actual -eq $expected) "$msg (got '$actual' want '$expected')"
}
function Assert-Throws([scriptblock]$sb, [string]$msg) {
    try { & $sb; Assert-True $false "$msg (expected throw, none)" }
    catch { $script:Passed++ }
}

Write-Host "== deploy/scripts/common.ps1 tests =="

# Test-CommandExists
Assert-True (Test-CommandExists -Name 'powershell') "Test-CommandExists powershell"
Assert-True (-not (Test-CommandExists -Name 'definitely_not_a_cmd_xyz')) "Test-CommandExists bogus -> false"

# Get-DeployRoot / Get-ProjectRoot
$dr = Get-DeployRoot
Assert-True (Test-Path -LiteralPath (Join-Path $dr 'scripts')) "Get-DeployRoot has scripts/"
$pr = Get-ProjectRoot
Assert-True (Test-Path -LiteralPath (Join-Path $pr 'requirements.txt')) "Get-ProjectRoot is project root"

# Get-FileSha256
$tmp = Join-Path $env:TEMP ("vcs_hash_" + [guid]::NewGuid().ToString('N') + ".txt")
Set-Content -LiteralPath $tmp -Value 'hello' -NoNewline -Encoding ASCII
$h = Get-FileSha256 -Path $tmp
Assert-Equal $h.Length 64 "sha256 hex length"
Assert-Equal $h ((Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLower()) "sha256 matches Get-FileHash"
Remove-Item -LiteralPath $tmp -Force

# New-RandomKey
$k = New-RandomKey -Bytes 32
Assert-True ($k.Length -ge 40) "New-RandomKey length"
Assert-True ((New-RandomKey -Bytes 32) -ne $k) "New-RandomKey unique"

# Test-PortListening (port 1 almost certainly not listening)
Assert-True (-not (Test-PortListening -Port 1)) "Test-PortListening 1 -> false"

# Assert-Manifest: good fixture passes, tampered fixture throws
$fix = Join-Path $env:TEMP ("vcs_manifest_" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $fix -Force | Out-Null
Set-Content -LiteralPath (Join-Path $fix 'a.bin') -Value 'abc' -NoNewline -Encoding ASCII
$entry = [ordered]@{ path='a.bin'; sha256=(Get-FileSha256 -Path (Join-Path $fix 'a.bin')); size=3 }
$mf = [ordered]@{ version='1'; files=@($entry) } | ConvertTo-Json -Depth 5
Set-Content -LiteralPath (Join-Path $fix 'manifest.json') -Value $mf -Encoding UTF8
Assert-True ((Assert-Manifest -OfflineDir $fix).files.Count -eq 1) "Assert-Manifest good fixture passes"
Set-Content -LiteralPath (Join-Path $fix 'a.bin') -Value 'TAMPERED' -NoNewline -Encoding ASCII
Assert-Throws { Assert-Manifest -OfflineDir $fix } "Assert-Manifest tampered -> throws"
Remove-Item -LiteralPath $fix -Recurse -Force

# Detection functions return bool (values depend on machine)
foreach ($fn in 'Test-Python313Installed','Test-Pg15Installed','Test-PostgisInstalled','Test-AceInstalled','Test-VcRuntimeInstalled','Test-RedisRunning') {
    $v = & $fn
    Assert-True ($v -is [bool]) "$fn returns bool"
}

# Get-PostgresInstallerArg: unattended + explicit no-UI + installer-accepted locale
$pa = Get-PostgresInstallerArg -SuperPassword 's3cret'
Assert-True ($pa -contains '--mode') "PG args include --mode"
Assert-Equal $pa[$pa.IndexOf('--mode')+1] 'unattended' "PG args mode=unattended"
Assert-Equal $pa[$pa.IndexOf('--unattendedmodeui')+1] 'none' "PG args unattendedmodeui=none"
Assert-Equal $pa[$pa.IndexOf('--locale')+1] 'zh-CN' "PG args locale=zh-CN (installer-accepted form)"
Assert-True ($pa -contains 'C:\Program Files\PostgreSQL\15') "PG args keep space-containing prefix"
Assert-True ($pa -contains 's3cret') "PG args carry superpassword"
Assert-True (-not ($pa -contains 'Chinese_China.936')) "PG args drop installer-rejected locale literal"

# Get-PostgresInstallDecision: pure policy (reuse only PG15, else conflict)
Assert-Equal (Get-PostgresInstallDecision -Install $null) 'install' "decision: none -> install"
Assert-Equal (Get-PostgresInstallDecision -Install ([pscustomobject]@{ Major=15 })) 'skip' "decision: major 15 -> skip"
Assert-Equal (Get-PostgresInstallDecision -Install ([pscustomobject]@{ Major=16 })) 'conflict' "decision: major 16 -> conflict"

# Get-InstalledPostgres: never throws; $null or an object exposing Major
$ip = Get-InstalledPostgres
Assert-True (($null -eq $ip) -or ($ip.PSObject.Properties.Name -contains 'Major')) "Get-InstalledPostgres: null or object with Major"

# Resolve-PostgresUninstaller: bogus major + non-existent prefix -> $null (no throw)
$ru = Resolve-PostgresUninstaller -Install ([pscustomobject]@{ Prefix='C:\__no_such_pg__'; Major=99 })
Assert-True ($null -eq $ru) "Resolve-PostgresUninstaller bogus -> null"

# Format-InstallerArg: quotes whitespace-containing elements (Start-Process does not)
$qa = Format-InstallerArg -ArgumentList @('--prefix','C:\Program Files\PostgreSQL\15','/S')
Assert-Equal $qa[0] '--prefix' "Format-InstallerArg leaves flag unchanged"
Assert-Equal $qa[1] '"C:\Program Files\PostgreSQL\15"' "Format-InstallerArg quotes path with space"
Assert-Equal $qa[2] '/S' "Format-InstallerArg leaves slash-flag unchanged"
Assert-Equal (Format-InstallerArg -ArgumentList @()).Count 0 "Format-InstallerArg empty -> empty"

# Invoke-SilentInstaller must deliver a path-with-space as ONE argv token (regression:
# previously it was split into [C:\Program] [Files\...] -> installer exit 1).
$ad  = Join-Path $env:TEMP ("vcs_argdump_" + [guid]::NewGuid().ToString('N') + ".bat")
$ado = Join-Path $env:TEMP ("vcs_argdump_" + [guid]::NewGuid().ToString('N') + ".out")
$batLines = @(
    '@echo off',
    ':loop',
    'if "%~1"=="" goto :eof',
    ('echo [%~1]>>"{0}"' -f $ado),
    'shift',
    'goto loop'
)
Set-Content -LiteralPath $ad -Value $batLines -Encoding ASCII
Invoke-SilentInstaller -FilePath $ad -ArgumentList @('--prefix','C:\Program Files\PostgreSQL\15') | Out-Null
$got = @(Get-Content -LiteralPath $ado)
Assert-True ($got -contains '[C:\Program Files\PostgreSQL\15]') "Invoke-SilentInstaller keeps path-with-space as one token"
Assert-True ($got -contains '[--prefix]') "Invoke-SilentInstaller delivers flag unchanged"
Remove-Item -LiteralPath $ad,$ado -Force -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "Passed: $script:Passed  Failed: $script:Failed"
if ($script:Failed -gt 0) { exit 1 }
exit 0
