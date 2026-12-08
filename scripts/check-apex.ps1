<#
.SYNOPSIS
  Read-only health and configuration check of APEX and the deployed platform.

.DESCRIPTION
  Checks AWS identity/region, deployed stacks and resources, curated S3 objects per dataset,
  Lambda configuration and recent executions, DynamoDB run status, failure-queue depth,
  CloudWatch alarm states, and the local API/frontend. Runs no jobs and changes nothing.
  Exit code: 0 = healthy, 1 = at least one FAIL/MISSING/UNHEALTHY.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\check-apex.ps1
#>
[CmdletBinding()]
param([switch]$LocalOnly)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apex\ApexCommon.ps1')
$Root = Get-ApexRoot
Set-Location $Root
Write-ApexLog 'check-apex.ps1 start'

Write-ApexHeader 'Tooling'
$python = Find-ApexPython
$pyVersion = if ($python) { Get-PythonVersion $python } else { $null }
if ($pyVersion -and $pyVersion -ge [version]'3.12') { Write-ApexResult 'OK' 'Python' "$pyVersion" } else { Write-ApexResult 'FAIL' 'Python' 'missing or < 3.12'; exit 1 }
$node = Get-Command node -ErrorAction SilentlyContinue
if ($node) { Write-ApexResult 'OK' 'Node.js' ((& node --version).Trim()) } else { Write-ApexResult 'FAIL' 'Node.js' 'not found' }
$config = Get-ApexConfig $python
$region = $config.aws.region
$season = $config.project.season

if (-not $LocalOnly) {
    Write-ApexHeader 'AWS identity and region'
    $identity = Test-AwsIdentity
    if (-not $identity.Ok) {
        Write-ApexResult 'FAIL' 'AWS authentication' $identity.Error
    } else {
        Write-ApexResult 'OK' 'AWS authentication' ("account {0}, principal {1}" -f $identity.Account, $identity.Principal)
        $cliRegion = Get-AwsCliRegion
        $regionState = if ($cliRegion -eq $region) { 'OK' } else { 'WARN' }
        Write-ApexResult $regionState 'Region' ("CLI '{0}', deployment '{1}'" -f $cliRegion, $region)

        Write-ApexHeader 'Deployed resources'
        $summary = Test-ApexResources -Config $config -Account $identity.AccountRaw -Detailed
        $bucket = $summary.Bucket

        Write-ApexHeader 'Curated data in S3'
        $r = Invoke-Aws s3api list-objects-v2 --region $region --bucket $bucket --prefix "curated/$season/" --query 'Contents[].[Key, LastModified]'
        if ($r.Ok -and $r.Json) {
            $groups = $r.Json | Group-Object { ($_[0] -split '/')[2] }
            foreach ($g in ($groups | Sort-Object Name)) {
                $latest = ($g.Group | ForEach-Object { $_[1] } | Sort-Object | Select-Object -Last 1)
                $state = if ($g.Count -ge 24) { 'OK' } else { 'WARN' }
                Write-ApexResult $state ("dataset " + $g.Name) ("{0} race partitions, latest {1}" -f $g.Count, $latest)
            }
            $expected = @('race_results', 'driver_race_pace', 'tyre_stints', 'pit_stops', 'race_conditions', 'driving_style')
            foreach ($name in $expected) {
                if (-not ($groups | Where-Object { $_.Name -eq $name })) { Write-ApexResult 'MISSING' ("dataset " + $name) 'no objects' }
            }
        } else { Write-ApexResult 'FAIL' 'Curated objects' ("cannot list: " + (Get-AwsErrorCode $r.Error)) }
        $markers = Invoke-Aws s3api list-objects-v2 --region $region --bucket $bucket --prefix "processed/$season/" --query "length(Contents[?ends_with(Key, '_SUCCESS.json')] || ``[]``)"
        if ($markers.Ok) { Write-ApexResult 'INFO' 'Run markers' ("{0} _SUCCESS.json (status-table recovery source)" -f $markers.Text.Trim()) }

        Write-ApexHeader 'Recent Lambda executions (24h, CloudWatch)'
        $end = (Get-Date).ToUniversalTime()
        $start = $end.AddHours(-24)
        foreach ($metric in @('Invocations', 'Errors', 'Throttles')) {
            $m = Invoke-Aws cloudwatch get-metric-statistics --region $region --namespace AWS/Lambda --metric-name $metric `
                --dimensions "Name=FunctionName,Value=$($config.resources.etl_function)" --statistics Sum --period 86400 `
                --start-time $start.ToString('yyyy-MM-ddTHH:mm:ssZ') --end-time $end.ToString('yyyy-MM-ddTHH:mm:ssZ')
            if ($m.Ok) {
                $value = [int](($m.Json.Datapoints | Measure-Object -Property Sum -Sum).Sum)
                $state = if ($metric -ne 'Invocations' -and $value -gt 0) { 'WARN' } else { 'OK' }
                Write-ApexResult $state ("Lambda " + $metric) "$value"
            } else { Write-ApexResult 'FAIL' ("Lambda " + $metric) (Get-AwsErrorCode $m.Error) }
        }

        Write-ApexHeader 'Pipeline run status (DynamoDB)'
        $scan = Invoke-Aws dynamodb scan --region $region --table-name $config.resources.status_table --projection-expression 'dataset_id, #s, updated_at' --expression-attribute-names '{\"#s\":\"status\"}'
        if ($scan.Ok) {
            # The table also holds season-job items (job#, season#, lock#, quota#); count race runs only.
            $items = @($scan.Json.Items | Where-Object { $_.dataset_id.S -match '^\d{4}/' })
            $byStatus = $items | Group-Object { $_.status.S }
            foreach ($g in $byStatus) {
                $state = if ($g.Name -eq 'SUCCEEDED') { 'OK' } else { 'WARN' }
                Write-ApexResult $state ("runs " + $g.Name) ("{0}: {1}" -f $g.Count, (($g.Group | ForEach-Object { $_.dataset_id.S } | Select-Object -First 5) -join ', '))
            }
            $latest = ($items | ForEach-Object { $_.updated_at.S } | Sort-Object | Select-Object -Last 1)
            Write-ApexResult 'INFO' 'Latest status update' "$latest"
        } else { Write-ApexResult 'FAIL' 'DynamoDB scan' (Get-AwsErrorCode $scan.Error) }
    }
}

