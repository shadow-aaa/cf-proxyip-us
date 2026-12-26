param(
    [string]$EdtHost = $env:EDT_HOST,
    [string]$EdtUuid = $env:EDT_UUID,
    [string]$Target = $(if ($env:EDT_TARGET) { $env:EDT_TARGET } else { 'urlimage.cc' }),
    [switch]$Ipv6,
    [switch]$Ipv4,
    [string]$Socks5 = $env:PROXYIP_LOCAL_SOCKS5,
    [int]$Samples = 2,
    [int]$Workers = 8,
    [int]$Timeout = 12,
    [int]$ThroughputTopN = 30,
    [string]$Python = $env:PYTHON,
    [switch]$NoPull,
    [switch]$NoPush,
    [switch]$DryRun,
    [switch]$NonInteractive
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $Repo 'build_dataset.py'))) {
    throw "repo root not found from script path: $PSScriptRoot"
}

function Read-SecretText([string]$Prompt) {
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

if (-not $EdtHost) { $EdtHost = [Environment]::GetEnvironmentVariable('EDT_HOST', 'User') }
if (-not $EdtUuid) { $EdtUuid = [Environment]::GetEnvironmentVariable('EDT_UUID', 'User') }

if (-not $EdtHost) {
    if ($NonInteractive) { throw 'EDT_HOST is missing (set env or pass -EdtHost)' }
    $EdtHost = Read-Host -Prompt 'EDT_HOST (edgetunnel Worker host, no https://)'
}
$EdtHost = ($EdtHost.Trim() -replace '^https?://', '').TrimEnd('/')
if (-not $EdtHost) { throw 'EDT_HOST is empty' }

if (-not $EdtUuid) {
    if ($NonInteractive) { throw 'EDT_UUID is missing (set env or pass -EdtUuid)' }
    $EdtUuid = Read-SecretText 'EDT_UUID'
}
$EdtUuid = $EdtUuid.Trim()
if (-not $EdtUuid) { throw 'EDT_UUID is empty' }

if ($Ipv6 -and $Ipv4) { throw 'Use only one of -Ipv6 and -Ipv4' }

if (-not $NoPull) {
    Write-Host 'git pull --ff-only origin main ...'
    & git -C $Repo pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) {
        throw 'git pull --ff-only failed; commit/stash local changes or run with -NoPull'
    }
}

if ($Ipv6) {
    $env:PROXYIP_IPV6_ENABLED = '1'
    $mode = 'IPv6'
} elseif ($Ipv4) {
    $env:PROXYIP_IPV6_ENABLED = '0'
    $mode = 'IPv4'
} else {
    $currentIpv6 = $false
    $fullPath = Join-Path $Repo 'docs\full.json'
    if (Test-Path $fullPath) {
        try {
            $full = Get-Content -LiteralPath $fullPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($full.summary.ipv6_enabled -eq $true) { $currentIpv6 = $true }
        } catch {
            $currentIpv6 = $false
        }
    }
    if ($currentIpv6) {
        $env:PROXYIP_IPV6_ENABLED = '1'
        $mode = 'IPv6 (from docs/full.json)'
    } else {
        $env:PROXYIP_IPV6_ENABLED = '0'
        $mode = 'IPv4 (from docs/full.json)'
    }
}

$uvPython = $null
try {
    $uvPython = (& uv python find 3.12 2>$null | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0) { $uvPython = $null }
} catch {
    $uvPython = $null
}

$pyExe = $null
$pyPre = @()
$candidates = @()
if ($Python) { $candidates += @{ exe = $Python; pre = @() } }
if ($uvPython) { $candidates += @{ exe = "$uvPython".Trim(); pre = @() } }
$candidates += @{ exe = 'python'; pre = @() }
$candidates += @{ exe = 'py'; pre = @('-3.12') }
$candidates += @{ exe = 'py'; pre = @('-3') }
foreach ($candidate in $candidates) {
    try {
        $candidatePre = @($candidate.pre)
        & $candidate.exe @candidatePre -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $pyExe = $candidate.exe
            $pyPre = $candidatePre
            break
        }
    } catch {
        continue
    }
}
if (-not $pyExe) {
    throw 'Python 3.12+ not found; install uv (uv python install 3.12) or pass -Python <python.exe>'
}

