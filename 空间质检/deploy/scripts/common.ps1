# Shared helpers for VCS offline deployment. ASCII-only (PowerShell 5.1 safe).

function Get-DeployRoot {
    (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
}
function Get-ProjectRoot {
    (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
}
function Get-OfflineDir {
    Join-Path (Get-DeployRoot) 'offline'
}

function Write-StageLog {
    param(
        [Parameter(Mandatory)][string]$Message,
        [ValidateSet('INFO','OK','WARN','ERROR','SKIP')][string]$Level = 'INFO'
    )
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $line = "[$ts][$Level] $Message"
    switch ($Level) {
        'ERROR' { Write-Host $line -ForegroundColor Red }
        'WARN'  { Write-Host $line -ForegroundColor Yellow }
        'OK'    { Write-Host $line -ForegroundColor Green }
        'SKIP'  { Write-Host $line -ForegroundColor DarkGray }
        default { Write-Host $line }
    }
    if ($env:VCS_DEPLOY_LOG) {
        Add-Content -LiteralPath $env:VCS_DEPLOY_LOG -Value $line -Encoding UTF8
    }
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}
function Assert-Admin {
    if (-not (Test-Admin)) { throw "Administrator privileges required. Re-run elevated." }
}

function Test-CommandExists {
    param([Parameter(Mandatory)][string]$Name)
    [bool](Get-Command -Name $Name -ErrorAction SilentlyContinue)
}

function Get-FileSha256 {
    param([Parameter(Mandatory)][string]$Path)
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLower()
}

function Read-Manifest {
    param([Parameter(Mandatory)][string]$Path)
    (Get-Content -LiteralPath $Path -Raw -Encoding UTF8) | ConvertFrom-Json
}

function Assert-Manifest {
    param([Parameter(Mandatory)][string]$OfflineDir)
    $mp = Join-Path $OfflineDir 'manifest.json'
    if (-not (Test-Path -LiteralPath $mp)) { throw "manifest.json missing: $mp" }
    $m = Read-Manifest -Path $mp
    $bad = @()
    foreach ($e in $m.files) {
        $fp = Join-Path $OfflineDir $e.path
        if (-not (Test-Path -LiteralPath $fp)) { $bad += "missing: $($e.path)"; continue }
        if ((Get-FileSha256 -Path $fp) -ne $e.sha256.ToLower()) { $bad += "hash mismatch: $($e.path)" }
    }
    if ($bad.Count -gt 0) { throw ("manifest validation failed:`n" + ($bad -join "`n")) }
    return $m
}

function Format-InstallerArg {
    # Start-Process -ArgumentList does NOT quote array elements. An element such
    # as "C:\Program Files\PostgreSQL\15" would be split into several argv tokens
    # by the child process, breaking the installer's argument parser. Wrap any
    # element that contains whitespace in double quotes. ASCII-only.
    param([string[]]$ArgumentList = @())
    @($ArgumentList | ForEach-Object { if ($_ -match '\s') { '"{0}"' -f $_ } else { $_ } })
}

function Invoke-SilentInstaller {
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [int]$TimeoutSec = 1800
    )
    if (-not (Test-Path -LiteralPath $FilePath)) { throw "installer not found: $FilePath" }
    $argv = Format-InstallerArg -ArgumentList $ArgumentList
    $p = Start-Process -FilePath $FilePath -ArgumentList $argv -NoNewWindow -Wait -PassThru
    return [int]$p.ExitCode
}

function Get-PostgresInstallerArg {
    # Argument list for the EDB PostgreSQL 15 Windows unattended installer.
    #
    # --unattendedmodeui none : the installer default is "minimal", which still
    #   draws a UI (progress + post-install Stack Builder prompt). On a console
    #   run that prompt can block or confuse the deploy. "none" = fully silent.
    # --locale must be a form the installer parser accepts (long name or BCP47,
    #   e.g. "en-US"). "Chinese_China.936" is an initdb-style literal that the
    #   installer rejects -> early exit 1 (~15s). Use BCP47 "zh-CN".
    # ASCII-only (PowerShell 5.1 safe).
    param([Parameter(Mandatory)][string]$SuperPassword)
    @(
        '--mode','unattended',
        '--unattendedmodeui','none',
        '--prefix','C:\Program Files\PostgreSQL\15',
        '--datadir','C:\Program Files\PostgreSQL\15\data',
        '--superpassword',$SuperPassword,
        '--serverport','5432',
        '--locale','zh-CN',
        '--enable-components','server,pgAdmin,commandlinetools'
    )
}

function Get-InstalledPostgres {
    # Detect any PostgreSQL *server* install on this machine. Never throws.
    # Returns $null, or a PSCustomObject:
    #   Version     string  ("" when unknown, e.g. "16.4")
    #   Major       int     (0 when unknown)  <-- used for policy decisions
    #   ServiceName string  (may be $null)
    #   Prefix      string  (install dir, may be $null)
    #   Source      string  ('registry' | 'service' | 'path')
    # ASCII-only (PowerShell 5.1 safe).

    # 1) EDB registry: HKLM\SOFTWARE\PostgreSQL\Installations\<key>
    foreach ($hive in @('HKLM:\SOFTWARE\PostgreSQL\Installations',
                        'HKLM:\SOFTWARE\WOW6432Node\PostgreSQL\Installations')) {
        if (-not (Test-Path -LiteralPath $hive)) { continue }
        foreach ($s in @(Get-ChildItem -LiteralPath $hive -ErrorAction SilentlyContinue)) {
            $p = Get-ItemProperty -LiteralPath $s.PSPath -ErrorAction SilentlyContinue
            if (-not $p) { continue }
            $base = [string]$p.'Base Directory'
            if (-not $base) { continue }
            $ver = [string]$p.Version
            $svc = [string]$p.'Service ID'
            $major = 0
            if ($ver -match '^(\d+)') { $major = [int]$Matches[1] }
            elseif ($svc -match '(\d+)') { $major = [int]$Matches[1] }
            return [pscustomobject]@{ Version=$ver; Major=$major; ServiceName=$svc; Prefix=$base; Source='registry' }
        }
    }

    # 2) Windows services named postgresql*
    $svc = Get-Service -Name 'postgresql*' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($svc) {
        $major = 0
        if ($svc.Name -match '(\d+)') { $major = [int]$Matches[1] }
        $prefix = if ($major -gt 0) { 'C:\Program Files\PostgreSQL\{0}' -f $major } else { $null }
        return [pscustomobject]@{ Version=''; Major=$major; ServiceName=$svc.Name; Prefix=$prefix; Source='service' }
    }

    # 3) psql on PATH
    if (Test-CommandExists -Name 'psql') {
        $out = (& psql --version 2>$null | Out-String)
        if ($out -match '(\d+)\.') {
            return [pscustomobject]@{ Version=''; Major=[int]$Matches[1]; ServiceName=$null; Prefix=$null; Source='path' }
        }
    }

    return $null
}

function Get-PostgresInstallDecision {
    # Policy A: reuse only a matching PostgreSQL 15. Anything else is a conflict
    # that must be removed first (the caller prompts), nothing found -> install.
    # Pure function (unit-testable). Returns: 'install' | 'skip' | 'conflict'.
    param($Install)
    if ($null -eq $Install) { return 'install' }
    if ([int]$Install.Major -eq 15) { return 'skip' }
    return 'conflict'
}

function Resolve-PostgresUninstaller {
    # Given an install object from Get-InstalledPostgres, return the path to a
    # usable uninstaller, or $null. Tries the install dir first, then the Windows
    # 'Apps and features' registry entry matching the same major version.
    param([Parameter(Mandatory)]$Install)

    if ($Install.Prefix) {
        $cand = Join-Path ([string]$Install.Prefix) 'uninstall-postgresql.exe'
        if (Test-Path -LiteralPath $cand) { return $cand }
    }

    $major = [int]$Install.Major
    if ($major -le 0) { return $null }
    foreach ($r in @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
                     'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')) {
        if (-not (Test-Path -LiteralPath $r)) { continue }
        foreach ($k in @(Get-ChildItem -LiteralPath $r -ErrorAction SilentlyContinue)) {
            $p = Get-ItemProperty -LiteralPath $k.PSPath -ErrorAction SilentlyContinue
            if (-not $p -or -not $p.UninstallString) { continue }
            if ([string]$p.DisplayName -like ('PostgreSQL {0}*' -f $major)) {
                $s = [string]$p.UninstallString
                if ($s.StartsWith('"')) {
                    $m = [regex]::Match($s, '^"([^"]+)"')
                    if ($m.Success) { return $m.Groups[1].Value }
                } else {
                    return ($s -split '\s+')[0]
                }
            }
        }
    }
    return $null
}

