<#
.SYNOPSIS
  Start APEX (local API + frontend) against the deployed F1 Cloud Analytics Platform.

.DESCRIPTION
  1. Checks Python, Node.js, npm and the AWS CLI.
  2. Verifies AWS authentication (sts get-caller-identity, secrets never printed) and region.
  3. Checks the deployed stacks, S3 bucket, Lambda, DynamoDB table, failure queue and alarms (read-only).
  4. Installs backend/frontend dependencies and builds the frontend only when needed.
  5. Starts the API and the frontend as separate background processes (tracked in .apex\run\state.json),
     waits for their health checks, warms the S3 mirror, and opens the browser.
  Running it twice does not start duplicates. Stop with scripts\stop-apex.ps1 (or -Stop).

.PARAMETER Mode
  cloud (default): verified data from the deployed AWS platform.
  demo: explicitly labelled LOCAL DEMO built from 3 sample races; no AWS calls.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1 -Mode demo
  powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1 -Stop
#>
[CmdletBinding()]
param(
    [ValidateSet('cloud', 'demo')][string]$Mode = 'cloud',
    [switch]$NoBrowser,
    [switch]$Stop,
    [switch]$Restart,
    [switch]$SkipResourceCheck,
    [int]$StartupTimeoutSec = 90
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apex\ApexCommon.ps1')
$Root = Get-ApexRoot
Set-Location $Root
Initialize-ApexDirs
Write-ApexLog "run-apex.ps1 start mode=$Mode"

if ($Stop) { & (Join-Path $PSScriptRoot 'stop-apex.ps1'); exit $LASTEXITCODE }

Write-Host ''
Write-Host '  APEX - F1 Cloud Analytics' -ForegroundColor Red
Write-Host "  repository: $Root" -ForegroundColor DarkGray

# --------------------------------------------------------------------------- tools
Write-ApexHeader 'Tooling'
$python = Find-ApexPython
if (-not $python) { Write-ApexResult 'FAIL' 'Python' 'not found (install Python 3.12+)'; exit 1 }
$pyVersion = Get-PythonVersion $python
if (-not $pyVersion -or $pyVersion -lt [version]'3.12') { Write-ApexResult 'FAIL' 'Python' "$python ($pyVersion) - 3.12+ required"; exit 1 }
Write-ApexResult 'OK' 'Python' ("{0} ({1})" -f $pyVersion, $python.Replace($Root, '.'))

$node = Get-Command node -ErrorAction SilentlyContinue
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $node -or -not $npm) { Write-ApexResult 'FAIL' 'Node.js / npm' 'not found (install Node.js 18+)'; exit 1 }
$nodeVersion = ((& node --version) -replace '^v', '').Trim()
if ([version]$nodeVersion -lt [version]'18.0') { Write-ApexResult 'FAIL' 'Node.js' "v$nodeVersion - 18+ required"; exit 1 }
Write-ApexResult 'OK' 'Node.js / npm' ("v{0} / {1}" -f $nodeVersion, (& npm.cmd --version))

$awsCli = Get-Command aws -ErrorAction SilentlyContinue
if ($awsCli) { Write-ApexResult 'OK' 'AWS CLI' ((& aws --version 2>&1) -split ' ')[0] }
elseif ($Mode -eq 'cloud') { Write-ApexResult 'FAIL' 'AWS CLI' 'not found - install it, or use -Mode demo'; exit 1 }
else { Write-ApexResult 'SKIP' 'AWS CLI' 'not needed in demo mode' }

$config = Get-ApexConfig $python
$apiPort = [int]$config.apex.api_port
$webPort = [int]$config.apex.web_port
$expectedRegion = $config.aws.region