Write-ApexHeader 'Local application'
$venvPython = Join-Path $Root '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    & $venvPython -c 'import fastapi, uvicorn, duckdb, boto3' 2>$null
    $ok = $LASTEXITCODE -eq 0
    $ErrorActionPreference = $old
    if ($ok) { Write-ApexResult 'OK' 'Backend packages' 'importable' } else { Write-ApexResult 'WARN' 'Backend packages' 'missing - run-apex.ps1 installs them' }
} else { Write-ApexResult 'WARN' 'Python venv' '.venv missing - run-apex.ps1 creates it' }

$frontend = Join-Path $Root 'frontend'
if (Test-Path (Join-Path $frontend 'node_modules\.package-lock.json')) { Write-ApexResult 'OK' 'Frontend packages' 'installed' }
else { Write-ApexResult 'WARN' 'Frontend packages' 'not installed - run-apex.ps1 runs npm ci' }
$distIndex = Join-Path $frontend 'dist\index.html'
if (Test-Path $distIndex) {
    $builtAt = (Get-Item $distIndex).LastWriteTimeUtc
    $newer = @(Get-ChildItem (Join-Path $frontend 'src') -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $builtAt })
    if ($newer.Count -eq 0) { Write-ApexResult 'OK' 'Frontend build' ("dist built {0:u}" -f $builtAt) }
    else { Write-ApexResult 'WARN' 'Frontend build' ("{0} source file(s) newer than dist - run-apex.ps1 rebuilds" -f $newer.Count) }
} else { Write-ApexResult 'WARN' 'Frontend build' 'not built yet' }

$telemetry = $config.apex.telemetry_source
if ($env:F1CAP_TELEMETRY_SOURCE) { $telemetry = $env:F1CAP_TELEMETRY_SOURCE }
if (-not [System.IO.Path]::IsPathRooted($telemetry)) { $telemetry = Join-Path $Root $telemetry }
if (Test-Path (Join-Path $telemetry "$season")) { Write-ApexResult 'OK' 'Local telemetry source' ((Resolve-Path $telemetry).Path + ' (read-only)') }
else { Write-ApexResult 'WARN' 'Local telemetry source' "$telemetry not found - Telemetry Lab will show a clear message" }

$index = Join-Path $Root 'data_cache\_apex_index.json'
if (Test-Path $index) {
    $idx = Get-Content $index -Raw | ConvertFrom-Json
    Write-ApexResult 'INFO' 'S3 mirror cache' ("{0} objects, synced {1}" -f @($idx.objects.PSObject.Properties).Count, $idx.synced_at)
} else { Write-ApexResult 'INFO' 'S3 mirror cache' 'empty (filled on first API request)' }

Write-ApexHeader 'Running APEX processes'
$state = Read-ApexState
if (-not $state) { Write-ApexResult 'INFO' 'APEX' 'not running' }
else {
    foreach ($role in @('api', 'web')) {
        $p = Get-TrackedProcess $state.$role
        if ($p) { Write-ApexResult 'OK' "$role process" ("pid {0}, port {1}" -f $p.Id, $state.$role.port) }
        else { Write-ApexResult 'UNHEALTHY' "$role process" 'recorded but not running (stale state; run-apex.ps1 cleans it up)' }
    }
    $apiPort = $state.api.port
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$apiPort/api/health" -TimeoutSec 5
        $detail = "mode={0}, aws authenticated={1}, telemetry={2}" -f $health.mode, $health.aws.authenticated, $health.telemetry.available
        Write-ApexResult 'OK' 'API health' $detail
    } catch { Write-ApexResult 'UNHEALTHY' 'API health' $_.Exception.Message }
    if (Test-HttpOk "http://127.0.0.1:$($state.web.port)/") { Write-ApexResult 'OK' 'Frontend' "http://127.0.0.1:$($state.web.port)/" }
    else { Write-ApexResult 'UNHEALTHY' 'Frontend' 'not responding' }
}

$fails = @(Get-ApexFailures)
Write-Host ''
if ($fails.Count -eq 0) { Write-Host '  CHECK PASSED (read-only; nothing was changed)' -ForegroundColor Green; exit 0 }
Write-Host ("  CHECK FOUND {0} PROBLEM(S) (read-only; nothing was changed)" -f $fails.Count) -ForegroundColor Red
exit 1