function Test-PortListening {
    param([Parameter(Mandatory)][int]$Port)
    [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Test-Python313Installed {
    if (-not (Test-CommandExists -Name 'py')) { return $false }
    & py -3.13 --version *> $null
    return ($LASTEXITCODE -eq 0)
}
function Test-Pg15Installed {
    [bool](Get-Service -Name 'postgresql-x64-15' -ErrorAction SilentlyContinue)
}
function Test-PostgisInstalled {
    Test-Path -LiteralPath 'C:\Program Files\PostgreSQL\15\share\extension\postgis.control'
}
function Test-AceInstalled {
    try {
        [bool](Get-OdbcDriver -ErrorAction Stop | Where-Object { $_.Name -like 'Microsoft Access Driver*' })
    } catch { $false }
}
function Test-VcRuntimeInstalled {
    foreach ($k in @('HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64',
                     'HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64')) {
        if (Test-Path $k) { return ((Get-ItemProperty -Path $k).Installed -eq 1) }
    }
    return $false
}
function Test-RedisRunning {
    Test-PortListening -Port 6379
}
function Test-VenvReady {
    param([Parameter(Mandatory)][string]$ProjectRoot)
    Test-Path -LiteralPath (Join-Path $ProjectRoot '.venv\Scripts\uvicorn.exe')
}

function New-RandomKey {
    param([int]$Bytes = 32)
    $buf = New-Object byte[] $Bytes
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buf)
    [Convert]::ToBase64String($buf)
}