# --------------------------------------------------------------------------- AWS
if ($Mode -eq 'cloud') {
    Write-ApexHeader 'AWS identity and region'
    $identity = Test-AwsIdentity
    if (-not $identity.Ok) {
        Write-ApexResult 'FAIL' 'AWS authentication' $identity.Error
        Write-Host ''
        Write-Host '  The cloud backend cannot be reached with the current credentials.' -ForegroundColor Yellow
        Write-Host '  Fix: run "aws configure" (or "aws sso login"), then re-run this script.' -ForegroundColor Yellow
        Write-Host '  Alternative: an explicitly labelled LOCAL DEMO (3 sample races, not production data):' -ForegroundColor Yellow
        Write-Host '    powershell -ExecutionPolicy Bypass -File .\scripts\run-apex.ps1 -Mode demo' -ForegroundColor Yellow
        $answer = ''
        if ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
            $answer = Read-Host '  Start LOCAL DEMO mode now? [y/N]'
        }
        if ($answer -notmatch '^(y|yes)$') { Write-ApexLog 'aborted: AWS unavailable'; exit 2 }
        $Mode = 'demo'
    } else {
        Write-ApexResult 'OK' 'AWS authentication' ("account {0}, principal {1}" -f $identity.Account, $identity.Principal)
        $cliRegion = Get-AwsCliRegion
        if ($cliRegion -eq $expectedRegion) { Write-ApexResult 'OK' 'Region' "$cliRegion (matches deployment)" }
        else {
            Write-ApexResult 'WARN' 'Region' ("CLI default is '{0}'; deployment is in {1}. APEX pins {1} explicitly." -f $cliRegion, $expectedRegion)
        }
        if (-not $SkipResourceCheck) {
            Write-ApexHeader 'Deployed resources (read-only)'
            $summary = Test-ApexResources -Config $config -Account $identity.AccountRaw
            if (-not $summary.Healthy) {
                Write-Host '  Some resources are missing or unhealthy. APEX will start and report these honestly;' -ForegroundColor Yellow
                Write-Host '  run scripts\check-apex.ps1 for details.' -ForegroundColor Yellow
            }
        }
    }
}
if ($Mode -eq 'demo') { Write-Host ''; Write-Host '  >>> LOCAL DEMO MODE: sample data, NOT the deployed platform <<<' -ForegroundColor Yellow }

# --------------------------------------------------------------------------- already running?
Write-ApexHeader 'Processes'
$state = Read-ApexState
if ($state) {
    $apiProc = Get-TrackedProcess $state.api
    $webProc = Get-TrackedProcess $state.web
    if ($apiProc -and $webProc -and -not $Restart) {
        if ($state.mode -ne $Mode) {
            Write-ApexResult 'WARN' 'APEX already running' ("in {0} mode; stop it first or use -Restart" -f $state.mode)
            exit 1
        }
        if ((Test-HttpOk "http://127.0.0.1:$apiPort/api/health") -and (Test-HttpOk "http://127.0.0.1:$webPort/")) {
            Write-ApexResult 'OK' 'APEX already running' ("api pid {0}, web pid {1} - not starting duplicates" -f $apiProc.Id, $webProc.Id)
            $url = "http://127.0.0.1:$webPort/overview"
            if (-not $NoBrowser) { Start-Process $url }
            Write-Host ''; Write-Host "  App: $url" -ForegroundColor Green
            exit 0
        }
        Write-ApexResult 'WARN' 'APEX processes' 'running but not healthy - restarting them'
    }
    if ($apiProc -or $webProc) { & (Join-Path $PSScriptRoot 'stop-apex.ps1') -Quiet }
    else { Remove-Item $script:ApexStateFile -ErrorAction SilentlyContinue }
}
foreach ($port in @($apiPort, $webPort)) {
    $owner = Get-PortOwner $port
    if ($owner) {
        $p = Get-Process -Id $owner -ErrorAction SilentlyContinue
        $pname = if ($p) { $p.ProcessName } else { 'unknown' }
        Write-ApexResult 'FAIL' "Port $port" ("in use by pid {0} ({1}) - not started by this launcher, so it is left alone" -f $owner, $pname)
        Write-Host '  Free the port or change [apex] api_port / web_port in config\project.toml.' -ForegroundColor Yellow
        exit 1
    }
}
Write-ApexResult 'OK' 'Ports' "$apiPort (API), $webPort (web) free"

# --------------------------------------------------------------------------- dependencies
Write-ApexHeader 'Dependencies'
$venvPython = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Write-ApexResult 'INFO' 'Python venv' 'creating .venv'
    & $python -m venv (Join-Path $Root '.venv')
    if ($LASTEXITCODE -ne 0) { Write-ApexResult 'FAIL' 'Python venv' 'creation failed'; exit 1 }
}
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
& $venvPython -c 'import fastapi, uvicorn, duckdb, boto3' 2>$null
$depsOk = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $old
if ($depsOk) { Write-ApexResult 'OK' 'Backend packages' 'fastapi, uvicorn, duckdb, boto3 present' }
else {
    Write-ApexResult 'INFO' 'Backend packages' 'installing requirements.txt'
    & $venvPython -m pip install --quiet --disable-pip-version-check -r (Join-Path $Root 'requirements.txt') *>> (Join-Path $script:ApexLogs 'pip.log')
    if ($LASTEXITCODE -ne 0) { Write-ApexResult 'FAIL' 'Backend packages' 'pip install failed - see .apex\logs\pip.log'; exit 1 }
    Write-ApexResult 'OK' 'Backend packages' 'installed'
}