$env:EDT_HOST = $EdtHost
$env:EDT_UUID = $EdtUuid
$env:EDT_TARGET = $Target
$env:EDT_WORKERS = [string]$Workers
$env:EDT_TIMEOUT = [string]$Timeout
$env:PROXYIP_PROBE_ONLY = '1'
$env:PROXYIP_LOCAL_E2E_SAMPLES = [string]$Samples
$env:PROXYIP_LOCAL_E2E_WORKERS = [string]$Workers
$env:PROXYIP_LOCAL_E2E_THROUGHPUT_TOP_N = [string]$ThroughputTopN
$env:PYTHONIOENCODING = 'utf-8'
if ($Socks5) {
    $env:PROXYIP_LOCAL_SOCKS5 = $Socks5
} else {
    Remove-Item Env:PROXYIP_LOCAL_SOCKS5 -ErrorAction SilentlyContinue
}

$socksText = if ($Socks5) { $Socks5 } else { 'direct' }
Write-Host "stage 4: target=$Target ipv6=$mode samples=$Samples workers=$Workers socks5=$socksText"
if ($DryRun) {
    $versionArgs = @() + $pyPre + @('--version')
    & $pyExe @versionArgs
    Write-Host "dry-run: python=$pyExe workers=$Workers timeout=$Timeout throughput_top_n=$ThroughputTopN"
    Write-Host 'dry-run: environment resolved; probe not run'
    return
}
Write-Host 'running Worker E2E probe (no state/history/DNS changes) ...'

Push-Location -LiteralPath $Repo
try {
    $pyArgs = @() + $pyPre + @('build_dataset.py')
    & $pyExe @pyArgs
    $probeExit = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($probeExit -ne 0) {
    throw "stage 4 probe failed with exit code $probeExit"
}

$probePath = Join-Path $Repo 'docs\probe_local.json'
if (-not (Test-Path $probePath)) { throw 'docs/probe_local.json was not created' }
$probe = Get-Content -LiteralPath $probePath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($probe.method -ne 'worker_e2e') { throw 'probe_local.json is not a worker_e2e file' }
$rttOk = 0
foreach ($prop in $probe.rtt.PSObject.Properties) {
    if ($prop.Value.rtt_ok) { $rttOk++ }
}
Write-Host "done: method=$($probe.method) target=$($probe.target) ipv6=$($probe.ipv6_enabled) candidates=$($probe.count) rtt_ok=$rttOk throughput=$($probe.throughput_count)"
if ($rttOk -eq 0) {
    Write-Warning 'No candidate passed E2E RTT; check Worker/Clash connectivity and EDT_UUID'
}

if ($NoPush) {
    Write-Host 'probe_local.json updated; -NoPush set, not committing or pushing'
    return
}

$branch = (& git -C $Repo rev-parse --abbrev-ref HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw 'unable to determine git branch' }
if ($branch -ne 'main') {
    throw "stage 4 push expects branch main (current: $branch); use -NoPush or switch branch"
}

& git -C $Repo add docs/probe_local.json
if ($LASTEXITCODE -ne 0) { throw 'git add failed' }
& git -C $Repo diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Host 'probe_local.json did not change; nothing to commit'
    return
}

& git -C $Repo commit -m 'Refresh local Worker E2E probe'
if ($LASTEXITCODE -ne 0) { throw 'git commit failed' }
& git -C $Repo fetch origin main
if ($LASTEXITCODE -ne 0) { throw 'git fetch failed' }
& git -C $Repo pull --rebase origin main
if ($LASTEXITCODE -ne 0) { throw 'git pull --rebase failed; resolve conflicts and push manually' }
& git -C $Repo push origin main
if ($LASTEXITCODE -ne 0) { throw 'git push failed' }
Write-Host 'pushed docs/probe_local.json to main'