$frontend = Join-Path $Root 'frontend'
$lock = Join-Path $frontend 'package-lock.json'
$installedLock = Join-Path $frontend 'node_modules\.package-lock.json'
if (-not (Test-Path $installedLock) -or ((Get-Item $lock).LastWriteTimeUtc -gt (Get-Item $installedLock).LastWriteTimeUtc)) {
    Write-ApexResult 'INFO' 'Frontend packages' 'running npm ci'
    Push-Location $frontend
    & npm.cmd ci --no-audit --no-fund *>> (Join-Path $script:ApexLogs 'npm.log')
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { Write-ApexResult 'FAIL' 'Frontend packages' 'npm ci failed - see .apex\logs\npm.log'; exit 1 }
    Write-ApexResult 'OK' 'Frontend packages' 'installed'
} else { Write-ApexResult 'OK' 'Frontend packages' 'node_modules up to date' }

$distIndex = Join-Path $frontend 'dist\index.html'
$needsBuild = -not (Test-Path $distIndex)
if (-not $needsBuild) {
    $builtAt = (Get-Item $distIndex).LastWriteTimeUtc
    $sources = @(Get-ChildItem (Join-Path $frontend 'src') -Recurse -File) + @(Get-Item (Join-Path $frontend 'index.html'), (Join-Path $frontend 'vite.config.ts'), $lock)
    $needsBuild = [bool]($sources | Where-Object { $_.LastWriteTimeUtc -gt $builtAt } | Select-Object -First 1)
}
if ($needsBuild) {
    Write-ApexResult 'INFO' 'Frontend build' 'building (typecheck + vite build)'
    Push-Location $frontend
    & npm.cmd run build *>> (Join-Path $script:ApexLogs 'build.log')
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { Write-ApexResult 'FAIL' 'Frontend build' 'failed - see .apex\logs\build.log'; exit 1 }
    Write-ApexResult 'OK' 'Frontend build' 'dist\ rebuilt'
} else { Write-ApexResult 'OK' 'Frontend build' 'dist\ up to date' }

if ($Mode -eq 'demo') {
    $demoLake = Join-Path $script:ApexState 'demo_lake'
    if (-not (Test-Path (Join-Path $demoLake 'curated'))) {
        Write-ApexResult 'INFO' 'Demo lake' 'building from sample_data (local only, no AWS)'
        $env:F1CAP_LOCAL_LAKE = $demoLake
        & $venvPython (Join-Path $Root 'scripts\ingest.py') --target local *>> (Join-Path $script:ApexLogs 'demo-build.log')
        & $venvPython (Join-Path $Root 'scripts\run_local_pipeline.py') *>> (Join-Path $script:ApexLogs 'demo-build.log')
        $code = $LASTEXITCODE
        Remove-Item Env:F1CAP_LOCAL_LAKE
        if ($code -ne 0) { Write-ApexResult 'FAIL' 'Demo lake' 'build failed - see .apex\logs\demo-build.log'; exit 1 }
    }
    Write-ApexResult 'OK' 'Demo lake' '.apex\demo_lake (3 sample races)'
}

# --------------------------------------------------------------------------- start
Write-ApexHeader 'Starting APEX'
$logs = @{
    apiOut = Join-Path $script:ApexLogs 'api.out.log'; apiErr = Join-Path $script:ApexLogs 'api.err.log'
    webOut = Join-Path $script:ApexLogs 'web.out.log'; webErr = Join-Path $script:ApexLogs 'web.err.log'
}
foreach ($f in $logs.Values) { if (Test-Path $f) { Move-Item $f ($f + '.prev') -Force } }

# Child processes inherit these process-scoped variables; nothing secret is set.
$env:F1CAP_APEX_MODE = $Mode
$env:APEX_API_PORT = "$apiPort"
$env:APEX_WEB_PORT = "$webPort"
$env:PYTHONIOENCODING = 'utf-8'
try {
    $api = Start-Process -FilePath $venvPython -WorkingDirectory $Root -PassThru -WindowStyle Hidden `
        -ArgumentList @('-m', 'uvicorn', 'app.apex_api.main:create_app', '--factory', '--host', '127.0.0.1', '--port', "$apiPort") `
        -RedirectStandardOutput $logs.apiOut -RedirectStandardError $logs.apiErr
    # Run vite's own entry point with node (not npx), so the tracked PID is the server itself.
    $viteJs = Join-Path $frontend 'node_modules\vite\bin\vite.js'
    $web = Start-Process -FilePath $node.Source -WorkingDirectory $frontend -PassThru -WindowStyle Hidden `
        -ArgumentList @("`"$viteJs`"", 'preview', '--port', "$webPort", '--strictPort') `
        -RedirectStandardOutput $logs.webOut -RedirectStandardError $logs.webErr
} finally {
    Remove-Item Env:F1CAP_APEX_MODE, Env:APEX_API_PORT, Env:APEX_WEB_PORT -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 300
$api.Refresh(); $web.Refresh()
Save-ApexState ([pscustomobject]@{
    mode = $Mode; started_at = (Get-Date).ToUniversalTime().ToString('o')
    api = [pscustomobject]@{ pid = $api.Id; name = $api.ProcessName; started = $api.StartTime.ToUniversalTime().ToString('o'); port = $apiPort }
    web = [pscustomobject]@{ pid = $web.Id; name = $web.ProcessName; started = $web.StartTime.ToUniversalTime().ToString('o'); port = $webPort }
})
Write-ApexResult 'INFO' 'Processes started' ("api pid {0}, web pid {1}" -f $api.Id, $web.Id)

function Wait-Healthy([string]$Name, [string]$Url, $Process, [string]$ErrLog) {
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            $tail = (Get-Content $ErrLog -Tail 5 -ErrorAction SilentlyContinue) -join ' | '
            Write-ApexResult 'FAIL' $Name ("exited with code {0}: {1}" -f $Process.ExitCode, $tail)
            return $false
        }
        if (Test-HttpOk $Url 2) { Write-ApexResult 'OK' $Name $Url; return $true }
        Start-Sleep -Milliseconds 500
    }
    Write-ApexResult 'FAIL' $Name "no healthy response from $Url within $StartupTimeoutSec s"
    return $false
}

$apiOk = Wait-Healthy 'API health' "http://127.0.0.1:$apiPort/api/health" $api $logs.apiErr
$webOk = Wait-Healthy 'Frontend' "http://127.0.0.1:$webPort/" $web $logs.webErr
if (-not ($apiOk -and $webOk)) {
    Write-Host '  Startup failed; stopping the processes this launcher started.' -ForegroundColor Red
    & (Join-Path $PSScriptRoot 'stop-apex.ps1') -Quiet
    Write-Host "  Logs: $($script:ApexLogs)" -ForegroundColor Yellow
    exit 1
}

# Backend status as the API itself reports it (no assumptions).
$health = Invoke-RestMethod -Uri "http://127.0.0.1:$apiPort/api/health" -TimeoutSec 10
if ($Mode -eq 'cloud') {
    if ($health.aws.authenticated) { Write-ApexResult 'OK' 'API -> AWS' ("authenticated, account {0}" -f $health.aws.account) }
    else { Write-ApexResult 'FAIL' 'API -> AWS' ("{0}: {1}" -f $health.aws.error.code, $health.aws.error.message) }
    Write-Host '  Syncing curated data from S3 (first run can take ~1 minute)...' -ForegroundColor DarkGray
    try {
        $summary = Invoke-RestMethod -Uri "http://127.0.0.1:$apiPort/api/season/$($config.project.season)/summary" -TimeoutSec 240
        $m = $summary.meta
        Write-ApexResult 'OK' 'S3 mirror' ("{0}/{1} races, synced {2}, verified={3}" -f $summary.data.races_processed, $summary.data.races_in_calendar, $m.synced_at, $m.verified)
    } catch {
        $detail = $_.Exception.Message
        try { $detail = ($_.ErrorDetails.Message | ConvertFrom-Json).message } catch { }
        Write-ApexResult 'FAIL' 'S3 mirror' $detail
    }
} else {
    Write-ApexResult 'WARN' 'Data source' 'LOCAL DEMO data (labelled in the UI) - not the deployed platform'
}
$tel = if ($health.telemetry.available) { 'OK' } else { 'WARN' }
Write-ApexResult $tel 'Local telemetry' ($(if ($health.telemetry.available) { 'available (Telemetry Lab enabled)' } else { 'not found - Telemetry Lab will explain; set F1CAP_TELEMETRY_SOURCE' }))

$url = "http://127.0.0.1:$webPort/overview"
if (-not $NoBrowser) { Start-Process $url }

Write-Host ''
Write-Host '  APEX is running' -ForegroundColor Green
Write-Host ("    App       : {0}" -f $url)
Write-Host ("    API docs  : http://127.0.0.1:{0}/api/docs" -f $apiPort)
Write-Host ("    Mode      : {0}" -f $(if ($Mode -eq 'cloud') { "cloud (verified AWS data, $expectedRegion)" } else { 'LOCAL DEMO (sample data)' }))
Write-Host ("    Logs      : {0}" -f $script:ApexLogs)
Write-Host ("    Processes : api pid {0}, web pid {1} (background; this terminal is free)" -f $api.Id, $web.Id)
Write-Host '    Stop      : powershell -ExecutionPolicy Bypass -File .\scripts\stop-apex.ps1'
Write-Host '    Check     : powershell -ExecutionPolicy Bypass -File .\scripts\check-apex.ps1'
Write-ApexLog "started mode=$Mode api=$($api.Id) web=$($web.Id)"
$fails = @(Get-ApexFailures)
if ($fails.Count -gt 0) { Write-Host ("  Note: {0} check(s) reported problems above." -f $fails.Count) -ForegroundColor Yellow }
exit 0
